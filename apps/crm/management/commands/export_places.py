"""Writes the CRM's places for Vumelk to import.

    python manage.py export_places                 # var/export/vumelk-places.xlsx and .sql

The workbook has one sheet per table (province, county, city, city_alias,
area, zone, village) with the CRM's ids, for review or a fresh import.

The .sql file is for psql against Vumelk's PostgreSQL database. It matches
by name under the same parent, never by id, so rows Vumelk already has are
kept with their ids and only what is missing is added:

    psql "$VUMELK_DB" -v ON_ERROR_STOP=1 -f vumelk-places.sql

Vumelk has no county table and no place for Neshan's other names of a city:
the script makes the county and city_alias tables and a county_id column on
city and village, each only if it is not there yet. Table and column names are
psql variables at the top of the file, for a schema that names them otherwise.
Names are compared after the usual Persian clean-up: Arabic «ي ك» as Persian,
«آ ئ» as «ا ی», digits as Latin, spaces and half-spaces removed.
"""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from apps.crm.models import City, County, District, Neighborhood, Province, Village
from apps.crm.services.places import TRUSTED

OUT = Path(settings.BASE_DIR) / "var" / "export"
BATCH = 500


def rows():
    """Every table as a list of dicts, ids as the CRM has them."""
    provs = list(Province.objects.order_by("name"))
    counties = list(County.objects.select_related("province", "seat").order_by("province__name", "name"))
    cities = list(City.objects.select_related("province", "county").order_by("province__name", "name"))
    dists = list(District.objects.filter(TRUSTED).select_related("city__province").order_by("city__province__name", "city__name", "id"))
    hoods = list(Neighborhood.objects.filter(TRUSTED).select_related("city__province", "district")
                 .order_by("city__province__name", "city__name", "name"))
    villages = list(Village.objects.select_related("city__province", "county").order_by("city__province__name", "city__name", "name"))
    known = [(c, n) for c in cities for n in c.known_as.splitlines() if n]
    return {
        "province": [{"id": p.pk, "name": p.name, "lat": p.lat, "lng": p.lng} for p in provs],
        "county": [{"id": c.pk, "name": c.name, "province_id": c.province_id, "province": c.province.name,
                    "seat_city_id": c.seat_id, "seat_city": c.seat.name if c.seat_id else ""} for c in counties],
        "city": [{"id": c.pk, "name": c.name, "province_id": c.province_id, "county_id": c.county_id,
                  "province": c.province.name, "county": c.county.name if c.county_id else "",
                  "neshan_names": "، ".join(x for x in c.known_as.splitlines() if x),
                  "lat": c.lat, "lng": c.lng} for c in cities],
        "city_alias": [{"city_id": c.pk, "name": n, "city": c.name, "province": c.province.name} for c, n in known],
        "area": [{"id": d.pk, "name": d.name, "city_id": d.city_id, "city": d.city.name, "province": d.city.province.name}
                 for d in dists],
        "zone": [{"id": h.pk, "name": h.name, "city_id": h.city_id, "area_id": h.district_id, "city": h.city.name,
                  "area": h.district.name if h.district_id else "", "province": h.city.province.name, "lat": h.lat, "lng": h.lng}
                 for h in hoods],
        "village": [{"id": v.pk, "name": v.name, "city_id": v.city_id, "county_id": v.county_id, "city": v.city.name,
                     "county": v.county.name if v.county_id else "", "province": v.city.province.name, "lat": v.lat, "lng": v.lng,
                     "source": "نشان" if v.verified else "OpenStreetMap"} for v in villages],
    }


