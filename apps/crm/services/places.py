"""Provinces and cities come from the official list; districts and
neighborhoods are learned.

No reliable list of districts and neighborhoods exists for all of Iran, and
many towns have neither. So a property only has to have a city. When someone
saves a file with a point on the map, the district and neighborhood Neshan
reports there are stored and counted. Testing real points showed the shapes
this has to handle:

- Tehran, Mashhad, Isfahan, Shiraz: district and neighborhood;
- Tabriz, Karaj, Ahvaz, Qom and most cities: a neighborhood with no district;
- small towns: only the city;
- villages: not even a city, just the county.

A city's districts and neighborhoods become choices in forms and filters
only once there are enough trustworthy ones (MIN_DISTRICTS, MIN_HOODS).
Until then they are set from the map alone. A name is trustworthy when it
was seen on SEEN_ENOUGH files, or comes from a verified list.

A neighborhood belongs to its district: when districts are open in a city,
a neighborhood is offered under its district only.
"""
import logging
import re

from django.core.cache import cache
from django.db import transaction
from django.db.models import F as DbF
from django.db.models import Q

from apps.crm import fa as F
from apps.crm.models import City, County, District, Neighborhood, Province
from apps.integrations import neshan
from apps.integrations.vumelk import norm_name

log = logging.getLogger("apps.places")
MIN_HOODS = 10
MIN_DISTRICTS = 3
SEEN_ENOUGH = 2
REVERSE_TTL = 24 * 3600
LOCKED_NOTE = "منطقه و محله بعد از تعیین محل روی نقشه مشخص می‌شوند."
TRUSTED = Q(verified=True) | Q(seen__gte=SEEN_ENOUGH)


def lookup(lat, lng):
    """Neshan's reverse geocoding for a point, cached. Raises NeshanError."""
    key = f"geo:rev:{lat:.5f}:{lng:.5f}"
    r = cache.get(key)
    if r is None:
        r = neshan.reverse(lat, lng)
        cache.set(key, r, REVERSE_TTL)
    return r


def _named(items, name):
    key = norm_name(name)
    return next((x for x in items if norm_name(x.name) == key), None) if key else None


def loose(name):
    """A name with the differences Neshan and the official list disagree on
    taken out: «آرادان» and «ارادان», «قائن» and «قاین», «نکاء» and «نکا»."""
    return norm_name(name).translate(str.maketrans({"آ": "ا", "أ": "ا", "إ": "ا", "ئ": "ی", "ؤ": "و", "ء": None, " ": None}))


def _city_named(qs, name):
    """Neshan says «جزیره کیش» where the list says «کیش», and the like; then
    spelling apart, and the other names Neshan is known to use for a city."""
    candidates = (name, name.removeprefix("جزیره "), name.removeprefix("بندر "), f"بندر {name}")
    for candidate in candidates:
        city = _named(qs, candidate)
        if city:
            return city
    keys = {loose(c) for c in candidates if c}
    return next((c for c in qs if loose(c.name) in keys), None) or \
        next((c for c in qs if keys & {loose(x) for x in other_names(c)}), None)


def close(a, b):
    """Two names one letter apart, once spelling is set aside: «هشجین» and
    «هشتجین», «کمشجه» and «کمشچه». Short names are too easily alike to count."""
    a, b = loose(a), loose(b)
    if a == b or min(len(a), len(b)) < 4 or abs(len(a) - len(b)) > 1:
        return a == b
    if len(a) > len(b):
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i + (len(a) == len(b)):] == b[i + 1:]


def other_names(city):
    """The parts of a listed name («هشتپر (تالش)», «کارزین/فتح آباد») and what Neshan calls the city."""
    parts = [x.strip() for x in re.split(r"[()/]", city.name) if x.strip()] if re.search(r"[()/]", city.name) else []
    return parts + [x for x in getattr(city, "known_as", "").splitlines() if x]


