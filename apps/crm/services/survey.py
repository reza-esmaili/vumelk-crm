"""Every province, city, district, neighborhood and village of the country,
as Neshan names them, so the CRM and Vumelk can start from the same list.

collect() asks Neshan's reverse geocoding about a grid of points inside every
city outline and about every village OpenStreetMap knows. Each answer is one
line of a JSON Lines file, written as it arrives: a run that stops (quota,
network, a restart) goes on where it was and never asks twice.

build() turns the answers into CRM rows. Neshan is the reference, as it is
for Vumelk: a neighborhood is the name Neshan gives, under the city and
district Neshan gives; a village belongs to the city Neshan sends a point
outside every city to, the centre of its county.
"""
import json
import logging
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from django.db import transaction

from apps.crm.models import Boundary, City, County, Neighborhood, Province, Village
from apps.crm.services import places
from apps.crm.services.boundaries import _geom, _km2, grid_points
from apps.integrations import neshan
from apps.integrations.vumelk import norm_name

log = logging.getLogger("apps.places")
# points per km² of a city, within these bounds
DENSITY, FEWEST, MOST = 4, 3, 400
WORKERS, PAUSE = 3, 0.15
# a city Neshan names but the CRM's list lacks is added once seen this often
NEW_CITY_POINTS = 3


class Memo:
    """Neshan's answers by point, kept in a JSON Lines file."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.data, self.lock = {}, threading.Lock()
        if self.path.exists():
            with self.path.open(encoding="utf-8") as f:
                for line in f:
                    try:
                        row = json.loads(line)
                    except ValueError:  # the last line of a run cut off mid-write
                        continue
                    self.data[row["k"]] = row["a"]
        self.file = self.path.open("a", encoding="utf-8")

    def add(self, key, answer):
        with self.lock:
            self.data[key] = answer
            self.file.write(json.dumps({"k": key, "a": answer}, ensure_ascii=False) + "\n")
            self.file.flush()

    def close(self):
        self.file.close()


def key(lat, lng):
    return f"{lat:.5f},{lng:.5f}"


# Neshan's messages for a point with no address, and for a moment that passes
EMPTY = ("پیدا نشد", "مختصات انتخاب‌شده معتبر نیست")
PASSING = ("زیاد است", "برقرار نشد", "پاسخ نداد", "قابل خواندن نیست")


def ask(lat, lng):
    """Neshan's answer for a point; {} where Neshan has no address there.
    Waits out a busy or broken moment (timeouts, 500s) for up to ten minutes;
    a failure that waiting does not mend (quota, key) stops the run."""
    for wait in (0, 3, 10, 30, 90, 180, 300):
        time.sleep(wait or PAUSE)
        try:
            return neshan.reverse(lat, lng)
        except neshan.NeshanError as e:
            if any(x in str(e) for x in EMPTY):
                return {}
            if not any(x in str(e) for x in PASSING) or wait == 300:
                raise
    return {}


def outline_points(density=DENSITY, most=MOST, named_only=False):
    """(outline, [(lat, lng)]) for every city outline Neshan has, a city whose
    neighborhood outlines were already refined left out. named_only keeps the
    cities Neshan has given neighborhood names for: elsewhere it names none."""
    refined = set(Boundary.objects.filter(level="hood", review=False).exclude(city=None).values_list("city_id", flat=True))
    named = set(Neighborhood.objects.values_list("city_id", flat=True)) if named_only else None
    for b in Boundary.objects.filter(level="city", source="neshan", review=False).order_by("id"):
        if b.city_id in refined or (named is not None and b.city_id not in named):
            continue
        geom = _geom(b)
        n = max(FEWEST, min(most, round(_km2(geom) * density)))
        yield b, [(round(p.y, 5), round(p.x, 5)) for p in grid_points(geom, n)]


def city_points(density=DENSITY, most=MOST, named_only=False):
    return list(dict.fromkeys(p for _, pts in outline_points(density, most, named_only) for p in pts))


def village_points(villages):
    return list(dict.fromkeys((round(v["lat"], 5), round(v["lng"], 5)) for v in villages))


def collect(memo, points, say=print, workers=WORKERS):
    """Asks about every point not yet in the memo. Returns how many were asked."""
    todo = [p for p in points if key(*p) not in memo.data]
    say(f"{len(points)} points, {len(points) - len(todo)} already answered, {len(todo)} to ask")
    done, failed, start = 0, [], time.time()

    def one(p):
        nonlocal done
        if failed:
            return
        try:
            memo.add(key(*p), ask(*p))
        except Exception as e:  # noqa: BLE001 — kept and raised once the pool stops
            failed.append(e)
            return
        done += 1
        if done % 500 == 0:
            rate = done / max(time.time() - start, 1)
            say(f"  {done}/{len(todo)} · {rate:.1f}/s · about {round((len(todo) - done) / max(rate, .01) / 60)} min left")
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(one, todo))
    if failed:
        raise failed[0]
    return done


class Places:
    """Finds CRM provinces and cities by Neshan's names, quickly."""

    def __init__(self):
        self.provs = list(Province.objects.all())
        self.cities = defaultdict(list)
        for c in City.objects.select_related("province"):
            self.cities[c.province_id].append(c)
        self.counties = defaultdict(list)
        for c in County.objects.select_related("seat"):
            self.counties[c.province_id].append(c)
        # the cities Neshan places in each county, from the city points: {(province, county key): Counter(city)}
        self.seen_in = defaultdict(Counter)

    def prov(self, a):
        return places._named(self.provs, (a.get("state") or "").removeprefix("استان").strip())

    def city(self, prov, name):
        return places._city_named(self.cities[prov.pk], name) if prov and name else None

    def county(self, prov, name):
        """The county Neshan names, made when the list lacks it (a county newer
        than the list). Its town is the city of its name, or else the city
        Neshan most often places in it."""
        name = (name or "").removeprefix("شهرستان").strip()[:60]
        if not prov or not name:
            return None
        row = places.find_county(prov, name, self.counties[prov.pk])
        if row is None:
            row = County.objects.create(province=prov, name=name)
            self.counties[prov.pk].append(row)
        if row.seat_id is None:
            seen = self.seen_in[(prov.pk, places.loose(name))]
            seat = places._city_named(self.cities[prov.pk], name) or                 next((c for c in self.cities[prov.pk] for pk, _ in seen.most_common(1) if c.pk == pk), None)
            if seat:
                row.seat = seat
                County.objects.filter(pk=row.pk).update(seat=seat)
        return row

    def also_called(self, city, name):
        """Keeps a name Neshan uses for a city, so it finds the city next time."""
        names = [x for x in city.known_as.splitlines() if x]
        if places.loose(name) not in {places.loose(x) for x in names}:
            city.known_as = "\n".join(names + [name[:60]])
            City.objects.filter(pk=city.pk).update(known_as=city.known_as)

    def add_city(self, prov, name, county):
        c = City.objects.create(province=prov, name=name[:60], county=self.county(prov, county))
        self.cities[prov.pk].append(c)
        return c