ABOUT = [
    ("جدول", "ستون‌ها", "توضیح"),
    ("province", "id, name", "استان‌ها؛ lat/lng مرکز استان"),
    ("county", "id, name, province_id", "شهرستان‌ها؛ seat_city_id مرکز شهرستان است و روستاهای شهرستان زیر همان شهر ثبت می‌شوند"),
    ("city", "id, name, province_id, county_id", "شهرها؛ neshan_names نام‌هایی که نشان برای این شهر به کار می‌برد؛ lat/lng مرکز شهر"),
    ("city_alias", "city_id, name", "همان نام‌های دیگر شهر، یک ردیف برای هر نام: اگر نام شهرِ جواب نشان در city پیدا نشد اینجا جستجو شود"),
    ("area", "id, name, city_id", "منطقه‌های شهرداری، به نام «منطقه ۲»؛ فقط شهرهایی که نشان منطقه برایشان می‌دهد"),
    ("zone", "id, name, city_id, area_id", "محله‌ها، با همان نامی که نشان برمی‌گرداند؛ area_id برای شهرهای بدون منطقه خالی است"),
    ("village", "id, name, city_id, county_id", "روستاها، زیر مرکز شهرستانشان؛ source نشان یعنی نام را نشان تأیید کرده"),
    ("", "", "شناسه‌ها شناسه‌های CRM هستند. برای ورود به دیتابیسی که از قبل داده دارد، فایل .sql را به کار ببرید که با نام تطبیق می‌دهد."),
]


def write_xlsx(data, path):
    from openpyxl import Workbook
    wb = Workbook(write_only=True)
    about = wb.create_sheet("راهنما")
    about.sheet_view.rightToLeft = True
    for r in ABOUT:
        about.append(list(r))
    for table, items in data.items():
        ws = wb.create_sheet(table)
        ws.sheet_view.rightToLeft = True
        cols = list(items[0]) if items else ["id", "name"]
        ws.append(cols)
        for it in items:
            ws.append([it[c] for c in cols])
    wb.save(path)


def q(v):
    return "NULL" if v is None or v == "" else "'" + str(v).replace("'", "''") + "'"


SQL_HEAD = r"""-- Places for Vumelk, from the CRM. Run with psql:
--   psql "$VUMELK_DB" -v ON_ERROR_STOP=1 -f vumelk-places.sql
-- Matches by name under the same parent; adds only what is missing.
-- Makes the county and city_alias tables and county_id columns if they are not there.

\set t_province proviance
\set t_county county
\set t_city city
\set t_city_alias city_alias
\set t_area area
\set t_zone zone
\set t_village village
\set c_province proviance_id

BEGIN;

CREATE FUNCTION pg_temp.nm(t text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT regexp_replace(translate(coalesce(t, ''), 'يكىآأإئؤ۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', 'یکیااایو01234567890123456789'),
                        '[[:space:]' || chr(8204) || 'ء_-]+', '', 'g')
$$;

CREATE TABLE IF NOT EXISTS :"t_county" (
  id bigserial PRIMARY KEY, name varchar(255) NOT NULL, :"c_province" bigint NOT NULL REFERENCES :"t_province"(id),
  created_at timestamp NULL, updated_at timestamp NULL);
ALTER TABLE :"t_city" ADD COLUMN IF NOT EXISTS county_id bigint NULL REFERENCES :"t_county"(id);
ALTER TABLE :"t_village" ADD COLUMN IF NOT EXISTS county_id bigint NULL REFERENCES :"t_county"(id);
CREATE TABLE IF NOT EXISTS :"t_city_alias" (
  id bigserial PRIMARY KEY, city_id bigint NOT NULL REFERENCES :"t_city"(id), name varchar(255) NOT NULL,
  created_at timestamp NULL, updated_at timestamp NULL);

CREATE TEMP TABLE s_province (name text) ON COMMIT DROP;
CREATE TEMP TABLE s_county (name text, province text) ON COMMIT DROP;
CREATE TEMP TABLE s_city (name text, province text, county text) ON COMMIT DROP;
CREATE TEMP TABLE s_city_alias (name text, city text, province text) ON COMMIT DROP;
CREATE TEMP TABLE s_area (name text, city text, province text) ON COMMIT DROP;
CREATE TEMP TABLE s_zone (name text, area text, city text, province text) ON COMMIT DROP;
CREATE TEMP TABLE s_village (name text, city text, province text, county text) ON COMMIT DROP;
"""

