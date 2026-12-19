"""Writes the CRM's place outlines for Vumelk.

    python manage.py export_boundaries                  # var/export/vumelk-boundaries/ and a .zip of it
    python manage.py export_boundaries --with-neshan    # also the province and city outlines taken from Neshan

The folder holds:
    vumelk-boundaries.geojson   every outline, one feature each (RFC 7946, WGS84)
    by-level/*.geojson          the same, one file per level, for opening in a map tool
    vumelk-boundaries.sql       for psql against Vumelk's PostgreSQL
    README.md                   the guide for Vumelk's team

Outlines whose shape came from Neshan (provinces and most cities) are left out
unless --with-neshan is given: Neshan's terms have to allow handing them on.
The rest are OpenStreetMap shapes under Neshan's names (ODbL, credit needed).
Shapes still marked for review are never exported.

Each shape is checked and repaired (shapely make_valid), written as a
MultiPolygon with the outer ring counter-clockwise, and rounded to 6 decimals
(about 10 cm). A feature's key ("zone:812") stays the same between exports, so a
second import updates rows instead of adding them.
"""
import json
import math
import zipfile
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.crm.models import Boundary

OUT = Path(settings.BASE_DIR) / "var" / "export" / "vumelk-boundaries"
BATCH = 200

# CRM level -> the level name in the export (Vumelk's words) and in Persian
LEVELS = {
    "province": ("province", "استان"),
    "city": ("city", "شهر"),
    "district": ("area", "منطقه"),
    "area": ("subarea", "ناحیه"),
    "hood": ("zone", "محله"),
}
ORDER = ["province", "city", "area", "subarea", "zone"]


def clean(geometry, precision):
    """A valid MultiPolygon as GeoJSON coordinates, or None when nothing polygonal is left."""
    from shapely import make_valid, set_precision
    from shapely.geometry import MultiPolygon, Polygon, mapping, shape
    from shapely.geometry.polygon import orient

    g = shape(json.loads(geometry))
    if not g.is_valid:
        g = make_valid(g)
    parts = []
    stack = [g]
    while stack:
        x = stack.pop()
        if isinstance(x, Polygon):
            if not x.is_empty and x.area > 0:
                parts.append(x)
        elif hasattr(x, "geoms"):
            stack.extend(x.geoms)
    if not parts:
        return None, None
    g = MultiPolygon([orient(p, 1.0) for p in parts])
    g = set_precision(g, 10 ** -precision)
    if g.is_empty:
        return None, None
    if not g.is_valid:
        g = make_valid(g)
    if g.geom_type == "Polygon":
        g = MultiPolygon([g])
    elif g.geom_type != "MultiPolygon":
        polys = [p for p in getattr(g, "geoms", []) if p.geom_type == "Polygon"]
        if not polys:
            return None, None
        g = MultiPolygon(polys)
    g = MultiPolygon([orient(p, 1.0) for p in g.geoms])
    return g, mapping(g)


def km2(g):
    """Area in km², close enough for a sanity check (equirectangular at the shape's latitude)."""
    lat = (g.bounds[1] + g.bounds[3]) / 2
    return round(g.area * 111.32 ** 2 * math.cos(math.radians(lat)), 3)


def features(with_neshan, precision):
    qs = (Boundary.objects.filter(review=False, level__in=LEVELS)
          .select_related("province", "city__province", "district", "neighborhood__district"))
    if not with_neshan:
        qs = qs.exclude(source="neshan")
    out, dropped = [], []
    for b in qs.order_by("level", "city__name", "name", "id"):
        level, level_fa = LEVELS[b.level]
        prov = b.province or (b.city.province if b.city_id else None)
        city = b.city
        dist = b.district or (b.neighborhood.district if b.neighborhood_id and b.neighborhood.district_id else None)
        hood = b.neighborhood
        # the place a row stands for: its own record where there is one, the shape for a ناحیه
        place_id = {"province": prov and prov.pk, "city": city and city.pk, "area": dist and dist.pk,
                    "zone": hood and hood.pk, "subarea": b.pk}[level]
        if level in ("province", "city", "area", "zone") and not place_id:
            dropped.append(f"{level_fa} {b.name}: not tied to a place")
            continue
        g, geo = clean(b.geometry, precision)
        if g is None:
            dropped.append(f"{level_fa} {b.name}: no area left after repair")
            continue
        w, s, e, n = g.bounds
        out.append({
            "type": "Feature",
            "id": f"{level}:{place_id}",
            "bbox": [round(w, precision), round(s, precision), round(e, precision), round(n, precision)],
            "properties": {
                "key": f"{level}:{place_id}",
                "level": level,
                "level_fa": level_fa,
                "name": hood.name if hood else (dist.name if level == "area" and dist else
                                               (city.name if level == "city" and city else
                                                (prov.name if level == "province" and prov else b.name))),
                "province": prov.name if prov else None,
                "city": city.name if city else None,
                "area": dist.name if dist and level in ("subarea", "zone") else None,
                "crm_province_id": prov.pk if prov else None,
                "crm_city_id": city.pk if city else None,
                "crm_area_id": dist.pk if dist else None,
                "crm_zone_id": hood.pk if hood else None,
                "vumelk_province_id": prov.vumelk_id if prov else None,
                "vumelk_city_id": city.vumelk_id if city else None,
                "vumelk_area_id": dist.vumelk_id if dist else None,
                "vumelk_zone_id": hood.vumelk_id if hood else None,
                "area_km2": km2(g),
                "source": "OpenStreetMap" if b.source == "osm" else "Neshan",
            },
            "geometry": geo,
        })
    return out, dropped


