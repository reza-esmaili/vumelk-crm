"""Builds apps/crm/data/boundaries.json.gz from an OpenStreetMap extract of Iran.

    pip install -r requirements-gis.txt
    python manage.py build_boundaries iran-latest.osm.pbf

The extract comes from https://download.geofabrik.de/asia/iran.html. Levels in
Iran: 4 province, 7 city (next to the rural دهستان), 9 منطقه, 10 ناحیه, 11 محله.
Some cities map their neighborhoods at 10, or only as place=neighbourhood.

Names here are OpenStreetMap's. load_boundaries replaces them with Neshan's.
The data is under the ODbL, so the map has to credit OpenStreetMap.
"""
import gzip
import json
import tempfile
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

OUT = Path(settings.BASE_DIR) / "apps/crm/data/boundaries.json.gz"
TOLERANCE = {"city": 0.0003, "district": 0.0001, "area": 0.00005, "hood": 0.00005}


def classify(tags):
    name, place = tags.get("name", ""), tags.get("place", "")
    if tags.get("boundary") == "administrative":
        level = tags.get("admin_level", "")
        if level == "4":
            return "province"
        if level == "7" and not name.startswith("دهستان") and (name.startswith("شهر ") or place in ("city", "town", "municipality")):
            return "city"
        if level == "9":
            return "district"
        if level == "10":
            return "area" if name.startswith("ناحیه") else "hood"
        if level == "11":
            return "hood"
    return "place" if place in ("neighbourhood", "quarter") else None


def coords(geom):
    """GeoJSON geometry with coordinates cut to about a metre."""
    from shapely import set_precision
    from shapely.geometry import mapping
    return mapping(set_precision(geom, 0.00001))


class Command(BaseCommand):
    help = "Extracts city, district and neighborhood shapes from an OpenStreetMap file"

    def add_arguments(self, parser):
        parser.add_argument("pbf")

    def handle(self, pbf, **kw):
        try:
            import osmium
            from shapely.geometry import shape
            from shapely.strtree import STRtree
        except ImportError as e:
            raise CommandError("pip install -r requirements-gis.txt") from e
        factory = osmium.geom.GeoJSONFactory()
        shapes = []
        with tempfile.TemporaryDirectory(dir=Path(pbf).resolve().parent, ignore_cleanup_errors=True) as tmp:
            stream = (osmium.FileProcessor(pbf)
                      .with_locations(f"sparse_file_array,{Path(tmp, 'nodes.idx').as_posix()}")
                      .with_areas(osmium.filter.KeyFilter("boundary", "place"))
                      .with_filter(osmium.filter.EntityFilter(osmium.osm.AREA)))
            for a in stream:
                tags = {t.k: t.v for t in a.tags}
                kind = classify(tags)
                if not kind:
                    continue
                try:
                    geom = shape(json.loads(factory.create_multipolygon(a)))
                except (RuntimeError, ValueError):
                    continue  # a ring left open in the data
                ref = f"{'w' if a.from_way() else 'r'}{a.orig_id()}"
                shapes.append({"ref": ref, "kind": kind, "name": tags.get("name", ""), "geom": geom, "at": geom.representative_point()})
            del stream  # Windows keeps the index file locked until then

        def holder(kind, pick=min):
            rows = [s for s in shapes if s["kind"] == kind]
            tree = STRtree([s["geom"] for s in rows])

            def find(point):
                hits = [rows[i] for i in tree.query(point, predicate="intersects")]
                return pick(hits, key=lambda s: s["geom"].area, default=None)
            return find

        # Rey is mapped as a town inside Tehran; its districts are Tehran's.
        province, city, district = holder("province"), holder("city", max), holder("district")
        hood_at = holder("hood")
        rows = []
        for s in shapes:
            if s["kind"] == "province":
                continue
            if s["kind"] == "place" and hood_at(s["at"]):
                continue  # a housing estate inside a mapped neighborhood
            kind = "hood" if s["kind"] == "place" else s["kind"]
            prov = province(s["at"])
            home = s if kind == "city" else city(s["at"])
            if not prov or not home:
                continue
            zone = district(s["at"]) if kind in ("area", "hood") else None
            rows.append({
                "ref": s["ref"], "kind": kind, "name": s["name"].removeprefix("شهر ").strip() if kind == "city" else s["name"],
                "province": prov["name"].removeprefix("استان").strip(), "city": home["name"].removeprefix("شهر ").strip(),
                "city_ref": home["ref"], "district_ref": zone["ref"] if zone else "",
                "geometry": coords(s["geom"].simplify(TOLERANCE[kind], preserve_topology=True)),
            })
        with gzip.open(OUT, "wt", encoding="utf-8", compresslevel=9) as f:
            json.dump(rows, f, ensure_ascii=False, separators=(",", ":"))
        counts = {k: sum(1 for r in rows if r["kind"] == k) for k in TOLERANCE}
        self.stdout.write(self.style.SUCCESS(f"{counts} → {OUT.name}, {OUT.stat().st_size // 1024} KB"))