SQL_TAIL = r"""
-- provinces
INSERT INTO :"t_province" (name)
SELECT DISTINCT ON (pg_temp.nm(s.name)) s.name FROM s_province s
WHERE NOT EXISTS (SELECT 1 FROM :"t_province" p WHERE pg_temp.nm(p.name) = pg_temp.nm(s.name));

-- counties, under their province
INSERT INTO :"t_county" (name, :"c_province")
SELECT DISTINCT ON (p.id, pg_temp.nm(s.name)) s.name, p.id FROM s_county s
JOIN :"t_province" p ON pg_temp.nm(p.name) = pg_temp.nm(s.province)
WHERE NOT EXISTS (SELECT 1 FROM :"t_county" c WHERE c.:"c_province" = p.id AND pg_temp.nm(c.name) = pg_temp.nm(s.name));
CREATE TEMP TABLE k_county ON COMMIT DROP AS
SELECT DISTINCT ON (pg_temp.nm(p.name), pg_temp.nm(c.name)) c.id, pg_temp.nm(c.name) AS county, pg_temp.nm(p.name) AS province
FROM :"t_county" c JOIN :"t_province" p ON p.id = c.:"c_province" ORDER BY pg_temp.nm(p.name), pg_temp.nm(c.name), c.id;

-- cities, under their province, with their county
INSERT INTO :"t_city" (name, :"c_province", county_id)
SELECT DISTINCT ON (p.id, pg_temp.nm(s.name)) s.name, p.id,
       (SELECT k.id FROM k_county k WHERE k.province = pg_temp.nm(s.province) AND k.county = pg_temp.nm(s.county))
FROM s_city s JOIN :"t_province" p ON pg_temp.nm(p.name) = pg_temp.nm(s.province)
WHERE NOT EXISTS (SELECT 1 FROM :"t_city" c WHERE c.:"c_province" = p.id AND pg_temp.nm(c.name) = pg_temp.nm(s.name));

-- the city of each row below, found through its province
CREATE TEMP TABLE k_city ON COMMIT DROP AS
SELECT DISTINCT ON (pg_temp.nm(p.name), pg_temp.nm(c.name)) c.id, pg_temp.nm(c.name) AS city, pg_temp.nm(p.name) AS province
FROM :"t_city" c JOIN :"t_province" p ON p.id = c.:"c_province" ORDER BY pg_temp.nm(p.name), pg_temp.nm(c.name), c.id;

-- the county of a city Vumelk already had
UPDATE :"t_city" c SET county_id = k.id
FROM s_city s, k_city kc, k_county k
WHERE kc.id = c.id AND kc.city = pg_temp.nm(s.name) AND kc.province = pg_temp.nm(s.province)
  AND k.province = pg_temp.nm(s.province) AND k.county = pg_temp.nm(s.county) AND c.county_id IS NULL;

-- what Neshan calls a city where the name differs
INSERT INTO :"t_city_alias" (city_id, name)
SELECT DISTINCT ON (k.id, pg_temp.nm(s.name)) k.id, s.name FROM s_city_alias s
JOIN k_city k ON k.city = pg_temp.nm(s.city) AND k.province = pg_temp.nm(s.province)
WHERE NOT EXISTS (SELECT 1 FROM :"t_city_alias" a WHERE a.city_id = k.id AND pg_temp.nm(a.name) = pg_temp.nm(s.name));

-- districts
INSERT INTO :"t_area" (name, city_id)
SELECT DISTINCT ON (k.id, pg_temp.nm(s.name)) s.name, k.id FROM s_area s
JOIN k_city k ON k.city = pg_temp.nm(s.city) AND k.province = pg_temp.nm(s.province)
WHERE NOT EXISTS (SELECT 1 FROM :"t_area" a WHERE a.city_id = k.id AND pg_temp.nm(a.name) = pg_temp.nm(s.name));

-- neighborhoods; a neighborhood with no district keeps area_id empty
INSERT INTO :"t_zone" (name, city_id, area_id)
SELECT DISTINCT ON (k.id, pg_temp.nm(s.name)) s.name, k.id,
       (SELECT min(a.id) FROM :"t_area" a WHERE a.city_id = k.id AND pg_temp.nm(a.name) = pg_temp.nm(s.area))
FROM s_zone s
JOIN k_city k ON k.city = pg_temp.nm(s.city) AND k.province = pg_temp.nm(s.province)
WHERE NOT EXISTS (SELECT 1 FROM :"t_zone" z WHERE z.city_id = k.id AND pg_temp.nm(z.name) = pg_temp.nm(s.name));

-- villages, under their county's town
INSERT INTO :"t_village" (name, city_id, county_id)
SELECT DISTINCT ON (k.id, pg_temp.nm(s.name)) s.name, k.id,
       (SELECT kc.id FROM k_county kc WHERE kc.province = pg_temp.nm(s.province) AND kc.county = pg_temp.nm(s.county))
FROM s_village s
JOIN k_city k ON k.city = pg_temp.nm(s.city) AND k.province = pg_temp.nm(s.province)
WHERE NOT EXISTS (SELECT 1 FROM :"t_village" v WHERE v.city_id = k.id AND pg_temp.nm(v.name) = pg_temp.nm(s.name));
UPDATE :"t_village" v SET county_id = kc.id
FROM s_village s, k_city k, k_county kc
WHERE v.city_id = k.id AND pg_temp.nm(v.name) = pg_temp.nm(s.name) AND k.city = pg_temp.nm(s.city) AND k.province = pg_temp.nm(s.province)
  AND kc.province = pg_temp.nm(s.province) AND kc.county = pg_temp.nm(s.county) AND v.county_id IS NULL;

-- rows that found no parent: zero everywhere means everything is in
SELECT 'county' AS rows_without_parent, count(*) FROM s_county s
  WHERE NOT EXISTS (SELECT 1 FROM k_county k WHERE k.county = pg_temp.nm(s.name) AND k.province = pg_temp.nm(s.province))
UNION ALL SELECT 'city', count(*) FROM s_city s
  WHERE NOT EXISTS (SELECT 1 FROM k_city k WHERE k.city = pg_temp.nm(s.name) AND k.province = pg_temp.nm(s.province))
UNION ALL SELECT 'city_alias', count(*) FROM s_city_alias s
  WHERE NOT EXISTS (SELECT 1 FROM k_city k WHERE k.city = pg_temp.nm(s.city) AND k.province = pg_temp.nm(s.province))
UNION ALL SELECT 'area', count(*) FROM s_area s
  WHERE NOT EXISTS (SELECT 1 FROM k_city k WHERE k.city = pg_temp.nm(s.city) AND k.province = pg_temp.nm(s.province))
UNION ALL SELECT 'zone', count(*) FROM s_zone s
  WHERE NOT EXISTS (SELECT 1 FROM k_city k WHERE k.city = pg_temp.nm(s.city) AND k.province = pg_temp.nm(s.province))
UNION ALL SELECT 'village', count(*) FROM s_village s
  WHERE NOT EXISTS (SELECT 1 FROM k_city k WHERE k.city = pg_temp.nm(s.city) AND k.province = pg_temp.nm(s.province));

COMMIT;
"""