def find_city(r):
    """The CRM province and city of a Neshan address, and whether the point
    lies outside any city, in which case the city is the county's centre."""
    prov = _named(Province.objects.all(), (r["state"] or "").removeprefix("استان").strip())
    cities = list(City.objects.filter(province=prov).select_related("province") if prov
                  else City.objects.select_related("province"))
    city = _city_named(cities, r["city"]) if r["city"] else None
    county = (r["county"] or "").removeprefix("شهرستان").strip()
    outside = False
    if not city and county:
        row = find_county(prov, county)
        city = _city_named(cities, county) or (row.seat if row else None)
        outside = bool(city)
    return (prov or (city.province if city else None)), city, outside


def find_county(prov, name, rows=None):
    """A county of a province by the name Neshan gives it («شهرستان نطنز»)."""
    key = loose((name or "").removeprefix("شهرستان").strip())
    if not prov or not key:
        return None
    rows = rows if rows is not None else County.objects.filter(province=prov).select_related("seat")
    return next((c for c in rows if loose(c.name) == key), None)


def zone_name(zone):
    return f"منطقه {F.fa(zone)}" if zone else ""


def _find_district(city, zone):
    key = norm_name(zone_name(zone))
    if not key:
        return None
    rows = list(city.districts.all())
    return next((d for d in rows if norm_name(d.name) == key), None) or \
        next((d for d in rows if norm_name(d.name).startswith(key) and not norm_name(d.name)[len(key):][:1].isdigit()), None)


def _find_hood(city, name, district=None):
    rows = list(city.neighborhoods.all())
    if district:
        hit = _named([h for h in rows if h.district_id == district.pk], name)
        if hit:
            return hit
    key = norm_name(name)
    return _named(rows, name) or next((h for h in rows if key and key in map(norm_name, h.known_as.split("\n"))), None)


def read(r, city):
    """The stored district and neighborhood for a Neshan address, creating nothing."""
    if not city or not r:
        return None, None
    dist = _find_district(city, r["municipality_zone"])
    hood = _find_hood(city, r["neighbourhood"], dist)
    if hood and hood.district_id:
        dist = hood.district
    return dist, hood


@transaction.atomic
def learn(city, r):
    """Stores and counts the district and neighborhood of a saved point."""
    dist, hood = read(r, city)
    if r["municipality_zone"] and not dist:
        dist = District.objects.create(city=city, name=zone_name(r["municipality_zone"]))
    if dist:
        District.objects.filter(pk=dist.pk).update(seen=DbF("seen") + 1)
    name = r["neighbourhood"][:60]
    if name and not hood:
        hood = Neighborhood.objects.create(city=city, district=dist, name=name)
    if hood:
        Neighborhood.objects.filter(pk=hood.pk).update(seen=DbF("seen") + 1)
        if dist and not hood.district_id:
            hood.district = dist
            hood.save(update_fields=["district"])
    return dist, hood


def from_point(prop, lat, lng):
    """Learns from a file's point and fills what the user could not choose.
    Runs on the server from the coordinates, so the names cannot be made up
    in the browser. A failure at Neshan never stops the file from saving."""
    if not prop.city_id:
        return
    try:
        r = lookup(lat, lng)
    except neshan.NeshanError as e:
        log.warning("place lookup failed: %s", e)
        return
    _, city, outside = find_city(r)
    other = city if city and not outside and city.pk != prop.city_id else None
    if not other and (outside or not city):
        return
    try:
        from apps.crm.services.boundaries import note_point
        note_point(prop.city, lat, lng, r, other_city=other.name if other else "")
    except Exception:  # an outline is only for the map; the file saves regardless
        log.exception("boundary check failed")
    if other:
        return
    dist, hood = learn(city, r)
    # Neshan's name is the reference on both sides of the Vumelk connection,
    # so a point outranks what was chosen in the form.
    if hood:
        prop.neighborhood = hood
    if dist:
        prop.district = dist


