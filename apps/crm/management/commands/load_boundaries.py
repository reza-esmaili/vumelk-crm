"""Loads outlines for the map.

    python manage.py load_boundaries --regions                # provinces and cities, from Neshan
    python manage.py load_boundaries --list                   # cities with shapes, and what each would cost
    python manage.py load_boundaries --city تهران             # one city: shapes named by Neshan
    python manage.py load_boundaries --align تهران            # report old names Neshan does not use
    python manage.py load_boundaries --city-name تهران --merge "گیشا=کوی نصر"
    python manage.py load_boundaries --refine تهران           # divide outlines the way Neshan does
    python manage.py load_boundaries --refine تهران --only "امیرآباد,جهاد" --density 15 --share 0
    python manage.py load_boundaries --fill تهران             # name the gaps between outlines
    python manage.py load_boundaries --settle تهران           # districts Neshan puts in another city

--city asks Neshan about a few points in every shape, so it uses the service
key's quota: about --points requests per shape. --list shows the total first.
--refine asks Neshan about a grid of points in every neighborhood outline
(6 per km², 8 to 30 each) and uses the mismatches saved files have reported.
With --only it asks about the named outlines alone; a higher --density and
--share 0 find a neighborhood that takes only a corner of one.
--fill asks about the ground no outline covers and gives each piece to the
neighborhood Neshan names there. --settle moves a district whose points
Neshan places in another city (Tehran's 20 is Rey) using saved answers only.
Answers are kept in --memo, so a run that stops halfway does not pay twice.
--align only guesses, from geocoding the old name. Check each guess on the map
and give --merge the old name and Neshan's name.
"""
import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.crm.models import City
from apps.crm.services import boundaries
from apps.integrations.neshan import NeshanError
from apps.integrations.vumelk import norm_name


class Command(BaseCommand):
    help = "Loads province, city, district and neighborhood outlines"

    def add_arguments(self, parser):
        parser.add_argument("--regions", action="store_true")
        parser.add_argument("--list", action="store_true")
        parser.add_argument("--city")
        parser.add_argument("--province", help="when two provinces have a city of this name")
        parser.add_argument("--points", type=int, default=boundaries.POINTS)
        parser.add_argument("--align", help="a city")
        parser.add_argument("--city-name", help="the city of --merge")
        parser.add_argument("--merge", action="append", default=[], help="old name=Neshan's name")
        parser.add_argument("--refine", help="a city")
        parser.add_argument("--only", default="", help="--refine: outline names, comma separated")
        parser.add_argument("--density", type=int, default=boundaries.DENSITY, help="points per km²")
        parser.add_argument("--share", type=float, default=boundaries.SPLIT_SHARE,
                            help="--refine: least share of an outline's points that divides it")
        parser.add_argument("--fill", help="a city")
        parser.add_argument("--settle", help="a city")
        parser.add_argument("--memo", default=str(Path(settings.BASE_DIR) / "var" / "neshan-points.json"))

    def handle(self, *args, regions=False, list=False, city=None, province=None, points=3, align=None, city_name=None,
               merge=(), refine=None, only="", density=boundaries.DENSITY, share=boundaries.SPLIT_SHARE, fill=None,
               settle=None, memo="", **kw):
        try:
            if regions:
                self.stdout.write(f"{len(boundaries.load_regions(self.stdout.write))} outlines")
            if list:
                self.show(points)
            if city:
                self.load(city, province, points)
            if align:
                boundaries.align(self.find(align, province), self.stdout.write)
            if merge:
                self.merge(city_name, province, merge)
            if settle:
                self.settle(self.find(settle, province), Path(memo))
            if refine:
                names = [x.strip() for x in only.split(",") if x.strip()]
                self.refine(self.find(refine, province), Path(memo), names, density, share)
            if fill:
                self.fill(self.find(fill, province), Path(memo), density)
        except NeshanError as e:
            raise CommandError(str(e)) from e
        except ValueError as e:
            raise CommandError(str(e)) from e

    def remembered(self, memo, run):
        """Runs run(ask) with Neshan's answers kept in the memo file."""
        memo.parent.mkdir(parents=True, exist_ok=True)
        saved = json.loads(memo.read_text(encoding="utf-8")) if memo.exists() else {}
        self.stdout.write(f"{len(saved)} answers already saved")

        def ask(point):
            key = f"{point.y:.5f},{point.x:.5f}"
            if key not in saved:
                saved[key] = boundaries._ask(point) or {}
                if len(saved) % 50 == 0:
                    memo.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
            return saved[key]
        try:
            return run(ask)
        finally:
            memo.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")

    def refine(self, city, memo, only, density, share):
        cost, outlines = boundaries.refine_plan(city, only, density)
        self.stdout.write(f"{city.name}: {outlines} outlines, about {cost} points")
        self.remembered(memo, lambda ask: boundaries.refine_city(city, ask, self.stdout.write, only, density, share))

    def fill(self, city, memo, density):
        cost, parts, km2 = boundaries.fill_plan(city, density)
        self.stdout.write(f"{city.name}: {parts} gaps, {km2} km², about {cost} points")
        self.remembered(memo, lambda ask: boundaries.fill_gaps(city, ask, self.stdout.write, density))

    def settle(self, city, memo):
        from shapely.geometry import Point
        saved = json.loads(memo.read_text(encoding="utf-8")) if memo.exists() else {}
        heard = [(Point(float(k.split(",")[1]), float(k.split(",")[0])), a) for k, a in saved.items()]
        if not boundaries.settle(city, heard, self.stdout.write):
            self.stdout.write("no district to move")

    def merge(self, name, province, merge):
        if not name or any("=" not in x for x in merge):
            raise CommandError('--city-name and --merge "old=new" are needed')
        try:
            boundaries.merge_names(self.find(name, province), [x.split("=", 1) for x in merge], self.stdout.write)
        except ValueError as e:
            raise CommandError(str(e)) from e

    def show(self, points):
        counts = {}
        for r in boundaries.read_data():
            if r["kind"] in ("district", "hood"):
                counts[r["city"]] = counts.get(r["city"], 0) + 1
        for name, n in sorted(counts.items(), key=lambda x: -x[1]):
            self.stdout.write(f"{name}: {n} shapes, about {n * points} requests")
        self.stdout.write(f"total: {sum(counts.values()) * points} requests")

    def find(self, name, province):
        key = norm_name(name)
        cities = [c for c in City.objects.select_related("province") if norm_name(c.name) == key
                  and (not province or norm_name(c.province.name) == norm_name(province))]
        if len(cities) != 1:
            raise CommandError(f"{len(cities)} cities match; use --province" if cities else "city not found")
        return cities[0]

    def load(self, name, province, points):
        city = self.find(name, province)
        key, prov = norm_name(city.name), norm_name(city.province.name)
        rows = [r for r in boundaries.read_data() if norm_name(r["city"]) == key and norm_name(r["province"]) == prov]
        if not rows:
            raise CommandError("no shapes for this city")
        made = boundaries.load_city(city, rows, points, self.stdout.write)
        shown = sum(1 for b in made if not b.review)
        self.stdout.write(self.style.SUCCESS(f"{city.name}: {shown} outlines, {len(made) - shown} waiting for review"))