def write_sql(data, path):
    staged = {
        "s_province": [(r["name"],) for r in data["province"]],
        "s_county": [(r["name"], r["province"]) for r in data["county"]],
        "s_city": [(r["name"], r["province"], r["county"]) for r in data["city"]],
        "s_city_alias": [(r["name"], r["city"], r["province"]) for r in data["city_alias"]],
        "s_area": [(r["name"], r["city"], r["province"]) for r in data["area"]],
        "s_zone": [(r["name"], r["area"], r["city"], r["province"]) for r in data["zone"]],
        "s_village": [(r["name"], r["city"], r["province"], r["county"]) for r in data["village"]],
    }
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(SQL_HEAD)
        for table, items in staged.items():
            for i in range(0, len(items), BATCH):
                values = ",\n".join("(" + ", ".join(q(v) for v in r) + ")" for r in items[i:i + BATCH])
                f.write(f"\nINSERT INTO {table} VALUES\n{values};\n")
        f.write(SQL_TAIL)


class Command(BaseCommand):
    help = "Writes provinces, counties, cities, districts, neighborhoods and villages for Vumelk (Excel and PostgreSQL)"

    def add_arguments(self, parser):
        parser.add_argument("--out", default=str(OUT))

    def handle(self, *args, out="", **kw):
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        data = rows()
        write_xlsx(data, out / "vumelk-places.xlsx")
        write_sql(data, out / "vumelk-places.sql")
        self.stdout.write(" · ".join(f"{k}: {len(v)}" for k, v in data.items()))
        self.stdout.write(f"{out / 'vumelk-places.xlsx'}\n{out / 'vumelk-places.sql'}")