def merge_hood(old, into):
    """Moves everything that points at a neighborhood to another row and
    keeps the old name, so it still finds the place. Used when Neshan knows
    a place by another name."""
    with transaction.atomic():
        for rel in Neighborhood._meta.related_objects:
            if rel.many_to_many:
                for owner in rel.related_model.objects.filter(**{rel.field.name: old}):
                    if owner != into:
                        getattr(owner, rel.field.name).add(into)
                    getattr(owner, rel.field.name).remove(old)
            else:
                rel.related_model.objects.filter(**{rel.field.name: old}).update(**{rel.field.name: into})
        into.known_as = "\n".join(dict.fromkeys(x for x in (*into.known_as.split("\n"), old.name, *old.known_as.split("\n")) if x))
        into.seen += old.seen
        vumelk_id = into.vumelk_id or old.vumelk_id
        old.delete()
        into.vumelk_id = vumelk_id
        into.save()
    return into


def move_hood(hood, to, dist):
    """Puts a neighborhood, its outlines and its files under another city.
    When that city already has the name, the two rows become one."""
    from apps.crm.models import Boundary, Property
    with transaction.atomic():
        same = _find_hood(to, hood.name)
        if same and same.pk != hood.pk:
            hood = merge_hood(hood, same)
        hood.city, hood.district = to, dist or hood.district
        hood.save(update_fields=["city", "district"])
        Property.objects.filter(neighborhood=hood).update(city=to, district=hood.district)
        Boundary.objects.filter(neighborhood=hood).update(city=to, district=hood.district)
    return hood


def move_district(dist, to):
    """Puts a district under another city with everything in it: neighborhoods,
    outlines, files, and requests that ask only for places in it. Returns the
    district in its new city and the requests left asking for both cities,
    which need a person to split them."""
    from apps.crm.models import Boundary, Demand, Property
    old = dist.city
    with transaction.atomic():
        target = _named(list(to.districts.all()), dist.name)
        if not target:
            dist.city = to
            dist.save(update_fields=["city"])
            target = dist
        for hood in list(dist.neighborhoods.all()):
            move_hood(hood, to, target)
        Boundary.objects.filter(district=dist).update(city=to, district=target)
        Property.objects.filter(district=dist).update(city=to, district=target)
        mixed = 0
        for d in Demand.objects.filter(Q(districts=dist) | Q(neighborhoods__district=target)).distinct():
            if target != dist:
                d.districts.remove(dist)
                d.districts.add(target)
            if d.city_id != old.pk:
                continue
            if d.districts.exclude(city=to).exists() or d.neighborhoods.exclude(city=to).exists():
                mixed += 1
            else:
                d.city = to
                d.save(update_fields=["city"])
        if target != dist:
            dist.delete()
        if not to.regions_open:  # one district is too few to open on its own
            City.objects.filter(pk=to.pk).update(regions_open=True)
    return target, mixed


def confirm(city, zone, name):
    """The rows for a district and neighborhood Neshan has confirmed, made if
    needed. Unlike learn() this counts nothing: it runs on imports, not files."""
    dist = _find_district(city, zone)
    if zone and not dist:
        dist = District.objects.create(city=city, name=zone_name(zone), verified=True)
    elif dist and not dist.verified:
        District.objects.filter(pk=dist.pk).update(verified=True)
    hood = _find_hood(city, name, dist) if name else None
    if name and not hood:
        hood = Neighborhood.objects.create(city=city, district=dist, name=name[:60], verified=True)
    elif hood:
        hood.verified = True
        if dist and hood.district_id != dist.pk:  # an older list may have it under another district
            hood.district = dist
            hood.properties.update(district=dist)
        hood.save(update_fields=["verified", "district"])
    return dist, hood


def _open(dists, hoods, forced):
    zones = len(dists) >= MIN_DISTRICTS or (forced and dists)
    return bool(zones), bool(len(hoods) >= MIN_HOODS or (forced and hoods))


