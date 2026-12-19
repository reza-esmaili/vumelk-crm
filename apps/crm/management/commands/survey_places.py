"""Surveys the whole country's places with Neshan.

    python manage.py survey_places --villages-from iran-latest.osm.pbf   # once: OpenStreetMap's villages
    python manage.py survey_places --plan                                # what collecting would cost
    python manage.py survey_places --collect cities                      # neighborhoods of every city
    python manage.py survey_places --collect villages                    # every village
    python manage.py survey_places --collect cities --density 8 --most 3000 --named-only   # a second, denser round
    python manage.py survey_places --build                               # write the answers into the CRM
    python manage.py survey_places --city-centres                        # a centre for every city

--collect uses the Neshan service key's quota: one request per point. It can
stop at any moment and be run again; answers already in --memo are not asked
again. --build may also run again: it finds what is already there.
"""
import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.crm.services import survey
from apps.integrations.neshan import NeshanError

VAR = Path(settings.BASE_DIR) / "var" / "survey"


def osm_villages(pbf, kinds=("village", "hamlet")):
    """Named places of these kinds in an OpenStreetMap extract."""
    try:
        import osmium
    except ImportError as e:
        raise CommandError("pip install -r requirements-gis.txt") from e
    rows = []
    places = osmium.filter.TagFilter(*(("place", k) for k in kinds))
    for o in osmium.FileProcessor(str(pbf), osmium.osm.NODE).with_filter(places):
        name = (o.tags.get("name:fa") or o.tags.get("name") or "").strip()
        if name:
            rows.append({"id": o.id, "kind": o.tags["place"], "name": name,
                         "lat": round(o.location.lat, 6), "lng": round(o.location.lon, 6)})
    return rows


class Command(BaseCommand):
    help = "Collects provinces, cities, districts, neighborhoods and villages from Neshan"

    def add_arguments(self, parser):
        parser.add_argument("--villages-from", help="an OpenStreetMap .pbf extract of Iran")
        parser.add_argument("--plan", action="store_true")
        parser.add_argument("--collect", choices=["cities", "villages"])
        parser.add_argument("--build", action="store_true")
        parser.add_argument("--city-centres", action="store_true", help="give every city a centre")
        parser.add_argument("--towns-from", help="an OpenStreetMap .pbf extract: its towns help --city-centres")
        parser.add_argument("--density", type=int, default=survey.DENSITY, help="points per km² of a city")
        parser.add_argument("--most", type=int, default=survey.MOST, help="most points in one city")
        parser.add_argument("--named-only", action="store_true", help="only cities Neshan has given neighborhood names for")
        parser.add_argument("--workers", type=int, default=survey.WORKERS)
        parser.add_argument("--memo", default=str(VAR / "answers.jsonl"))
        parser.add_argument("--villages", default=str(VAR / "osm-villages.json"))

    def handle(self, *args, villages_from=None, plan=False, collect=None, build=False, density=4, workers=3,
               memo="", villages="", most=survey.MOST, named_only=False, city_centres=False, towns_from=None, **kw):
        vpath = Path(villages)
        if villages_from:
            rows = osm_villages(villages_from)
            vpath.parent.mkdir(parents=True, exist_ok=True)
            vpath.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            self.stdout.write(f"{len(rows)} villages")
        vrows = json.loads(vpath.read_text(encoding="utf-8")) if vpath.exists() else []
        tpath = VAR / "osm-towns.json"
        if towns_from:
            rows = osm_villages(towns_from, ("city", "town", "village", "suburb"))
            tpath.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            self.stdout.write(f"{len(rows)} towns")
        if city_centres:
            towns = json.loads(tpath.read_text(encoding="utf-8")) if tpath.exists() else []
            towns += vrows  # hamlets too: some small cities are only marked as one
            try:
                survey.city_centres(self.stdout.write, towns=towns)
            except NeshanError as e:
                raise CommandError(str(e)) from e
        if not (plan or collect or build):
            return
        m = survey.Memo(memo)
        try:
            if plan:
                for name, pts in (("cities", survey.city_points(density, most, named_only)), ("villages", survey.village_points(vrows))):
                    left = sum(1 for p in pts if survey.key(*p) not in m.data)
                    self.stdout.write(f"{name}: {len(pts)} points, {left} still to ask")
            if collect:
                if collect == "villages" and not vrows:
                    raise CommandError("run --villages-from first")
                pts = survey.city_points(density, most, named_only) if collect == "cities" else survey.village_points(vrows)
                survey.collect(m, pts, self.stdout.write, workers)
                self.stdout.write(self.style.SUCCESS(f"{collect}: done"))
            if build:
                survey.build(m, vrows, self.stdout.write)
        except NeshanError as e:
            raise CommandError(f"{e} — run the same command again to go on") from e
        finally:
            m.close()