def link_outlines(found, dry=False):
    """Ties a Neshan city outline no list city matched by name to the list
    city it is: the one whose centre lies inside it, or else the one whose name
    holds the other («کرند» in «کرند غرب»). Only a single candidate counts,
    and only a city that has no outline yet. Returns [(outline name, city)]."""
    from shapely.geometry import Point
    taken = set(Boundary.objects.filter(level="city", source="neshan").exclude(city=None).values_list("city_id", flat=True))
    out = []
    for b in Boundary.objects.filter(level="city", source="neshan", city=None, review=False).exclude(province=None):
        free = [c for c in found.cities[b.province_id] if c.pk not in taken]
        geom, name = _geom(b), places.loose(b.name)
        hits = [c for c in free if c.lat is not None and geom.covers(Point(c.lng, c.lat))]
        if not hits:
            hits = [c for c in free if len(places.loose(c.name)) >= 3 and (places.loose(c.name) in name or name in places.loose(c.name))]
        if not hits:
            hits = [c for c in free if places.close(c.name, b.name)]
        if len(hits) != 1:
            continue
        out.append((b.name, hits[0]))
        if not dry:
            Boundary.objects.filter(pk=b.pk).update(city=hits[0])
            found.also_called(hits[0], b.name)
        taken.add(hits[0].pk)
    return out