def tree(only_with_regions=False):
    """Provinces → cities → the districts and neighborhoods open for choosing.

    A neighborhood sits under its district when districts are open in that
    city; the rest are in the city's own «hoods». Empty lists mean the city
    is still learned from the map.
    """
    forced = set(City.objects.filter(regions_open=True).values_list("id", flat=True))
    by_city_d, by_city_h = {}, {}
    for d in District.objects.filter(TRUSTED | Q(city_id__in=forced)).order_by("id"):
        by_city_d.setdefault(d.city_id, []).append(d)
    for h in Neighborhood.objects.filter(TRUSTED | Q(city_id__in=forced)).order_by("name"):
        by_city_h.setdefault(h.city_id, []).append(h)
    out = []
    for p in Province.objects.prefetch_related("cities").order_by("name"):
        cities = []
        for c in sorted(p.cities.all(), key=lambda x: x.name):
            dists, hoods = by_city_d.get(c.id, []), by_city_h.get(c.id, [])
            zones_on, hoods_on = _open(dists, hoods, c.id in forced)
            shown = {d.id for d in dists} if zones_on else set()
            row = {"id": c.id, "name": c.name, "hoods": [], "dists": [
                {"id": d.id, "name": d.name, "hoods": []} for d in dists] if zones_on else []}
            if hoods_on:
                slots = {d["id"]: d["hoods"] for d in row["dists"]}
                for h in hoods:
                    slots.get(h.district_id, row["hoods"]).append({"id": h.id, "name": h.name})
            if shown or row["hoods"] or not only_with_regions:
                cities.append(row)
        if cities or not only_with_regions:
            out.append({"id": p.id, "name": p.name, "cities": cities})
    return out


def groups(only_with_regions=True):
    """The same tree for server-rendered pickers: loose neighborhoods become one more group."""
    t = tree(only_with_regions)
    for p in t:
        for c in p["cities"]:
            if c["hoods"]:
                c["dists"] = c["dists"] + [{"id": None, "name": "سایر محله‌ها", "hoods": c["hoods"]}]
    return t


def open_regions(city):
    """(districts, loose neighborhoods) of one city, as objects, for filters.
    Each district carries its neighborhoods in .hoods."""
    row = next((c for p in tree() if p["id"] == city.province_id for c in p["cities"] if c["id"] == city.pk), None)
    if not row:
        return [], []
    hoods = {h.id: h for h in city.neighborhoods.all()}
    dists = {d.id: d for d in city.districts.all()}
    out = []
    for r in row["dists"]:
        d = dists[r["id"]]
        d.hoods = [hoods[h["id"]] for h in r["hoods"]]
        out.append(d)
    return out, [hoods[h["id"]] for h in row["hoods"]]


def center(prop, budget):
    """The centre of a file's neighborhood or city, for a file with no point
    of its own. Looked up at most once and stored; budget is a one-item list
    capping the lookups a single page may make, and a Neshan failure uses it up."""
    place = prop.neighborhood if prop.neighborhood_id else prop.city
    while place is not None:
        if place.lat is not None:
            return place.lat, place.lng
        if budget[0] > 0:
            budget[0] -= 1
            city = prop.city
            try:
                point = neshan.geocode(f"{city.province.name} {city.name} {place.name}".strip(), city.province.name, city.name)
            except neshan.NeshanError as e:
                log.warning("place centre failed: %s", e)
                budget[0] = 0
                point = None
            if point:
                place.lat, place.lng = point
                place.save(update_fields=["lat", "lng"])
                return point
        place = prop.city if place is prop.neighborhood else None
    return None


def trusted_hoods():
    return Neighborhood.objects.filter(TRUSTED).select_related("district", "city").order_by("city_id", "district_id", "name")


def check(city, district, hood):
    """An error message if the chosen city, district and neighborhood do not fit together."""
    if district and district.city_id != city.pk:
        return "منطقه به این شهر تعلق ندارد"
    if hood and hood.city_id != city.pk:
        return "محله به این شهر تعلق ندارد"
    if hood and district and hood.district_id and hood.district_id != district.pk:
        return "محله به منطقه انتخاب‌شده تعلق ندارد"
    return ""
