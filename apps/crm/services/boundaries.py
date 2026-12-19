"""Outlines of places for the map, and how they get their names.

OpenStreetMap has the shapes and Neshan has the names, and Neshan is the
reference: Vumelk stores its neighborhoods from the same reverse geocoding.
So a shape is named by asking Neshan about a few points inside it. Shapes
that end up with one name are joined; a shape with no clear answer is kept
aside for review instead of being guessed.
"""
import gzip
import json
import logging
import math
import time
from collections import Counter, defaultdict
from pathlib import Path

from django.conf import settings
from django.db import transaction

from apps.crm.models import Boundary, BoundaryMiss, City, Neighborhood, Province
from apps.crm.services import places
from apps.integrations import neshan
from apps.integrations.vumelk import norm_name

log = logging.getLogger("apps.places")
DATA = Path(settings.BASE_DIR) / "apps/crm/data/boundaries.json.gz"
POINTS = 3
PAUSE = 0.12
REGION_TOLERANCE = 0.002
# --refine: points asked per km² of an outline, within these bounds
DENSITY, FEWEST, MOST = 6, 8, 30
# another name splits an outline only with this many points and this share,
# so a few points that see the neighbour across a street do not
SPLIT_POINTS, SPLIT_SHARE = 2, 0.2
# a district moves to the city Neshan names for it with this many points
SETTLE_POINTS = 5
# gaps between outlines smaller than this (km²) are slivers, not land to name
GAP_SMALLEST = 0.02


def read_data():
    with gzip.open(DATA, "rt", encoding="utf-8") as f:
        return json.load(f)


def _box(geom):
    west, south, east, north = geom.bounds
    return {"south": south, "west": west, "north": north, "east": east}


def _row(geom, **kw):
    from shapely.geometry import mapping
    return Boundary(geometry=json.dumps(mapping(geom), separators=(",", ":")), **_box(geom), **kw)