def learn_names(memo, found, density=DENSITY):
    """Neshan's name for a city of the list, where it differs: the name Neshan
    gives most of the points inside that city's outline. Returns how many."""
    learned = 0
    for b, pts in outline_points(density):
        if not b.city_id:
            continue
        said = Counter(a["city"] for a in (memo.data.get(key(*p)) for p in pts) if a and a.get("city"))
        if not said:
            continue
        name, n = said.most_common(1)[0]
        city = next((c for c in found.cities[b.province_id] if c.pk == b.city_id), None)
        if city and n * 2 > len(pts) and found.city(city.province, name) is None:
            found.also_called(city, name)
            learned += 1
    return learned


def place_in_counties(memo, found):
    """Notes which county Neshan puts each city in, and gives a city with no
    county the one most of its points are in. Returns how many were given one."""
    votes = defaultdict(Counter)
    for a in memo.data.values():
        if not a or not a.get("city") or not a.get("county"):
            continue
        prov = found.prov(a)
        city = found.city(prov, a["city"])
        if city:
            found.seen_in[(prov.pk, places.loose(a["county"].removeprefix("شهرستان").strip()))][city.pk] += 1
            votes[city.pk][a["county"]] += 1
    given = 0
    with transaction.atomic():
        for rows in found.cities.values():
            for c in rows:
                if c.county_id is None and votes[c.pk]:
                    c.county = found.county(c.province, votes[c.pk].most_common(1)[0][0])
                    if c.county:
                        City.objects.filter(pk=c.pk).update(county=c.county)
                        given += 1
    return given


def build(memo, villages=(), say=print, density=DENSITY):
    """Writes what the answers say: cities Neshan names that the list lacks,
    districts and neighborhoods of every city, and villages."""
    found = Places()
    stats = Counter()
    stats["outlines tied by place"] = len(link_outlines(found))
    stats["other names of cities"] = learn_names(memo, found, density)
    stats["cities given their county"] = place_in_counties(memo, found)
    # 1. cities the CRM's list does not have yet
    unknown = Counter()
    for a in memo.data.values():
        prov = a and found.prov(a)
        if prov and a.get("city") and not found.city(prov, a["city"]):
            unknown[(prov.pk, a["city"], a.get("county") or "")] += 1
    provs = {p.pk: p for p in found.provs}
    elsewhere = {places.loose(x) for rows in found.cities.values() for c in rows for x in [c.name, *places.other_names(c)]}
    with transaction.atomic():
        for (prov_id, name, county), n in unknown.items():
            # a city of this name in another province is a border point Neshan places across the line
            if places.loose(name) in elsewhere:
                stats["names of a city in another province"] += 1
                continue
            if n < NEW_CITY_POINTS or found.city(provs[prov_id], name):
                continue
            # one letter from a single listed city is that city spelled otherwise
            near = [c for c in found.cities[prov_id] if places.close(c.name, name)]
            if len(near) == 1:
                found.also_called(near[0], name)
                stats["cities spelled otherwise"] += 1
                continue
            city = found.add_city(provs[prov_id], name, county)
            Boundary.objects.filter(level="city", source="neshan", city=None, province_id=prov_id, name=name).update(city=city)
            stats["new cities"] += 1
    # 2. neighborhoods and districts, by city
    hoods = defaultdict(lambda: {"name": "", "zones": Counter(), "lat": 0.0, "lng": 0.0, "n": 0})
    for k, a in memo.data.items():
        if not a or not a.get("city") or not a.get("neighbourhood"):
            continue
        city = found.city(found.prov(a), a["city"])
        if not city:
            continue
        h = hoods[(city.pk, norm_name(a["neighbourhood"]))]
        lat, lng = map(float, k.split(","))
        h.update(name=h["name"] or a["neighbourhood"], lat=h["lat"] + lat, lng=h["lng"] + lng, n=h["n"] + 1)
        h["zones"][a.get("municipality_zone") or ""] += 1
    cities = {c.pk: c for c in City.objects.filter(pk__in={c for c, _ in hoods})}
    say(f"{len(hoods)} neighborhoods in {len(cities)} cities")
    outlined = set(Boundary.objects.filter(level="hood").exclude(neighborhood=None).values_list("neighborhood_id", flat=True))
    with transaction.atomic():
        for (city_id, _), h in hoods.items():
            zone = next((z for z, _ in h["zones"].most_common() if z), "")
            _, hood = places.confirm(cities[city_id], zone, h["name"])
            # an outline gives the better centre; otherwise every point Neshan named so counts
            if hood.pk not in outlined:
                Neighborhood.objects.filter(pk=hood.pk).update(lat=h["lat"] / h["n"], lng=h["lng"] / h["n"])
            stats["neighborhoods"] += 1
    # 3. villages: Neshan's name where it gives one, under the county's town
    with transaction.atomic():
        for v in villages:
            a = memo.data.get(key(round(v["lat"], 5), round(v["lng"], 5)))
            if a is None:
                stats["villages not asked"] += 1
                continue
            prov = found.prov(a) if a else None
            if a and a.get("city") and found.city(prov, a["city"]):
                stats["villages inside a city"] += 1  # Neshan counts the place as part of a city now
                continue
            county = found.county(prov, a.get("county")) if a else None
            if not county or not county.seat_id:
                stats["villages with no county town"] += 1
                continue
            name = (a.get("village") or v["name"]).strip()[:80]
            row, made = Village.objects.get_or_create(city_id=county.seat_id, name=name, defaults={
                "county": county, "lat": v["lat"], "lng": v["lng"], "osm_id": v.get("id"), "verified": bool(a.get("village"))})
            if not made and row.county_id != county.pk:
                Village.objects.filter(pk=row.pk).update(county=county)
            stats["villages" if made else "villages of a name already there"] += 1
    say(" · ".join(f"{k}: {n}" for k, n in stats.items()))
    return stats