def collection(items, name):
    return {
        "type": "FeatureCollection",
        "name": name,
        "crs_note": "RFC 7946: WGS84 longitude, latitude",
        "attribution": "Outlines © OpenStreetMap contributors (ODbL); names as used by Neshan",
        "generated": date.today().isoformat(),
        "features": items,
    }


def dump(obj, path):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def q(v):
    if v is None or v == "":
        return "NULL"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


SQL_HEAD = r"""-- Place outlines for Vumelk, from the CRM. Run with psql after vumelk-places.sql:
--   psql "$VUMELK_DB" -v ON_ERROR_STOP=1 -f vumelk-boundaries.sql
-- Makes the place_boundary table if it is not there and fills it. Running it again
-- updates the same rows (key = level:CRM id). Parents are found by name under the
-- same parent, the way vumelk-places.sql adds them. With PostGIS installed, a geom
-- column and a GiST index are added too.

\set t_province proviance
\set t_city city
\set t_area area
\set t_zone zone
\set t_boundary place_boundary
\set c_province proviance_id

BEGIN;

CREATE FUNCTION pg_temp.nm(t text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT regexp_replace(translate(coalesce(t, ''), 'يكىآأإئؤ۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', 'یکیااایو01234567890123456789'),
                        '[[:space:]' || chr(8204) || 'ء_-]+', '', 'g')
$$;

CREATE TABLE IF NOT EXISTS :"t_boundary" (
  id bigserial PRIMARY KEY,
  crm_key varchar(40) NOT NULL UNIQUE,
  level varchar(10) NOT NULL CHECK (level IN ('province', 'city', 'area', 'subarea', 'zone')),
  name varchar(255) NOT NULL,
  :"c_province" bigint NULL REFERENCES :"t_province"(id) ON DELETE CASCADE,
  city_id bigint NULL REFERENCES :"t_city"(id) ON DELETE CASCADE,
  area_id bigint NULL REFERENCES :"t_area"(id) ON DELETE SET NULL,
  zone_id bigint NULL REFERENCES :"t_zone"(id) ON DELETE SET NULL,
  geojson jsonb NOT NULL,
  min_lng double precision NOT NULL,
  min_lat double precision NOT NULL,
  max_lng double precision NOT NULL,
  max_lat double precision NOT NULL,
  area_km2 double precision NULL,
  source varchar(20) NOT NULL,
  created_at timestamp NULL,
  updated_at timestamp NULL);
CREATE INDEX IF NOT EXISTS place_boundary_city_level ON :"t_boundary" (city_id, level);
CREATE INDEX IF NOT EXISTS place_boundary_zone ON :"t_boundary" (zone_id);
CREATE INDEX IF NOT EXISTS place_boundary_bbox ON :"t_boundary" (min_lat, max_lat, min_lng, max_lng);

CREATE TEMP TABLE s_boundary (
  crm_key text, level text, name text, province text, city text, area text, zone text,
  geojson text, min_lng float8, min_lat float8, max_lng float8, max_lat float8, area_km2 float8, source text
) ON COMMIT DROP;
"""