def inner_points(geom, n):
    """n points spread inside a shape, its most central one first."""
    from shapely.geometry import Point
    points = [geom.representative_point()]
    west, south, east, north = geom.bounds
    grid = [Point(west + (east - west) * i / 6, south + (north - south) * j / 6) for i in range(1, 6) for j in range(1, 6)]
    inside = [p for p in grid if geom.contains(p)]
    step = max(len(inside) // max(n - 1, 1), 1)
    points += inside[::step]
    return points[:n]


def _ask(point):
    for wait in (0, 2, 8):  # a slow moment or «too many requests» passes
        time.sleep(wait or PAUSE)
        try:
            return places.lookup(round(point.y, 5), round(point.x, 5))
        except neshan.NeshanError as e:
            if not any(x in str(e) for x in ("زیاد است", "برقرار نشد")) or wait == 8:
                raise
    return None


def vote(geom, n=POINTS, heard=None):
    """(neighborhood, zone) Neshan gives most of a shape. Either is empty when
    no value has a majority of the points. heard collects (point, answer)."""
    points = inner_points(geom, n)
    answers = [_ask(p) or {} for p in points]
    if heard is not None:
        heard.extend(zip(points, answers))

    def top(field):
        values = [a.get(field, "") for a in answers]
        found = Counter(norm_name(v) for v in values if v).most_common(1)
        if not found or found[0][1] * 2 <= len(values):
            return ""
        return next(v for v in values if v and norm_name(v) == found[0][0])
    return top("neighbourhood"), top("municipality_zone")


def load_city(city, rows, points=POINTS, say=print):
    """Replaces a city's OpenStreetMap outlines. Asks Neshan first and writes
    at the end, so running out of quota leaves the city as it was; lookups
    are cached, so running it again soon after costs little."""
    from shapely.geometry import shape
    from shapely.ops import unary_union

    rows = [dict(r, geom=shape(r["geometry"]).buffer(0)) for r in rows]
    outline = next((r for r in rows if r["kind"] == "city"), None)
    zones, hoods, aside, heard = {}, {}, [], []
    for r in rows:
        if r["kind"] == "district":
            zone = vote(r["geom"], points, heard)[1]
            if zone:
                zones.setdefault(zone, []).append(r)
            else:
                aside.append(r)
    say(f"{len(zones)} districts")
    for r in rows:
        if r["kind"] != "hood":
            continue
        name, zone = vote(r["geom"], points, heard)
        if name:
            entry = hoods.setdefault(norm_name(name), {"name": name, "zone": zone, "parts": []})
            entry["zone"] = entry["zone"] or zone
            entry["parts"].append(r)
        else:
            aside.append(r)
    say(f"{len(hoods)} neighborhoods, {len(aside)} shapes without a clear name")

    made = []
    with transaction.atomic():
        city.boundaries.filter(source="osm").delete()
        if outline:
            made.append(_row(outline["geom"], level="city", name=city.name, province=city.province, city=city, source="osm"))
        by_ref = {}
        for zone, parts in zones.items():
            dist, _ = places.confirm(city, zone, "")
            geom = unary_union([r["geom"] for r in parts])
            made.append(_row(geom, level="district", name=dist.name, city=city, district=dist, source="osm"))
            by_ref.update({r["ref"]: dist for r in parts})
        for entry in hoods.values():
            dist, hood = places.confirm(city, entry["zone"], entry["name"])
            geom = unary_union([r["geom"] for r in entry["parts"]])
            # Better than geocoding the name, which can land on a namesake elsewhere in the city.
            middle = geom.representative_point()
            Neighborhood.objects.filter(pk=hood.pk).update(lat=middle.y, lng=middle.x)
            made.append(_row(geom, level="hood", name=hood.name, city=city, district=dist, neighborhood=hood, source="osm"))
        for r in rows:
            if r["kind"] == "area":
                made.append(_row(r["geom"], level="area", name=r["name"], city=city, district=by_ref.get(r["district_ref"]), source="osm"))
        for r in aside:
            made.append(_row(r["geom"], level=r["kind"], name=r["name"][:120] or "بی‌نام", city=city, source="osm", review=True,
                             note=f"نشان نام روشنی نداد · OSM {r['ref']}"))
        Boundary.objects.bulk_create(made)
    settle(city, heard, say)
    return made


_loose = places.loose


def load_regions(say=print):
    """Provinces and cities, straight from Neshan's Region service. Despite
    its documentation the list holds cities, not counties. A city missing from
    the CRM's list is still drawn under its province."""
    from shapely import wkt
    Boundary.objects.filter(source="neshan").delete()
    made = []
    for item in neshan.province_shapes():
        name = item["name"].removeprefix("استان").strip()
        prov = next((p for p in Province.objects.all() if norm_name(p.name) == norm_name(name)), None)
        if not prov:
            say(f"not in the list: {name}")
            continue
        made.append(_row(wkt.loads(item["geometry"]).simplify(REGION_TOLERANCE), level="province", name=prov.name, province=prov, source="neshan"))
        cities = list(prov.cities.all())
        loose = {_loose(c.name): c for c in cities}
        for town in neshan.city_shapes(item["id"]):
            label = town["name"].removeprefix("شهرستان").strip()
            city = places._city_named(cities, label) or loose.get(_loose(label))
            made.append(_row(wkt.loads(town["geometry"]).simplify(REGION_TOLERANCE / 2), level="city", name=label, province=prov, city=city, source="neshan"))
    Boundary.objects.bulk_create(made)
    return made + _other_cities(say)


def _other_cities(say):
    """OpenStreetMap's outline for cities Neshan has none for. No names to
    settle here, so this costs no requests."""
    drawn = set(Boundary.objects.filter(level="city").exclude(city=None).values_list("city_id", flat=True))
    known = {(_loose(c.province.name), _loose(c.name)): c for c in City.objects.select_related("province").exclude(pk__in=drawn)}
    made = []
    for r in read_data():
        city = known.pop((_loose(r["province"]), _loose(r["name"])), None) if r["kind"] == "city" else None
        if city:
            from shapely.geometry import shape
            made.append(_row(shape(r["geometry"]).buffer(0), level="city", name=city.name, province=city.province, city=city, source="osm"))
    Boundary.objects.bulk_create(made)
    say(f"{len(made)} cities from OpenStreetMap, {len(known)} with no outline")
    return made


def align(city, say=print):
    """Reports neighborhoods of a city Neshan does not call by their name,
    with a guess at the right one. Only a guess: the point comes from
    geocoding the old name, which can land on a street of a similar name at
    the other end of the city. merge_names() does the merging."""
    shaped = set(city.boundaries.exclude(neighborhood=None).values_list("neighborhood_id", flat=True))
    for hood in city.neighborhoods.exclude(pk__in=shaped):
        point = neshan.geocode(f"{city.province.name} {city.name} {hood.name}", city.province.name, city.name)
        if not point:
            say(f"{hood.name}: not found")
            continue
        name = places.lookup(*point)["neighbourhood"]
        target = places._find_hood(city, name) if name else None
        if not target or target.pk == hood.pk:
            say(f"{hood.name}: stays ({name or 'Neshan has no name here'})")
        else:
            say(f"{hood.name} → {target.name}?")


def merge_names(city, pairs, say=print):
    """Merges neighborhoods given as (old name, Neshan's name). Nothing is
    merged unless both names are found."""
    rows = list(city.neighborhoods.all())
    found = [(places._named(rows, old), places._named(rows, new), old, new) for old, new in pairs]
    missing = [x for hood, target, old, new in found for x, row in ((old, hood), (new, target)) if not row]
    if missing:
        raise ValueError("not found: " + "، ".join(missing))
    for hood, target, old, new in found:
        places.merge_hood(hood, target)
        say(f"{old} → {new}")


# ── refining outlines with Neshan's own division ──

def _km2(geom):
    if geom.is_empty:
        return 0.0
    return geom.area * 111.0 * 111.0 * math.cos(math.radians(geom.centroid.y))


def points_for(geom, density=DENSITY, fewest=FEWEST):
    """Points to ask in a shape. The cap grows with the density asked for."""
    return max(fewest, min(MOST * density // DENSITY, round(_km2(geom) * density)))


def _mine(city, a):
    """Whether an answer is about this city. Neshan leaves the city empty
    outside any city, and names another one beyond the border."""
    return not a.get("city") or places._city_named([city], a["city"]) is not None


def _label(city, a):
    """An answer's name key: '' where Neshan gives no name, None for a point
    Neshan places in another city, which is not this city's to name."""
    return norm_name(a.get("neighbourhood", "")) if _mine(city, a) else None


def _geom(b):
    from shapely.geometry import shape
    return shape(json.loads(b.geometry)).buffer(0)


def _put(b, geom):
    """Gives an outline a new shape in place, so what refers to it stays."""
    from shapely.geometry import mapping
    b.geometry = json.dumps(mapping(geom), separators=(",", ":"))
    for k, v in _box(geom).items():
        setattr(b, k, v)
    b.save(update_fields=["geometry", "south", "west", "north", "east"])


def _grow_or_make(city, entry, made, stats):
    """Writes the parts found for one name: they join the neighborhood's
    outline when it has one, or become its outline."""
    from shapely.ops import unary_union
    zone = next((z for z, _ in entry["zones"].most_common() if z), "")
    dist, hood = places.confirm(city, zone, entry["name"])
    rest = Boundary.objects.filter(level="hood", review=False, neighborhood=hood).first()
    if rest:
        _put(rest, unary_union([_geom(rest), *entry["parts"]]).buffer(0))
        stats["grown"] += 1
        return
    geom = unary_union(entry["parts"]).buffer(0)
    middle = geom.representative_point()
    Neighborhood.objects.filter(pk=hood.pk).update(lat=middle.y, lng=middle.x)
    made.append(_row(geom, level="hood", name=hood.name, city=city, district=dist, neighborhood=hood, source="osm"))


def grid_points(geom, n):
    """About n points spread evenly inside a shape, its most central first."""
    from shapely import prepared
    from shapely.geometry import Point
    prepared.prep(geom)
    west, south, east, north = geom.bounds
    side = max(2, math.ceil(math.sqrt(n * (east - west) * (north - south) / max(geom.area, 1e-12))) + 1)
    inside = []
    while len(inside) < n and side < 60:
        inside = [p for p in (Point(west + (east - west) * (i + .5) / side, south + (north - south) * (j + .5) / side)
                              for i in range(side) for j in range(side)) if geom.contains(p)]
        side += 2
    step = max(len(inside) / max(n - 1, 1), 1)
    return [geom.representative_point()] + [inside[int(k * step)] for k in range(min(n - 1, len(inside)))]


def _cut(geom, labelled):
    """The shape divided between names: each part is where the points of that name are nearest."""
    from shapely import voronoi_polygons
    from shapely.geometry import MultiPoint
    from shapely.ops import unary_union
    seen, points = set(), []
    for p, label in labelled:
        key = (round(p.x, 6), round(p.y, 6))
        if key not in seen:
            seen.add(key)
            points.append((p, label))
    cells = voronoi_polygons(MultiPoint([p for p, _ in points]), extend_to=geom)
    parts = defaultdict(list)
    for cell in cells.geoms:
        label = next((lb for p, lb in points if cell.covers(p)), None)
        if label is not None:
            parts[label].append(cell.intersection(geom))
    return {k: unary_union(v).buffer(0) for k, v in parts.items()}


def _outlines(city, only=()):
    rows = list(city.boundaries.filter(level="hood", review=False).select_related("neighborhood"))
    if not only:
        return rows
    keys = {norm_name(x) for x in only}
    picked = [b for b in rows if norm_name(b.name) in keys]
    missing = keys - {norm_name(b.name) for b in picked}
    if missing:
        raise ValueError("no outline named: " + "، ".join(sorted(missing)))
    return picked


def refine_plan(city, only=(), density=DENSITY):
    rows = _outlines(city, only)
    return sum(points_for(_geom(b), density) for b in rows), len(rows)


def refine_city(city, ask=None, say=print, only=(), density=DENSITY, share=SPLIT_SHARE):
    """Asks Neshan about a grid of points in the neighborhood outlines of a
    city (all of them, or those named in only) and divides an outline where
    Neshan divides that ground between several neighborhoods. Points recorded
    by note_point() count as answers too. Asks first and writes at the end,
    like load_city(). A larger density with share 0 finds a neighborhood that
    takes only a corner of an outline. Points Neshan places in another city
    are left out: that city is not this one's to name."""
    from shapely.geometry import Point
    ask = ask or _ask
    outlines = _outlines(city, only)
    misses = defaultdict(list)
    for m in BoundaryMiss.objects.filter(boundary__in=outlines, neshan_city=""):
        misses[m.boundary_id].append((Point(m.lng, m.lat), {"neighbourhood": m.name, "municipality_zone": m.zone}))
    found = {}  # name key → {"name", "zones": Counter, "parts": []}
    stats = Counter()
    for n, b in enumerate(outlines, 1):
        geom = _geom(b)
        answers = [(p, ask(p) or {}) for p in grid_points(geom, points_for(geom, density))] + misses[b.pk]
        labelled = [(p, lb) for p, a in answers if (lb := _label(city, a)) is not None]
        for p, a in answers:
            key = _label(city, a)
            if key:
                entry = found.setdefault(key, {"name": a["neighbourhood"], "zones": Counter(), "parts": []})
                entry["zones"][a.get("municipality_zone", "")] += 1
        counts = Counter(lb for _, lb in labelled if lb)
        total = sum(counts.values())
        kept = [k for k, c in counts.items() if c >= SPLIT_POINTS and c >= share * total]
        if not kept:
            own = norm_name(b.name)
            found.setdefault(own, {"name": b.name, "zones": Counter(), "parts": []})["parts"].append(geom)
            stats["kept"] += 1
        elif len(kept) == 1:
            found[kept[0]]["parts"].append(geom)
            stats["kept" if kept[0] == norm_name(b.name) else "renamed"] += 1
        else:
            for key, part in _cut(geom, [(p, lb) for p, lb in labelled if lb in kept]).items():
                if not part.is_empty:
                    found[key]["parts"].append(part)
            stats["split"] += 1
        if n % 25 == 0:
            say(f"{n}/{len(outlines)} outlines")
    made = []
    with transaction.atomic():
        Boundary.objects.filter(pk__in=[b.pk for b in outlines]).delete()  # their misses go with them
        for entry in found.values():
            if entry["parts"]:
                # a part of a neighborhood whose outline was not asked about joins that outline
                _grow_or_make(city, entry, made, stats)
        Boundary.objects.bulk_create(made)
    say(f"{stats['kept']} kept, {stats['renamed']} renamed, {stats['split']} divided, "
        f"{stats['grown']} others grown · {len(made)} outlines written")
    return made, stats


def _solid(geom):
    """A shape without the slivers a difference leaves along shared edges."""
    from shapely.ops import unary_union
    pieces = getattr(geom, "geoms", [geom])
    return unary_union([g for g in pieces if g.geom_type in ("Polygon", "MultiPolygon") and _km2(g) >= GAP_SMALLEST]).buffer(0)


def gap_parts(city):
    """Ground inside a city's districts (or the city, without districts) that
    no neighborhood outline covers, as separate pieces, slivers left out."""
    from shapely.ops import unary_union
    rows = city.boundaries.filter(review=False)
    land = [_geom(b) for b in rows.filter(level="district")]
    if not land:
        outline = _city_shape(city)
        land = [_geom(outline)] if outline else []
    hoods = [_geom(b) for b in rows.filter(level="hood")]
    if not land or not hoods:
        return []
    gap = unary_union(land).difference(unary_union(hoods))
    pieces = getattr(gap, "geoms", [gap])
    return [g for g in pieces if g.geom_type in ("Polygon", "MultiPolygon") and _km2(g) >= GAP_SMALLEST]


def _gap_points(geom, density):
    return points_for(geom, density, fewest=3)


def fill_plan(city, density=DENSITY):
    parts = gap_parts(city)
    return sum(_gap_points(g, density) for g in parts), len(parts), round(sum(_km2(g) for g in parts), 1)


def fill_gaps(city, ask=None, say=print, density=DENSITY):
    """Asks Neshan about points in the gaps between outlines and gives each
    piece to the neighborhood Neshan names there: it joins that outline, or
    becomes a new one. Ground Neshan names no neighborhood for stays empty,
    as it does in Vumelk. File points recorded in gaps count as answers."""
    from shapely.geometry import Point
    ask = ask or _ask
    parts = gap_parts(city)
    reported = [(Point(m.lng, m.lat), {"neighbourhood": m.name, "municipality_zone": m.zone}, m.pk)
                for m in BoundaryMiss.objects.filter(city=city, boundary=None, neshan_city="")]
    found, used, stats = {}, [], Counter()
    for n, g in enumerate(parts, 1):
        answers = [(p, ask(p) or {}) for p in grid_points(g, _gap_points(g, density))]
        for p, a, pk in reported:
            if g.covers(p):
                answers.append((p, a))
                used.append(pk)
        labelled = [(p, lb) for p, a in answers if (lb := _label(city, a)) is not None]
        counts = Counter(lb for _, lb in labelled)
        keep = {k for k, c in counts.items() if c >= SPLIT_POINTS or c == len(labelled)}
        if not any(keep):
            stats["unnamed"] += 1
            continue
        for p, a in answers:
            key = _label(city, a)
            if key and key in keep:
                entry = found.setdefault(key, {"name": a["neighbourhood"], "zones": Counter(), "parts": []})
                entry["zones"][a.get("municipality_zone", "")] += 1
        pieces = {next(iter(keep)): g} if len(keep) == 1 else _cut(g, [(p, lb) for p, lb in labelled if lb in keep])
        for key, piece in pieces.items():
            if key and not piece.is_empty:
                found[key]["parts"].append(piece)
        stats["named"] += 1
        if n % 25 == 0:
            say(f"{n}/{len(parts)} gaps")
    made = []
    with transaction.atomic():
        for entry in found.values():
            _grow_or_make(city, entry, made, stats)
        Boundary.objects.bulk_create(made)
        BoundaryMiss.objects.filter(pk__in=used).delete()
    say(f"{len(parts)} gaps: {stats['named']} named, {stats['unnamed']} with no name at Neshan · "
        f"{stats['grown']} outlines grown, {len(made)} new")
    return made, stats


def settle(city, heard, say=print):
    """Moves a district Neshan places in another city of the province there,
    with all in it. Neshan puts Tehran's district 20 in the city of Rey, and
    Vumelk stores what Neshan says, so the CRM follows. heard: (point, answer)
    pairs. The district's ground leaves this city's own outline too."""
    others = list(City.objects.filter(province=city.province_id).exclude(pk=city.pk).select_related("province"))
    moved = []
    for b in list(city.boundaries.filter(level="district", review=False).exclude(district=None).select_related("district")):
        geom = _geom(b)
        west, south, east, north = geom.bounds
        names, raw = Counter(), {}
        for p, a in heard:
            if a and a.get("city") and west <= p.x <= east and south <= p.y <= north and geom.covers(p):
                names[norm_name(a["city"])] += 1
                raw[norm_name(a["city"])] = a["city"]
        if not names:
            continue
        top, count = names.most_common(1)[0]
        to = places._city_named(others, raw[top])
        if not to or count < SETTLE_POINTS or count * 2 <= sum(names.values()):
            continue
        with transaction.atomic():
            dist, mixed = places.move_district(b.district, to)
            for row in city.boundaries.filter(level="city", source="osm"):
                _put(row, _solid(_geom(row).difference(geom)))
            if not to.boundaries.filter(level="city", review=False).exists():
                _row(geom, level="city", name=to.name, province=to.province, city=to, source="osm").save()
        say(f"{dist.name}: moved to {to.name} ({count} of {sum(names.values())} points)"
            + (f", {mixed} requests ask for both cities" if mixed else ""))
        moved.append((dist, to, mixed))
    return moved


def note_point(city, lat, lng, r, other_city=""):
    """Records a file point Neshan describes otherwise than the CRM: another
    neighborhood than the outline it falls in, a name where the city has
    outlines but none here, or another city than the file's."""
    from shapely.geometry import Point
    name = (r.get("neighbourhood") or "")[:120]
    p = Point(lng, lat)
    near = Boundary.objects.filter(city=city, level="hood", review=False, south__lte=lat, north__gte=lat,
                                   west__lte=lng, east__gte=lng).select_related("neighborhood")
    holder = next((b for b in near if _geom(b).covers(p)), None)
    row = {"city": city, "boundary": holder, "name": name, "zone": (r.get("municipality_zone") or "")[:10],
           "lat": round(lat, 4), "lng": round(lng, 4)}
    if other_city:
        return BoundaryMiss.objects.create(neshan_city=other_city[:60], **row)
    if not name:
        return None
    if holder:
        known = {norm_name(holder.name)}
        if holder.neighborhood_id:
            known |= {norm_name(x) for x in holder.neighborhood.known_as.split("\n") if x}
        if norm_name(name) in known:
            return None
    elif not city.boundaries.filter(level="hood", review=False).exists():
        return None  # a city with no outlines has no gaps to report
    return BoundaryMiss.objects.create(**row)


def _shape(b):
    return {"level": b.level, "name": b.name, "source": b.source, "prov": b.province_id, "city": b.city_id,
            "dist": b.district_id, "hood": b.neighborhood_id, "geometry": json.loads(b.geometry)}


def _city_shape(city):
    """Neshan's outline when it has one, OpenStreetMap's otherwise."""
    rows = city.boundaries.filter(level="city", review=False)
    return rows.filter(source="neshan").first() or rows.first()


def for_selection(prov=None, city=None, dists=(), hoods=()):
    """What to draw for a chosen place: the place itself and, faintly, the
    parts it divides into. Empty when no outline is known for it."""
    live = Boundary.objects.filter(review=False)
    if hoods:
        chosen = list(live.filter(level="hood", neighborhood__in=hoods))
        return chosen, []
    if dists:
        chosen = list(live.filter(level="district", district__in=dists))
        return chosen, list(live.filter(level__in=("area", "hood"), district__in=dists))
    if city:
        row = _city_shape(city)
        parts = list(live.filter(level="district", city=city)) or list(live.filter(level="hood", city=city))
        return ([row] if row else []), parts
    if prov:
        return list(live.filter(level="province", province=prov)), list(live.filter(level="city", province=prov, source="neshan"))
    return [], []


def country(tolerance=0.02):
    """Every province, simplified to about two kilometres: the map's view from afar."""
    from shapely.geometry import mapping
    from django.core.cache import cache
    key = f"geo:country:{tolerance}:{Boundary.objects.filter(level='province').count()}"
    found = cache.get(key)
    if found is None:
        found = []
        for b in Boundary.objects.filter(level="province", review=False).order_by("name"):
            row = _shape(b)
            row["geometry"] = mapping(_geom(b).simplify(tolerance, preserve_topology=True))
            found.append(row)
        cache.set(key, found, 24 * 3600)
    return found


def payload(chosen, parts):
    box = None
    if chosen:
        box = [min(b.south for b in chosen), min(b.west for b in chosen), max(b.north for b in chosen), max(b.east for b in chosen)]
    return {"bounds": box, "shapes": [_shape(b) for b in chosen], "parts": [_shape(b) for b in parts]}