def city_centres(say=print, geocode=None, towns=()):
    """Gives every city without one a centre: the middle of its Neshan
    outline, or else Neshan's geocoding of «province city», kept only when it
    falls inside that province, or else OpenStreetMap's point for a place of
    that name in that province, when there is just one of its kind.
    Returns (from outlines, geocoded, not found)."""
    from shapely.geometry import Point
    geocode = geocode or neshan.geocode
    provs = {b.province_id: _geom(b) for b in Boundary.objects.filter(level="province", review=False).exclude(province=None)}
    outlined = done = missed = 0
    with transaction.atomic():
        for b in Boundary.objects.filter(level="city", review=False, city__lat=None).exclude(city=None).select_related("city"):
            geom = _geom(b)
            middle = geom.centroid if geom.contains(geom.centroid) else geom.representative_point()
            City.objects.filter(pk=b.city_id, lat=None).update(lat=round(middle.y, 6), lng=round(middle.x, 6))
            outlined += 1
    for c in City.objects.filter(lat=None).select_related("province"):
        time.sleep(PAUSE)
        try:
            point = geocode(f"{c.province.name} {c.name}", c.province.name, c.name)
        except neshan.NeshanError as e:
            if any(x in str(e) for x in PASSING):
                missed += 1
                continue
            raise
        area = provs.get(c.province_id)
        if point and (area is None or area.buffer(0.05).covers(Point(point[1], point[0]))):
            City.objects.filter(pk=c.pk).update(lat=round(point[0], 6), lng=round(point[1], 6))
            done += 1
        else:
            missed += 1
    from_osm = 0
    if towns:
        from shapely.strtree import STRtree
        ids = list(provs)
        tree = STRtree([provs[i] for i in ids])
        by_name = defaultdict(list)
        rank = {"city": 0, "town": 1, "suburb": 2, "village": 3, "hamlet": 4}
        for t in towns:
            p = Point(t["lng"], t["lat"])
            hit = tree.query(p, predicate="within")
            if len(hit):
                by_name[(ids[hit[0]], places.loose(t["name"]))].append(t)
        for c in City.objects.filter(lat=None):
            names = [places.loose(n) for n in [c.name, *places.other_names(c)]]
            found = [t for n in names for t in by_name.get((c.province_id, n), [])]
            if not found:
                # a spelling one letter away, when only one name in the province is that near
                near = {k[1] for k in by_name if k[0] == c.province_id and any(places.close(k[1], n) for n in names)}
                if len(near) == 1:
                    found = by_name[(c.province_id, near.pop())]
            best = min((rank.get(t["kind"], 9) for t in found), default=None)
            top = [t for t in found if rank.get(t["kind"], 9) == best]
            if len({(t["lat"], t["lng"]) for t in top}) == 1:
                City.objects.filter(pk=c.pk).update(lat=round(top[0]["lat"], 6), lng=round(top[0]["lng"], 6))
                from_osm += 1
    missed = City.objects.filter(lat=None).count()
    say(f"centres from outlines: {outlined} · geocoded: {done} · from OpenStreetMap: {from_osm} · still none: {missed}")
    return outlined, done, missed