SQL_TAIL = r"""
-- the city of each row, found through its province
CREATE TEMP TABLE k_city ON COMMIT DROP AS
SELECT DISTINCT ON (pg_temp.nm(p.name), pg_temp.nm(c.name)) c.id, c.:"c_province" AS province_id,
       pg_temp.nm(c.name) AS city, pg_temp.nm(p.name) AS province
FROM :"t_city" c JOIN :"t_province" p ON p.id = c.:"c_province" ORDER BY pg_temp.nm(p.name), pg_temp.nm(c.name), c.id;

INSERT INTO :"t_boundary" (crm_key, level, name, :"c_province", city_id, area_id, zone_id, geojson,
                           min_lng, min_lat, max_lng, max_lat, area_km2, source, created_at, updated_at)
SELECT s.crm_key, s.level, s.name,
       coalesce(k.province_id, (SELECT min(p.id) FROM :"t_province" p WHERE pg_temp.nm(p.name) = pg_temp.nm(s.province))),
       k.id,
       (SELECT min(a.id) FROM :"t_area" a WHERE a.city_id = k.id AND pg_temp.nm(a.name) = pg_temp.nm(s.area)),
       (SELECT min(z.id) FROM :"t_zone" z WHERE z.city_id = k.id AND pg_temp.nm(z.name) = pg_temp.nm(s.zone)),
       s.geojson::jsonb, s.min_lng, s.min_lat, s.max_lng, s.max_lat, s.area_km2, s.source, now(), now()
FROM s_boundary s
LEFT JOIN k_city k ON k.city = pg_temp.nm(s.city) AND k.province = pg_temp.nm(s.province)
ON CONFLICT (crm_key) DO UPDATE SET
  name = EXCLUDED.name, :"c_province" = EXCLUDED.:"c_province", city_id = EXCLUDED.city_id,
  area_id = EXCLUDED.area_id, zone_id = EXCLUDED.zone_id, geojson = EXCLUDED.geojson,
  min_lng = EXCLUDED.min_lng, min_lat = EXCLUDED.min_lat, max_lng = EXCLUDED.max_lng, max_lat = EXCLUDED.max_lat,
  area_km2 = EXCLUDED.area_km2, source = EXCLUDED.source, updated_at = now();

-- PostGIS, when the database has it
SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'postgis') AS has_postgis \gset
\if :has_postgis
ALTER TABLE :"t_boundary" ADD COLUMN IF NOT EXISTS geom geometry(MultiPolygon, 4326);
UPDATE :"t_boundary" b SET geom = ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(b.geojson::text), 4326))
WHERE b.crm_key IN (SELECT crm_key FROM s_boundary);
CREATE INDEX IF NOT EXISTS place_boundary_geom ON :"t_boundary" USING gist (geom);
\endif

-- rows whose place was not found: each should be 0 once vumelk-places.sql has run
SELECT b.level AS level_without_place, count(*) FROM :"t_boundary" b
WHERE b.crm_key IN (SELECT crm_key FROM s_boundary)
  AND ((b.level = 'province' AND b.:"c_province" IS NULL)
    OR (b.level = 'city' AND b.city_id IS NULL)
    OR (b.level = 'area' AND b.area_id IS NULL)
    OR (b.level = 'zone' AND b.zone_id IS NULL)
    OR (b.level = 'subarea' AND b.city_id IS NULL))
GROUP BY b.level;

COMMIT;
"""


def write_sql(items, path):
    rows = []
    for f in items:
        p, (w, s, e, n) = f["properties"], f["bbox"]
        name_for_match = {"area": p["name"], "zone": p["name"]}
        rows.append((p["key"], p["level"], p["name"], p["province"], p["city"],
                     p["area"] if p["level"] in ("subarea", "zone") else name_for_match.get(p["level"]),
                     p["name"] if p["level"] == "zone" else None,
                     json.dumps(f["geometry"], ensure_ascii=False, separators=(",", ":")),
                     w, s, e, n, p["area_km2"], p["source"]))
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(SQL_HEAD)
        for i in range(0, len(rows), BATCH):
            values = ",\n".join("(" + ", ".join(q(v) for v in r) + ")" for r in rows[i:i + BATCH])
            fh.write(f"\nINSERT INTO s_boundary VALUES\n{values};\n")
        fh.write(SQL_TAIL)


class Command(BaseCommand):
    help = "Writes district, neighborhood and other outlines for Vumelk (GeoJSON, PostgreSQL and a guide)"

    def add_arguments(self, parser):
        parser.add_argument("--out", default=str(OUT))
        parser.add_argument("--with-neshan", action="store_true",
                            help="also the province and city outlines taken from Neshan")
        parser.add_argument("--precision", type=int, default=6, help="decimals kept in coordinates")

    def handle(self, *args, out="", with_neshan=False, precision=6, **kw):
        try:
            import shapely  # noqa: F401
        except ImportError as e:
            raise CommandError("shapely is needed: pip install shapely") from e
        out = Path(out)
        (out / "by-level").mkdir(parents=True, exist_ok=True)
        items, dropped = features(with_neshan, precision)
        if not items:
            raise CommandError("No outlines to export")

        dump(collection(items, "vumelk-boundaries"), out / "vumelk-boundaries.geojson")
        counts = {}
        for level in ORDER:
            part = [f for f in items if f["properties"]["level"] == level]
            counts[level] = len(part)
            target = out / "by-level" / f"{level}.geojson"
            if part:
                dump(collection(part, level), target)
            elif target.exists():
                target.unlink()
        write_sql(items, out / "vumelk-boundaries.sql")

        from apps.crm.services.boundary_guide import guide
        cities = sorted({(f["properties"]["province"], f["properties"]["city"]) for f in items
                         if f["properties"]["level"] in ("area", "subarea", "zone") and f["properties"]["city"]})
        (out / "README.md").write_text(guide(counts, cities, with_neshan, precision, date.today()), encoding="utf-8")

        zpath = out.with_suffix(".zip")
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(out.rglob("*")):
                if p.is_file():
                    z.write(p, Path(out.name) / p.relative_to(out))

        self.stdout.write(" · ".join(f"{k}: {v}" for k, v in counts.items() if v))
        for d in dropped:
            self.stdout.write(f"left out: {d}")
        self.stdout.write(f"{out}\n{zpath}")
