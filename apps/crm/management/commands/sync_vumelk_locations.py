"""Ties the CRM location tree to the platform's ids (provinceId, cityId,
areaId = منطقه, zoneId = محله). An ad can only be sent for a file whose
neighborhood has a Vumelk id.

    python manage.py sync_vumelk_locations              # match by name, add what is missing
    python manage.py sync_vumelk_locations --match-only # only match, report the rest

Names are compared loosely («منطقه ۲» = «منطقه 2», «سعادت‌آباد» = «سعادت آباد»).
The lookups are public on the platform, so this works without an API token
and also in mock mode.
"""
from django.core.management.base import BaseCommand, CommandError

from apps.crm.models import City, District, Neighborhood, Province
from apps.integrations.vumelk import LiveClient, VumelkError, norm_name


class Command(BaseCommand):
    help = "Matches provinces, cities, districts and neighborhoods with Vumelk ids"

    def add_arguments(self, parser):
        parser.add_argument("--match-only", action="store_true")

    def handle(self, *args, match_only=False, **kw):
        self.api, self.create = LiveClient(), not match_only
        self.stats = {"matched": 0, "created": 0, "missing": []}
        try:
            for pv in self.api.lookup("provinces"):
                prov = self.tie(Province.objects.all(), pv, lambda: Province(name=pv["name"]))
                if not prov:
                    continue
                for cv in self.api.lookup("cities", id=pv["id"]):
                    # The platform files some cities under another province (Karaj under Tehran);
                    # the official list decides, so a city found elsewhere is used as it is.
                    known = prov.cities.all() if any(norm_name(c.name) == norm_name(cv["name"]) for c in prov.cities.all()) \
                        else City.objects.all()
                    city = self.tie(known, cv, lambda: City(province=prov, name=cv["name"]))
                    if not city:
                        continue
                    for av in self.api.lookup("areas", id=cv["id"]):
                        dist = self.tie(city.districts.all(), av, lambda: District(city=city, name=av["name"]))
                        if not dist:
                            continue
                        for zv in self.api.lookup("zones", id=av["id"]):
                            hood = self.tie(city.neighborhoods.all(), zv, lambda: Neighborhood(city=city, district=dist, name=zv["name"]))
                            if hood and hood.district_id != dist.pk:
                                hood.district = dist
                                hood.save(update_fields=["district"])
                    self.loose_zones(city, cv["id"])
        except VumelkError as e:
            raise CommandError(f"Vumelk lookup failed: {e}") from e
        s = self.stats
        self.stdout.write(self.style.SUCCESS(f"{s['matched']} matched, {s['created']} added"))
        for name in s["missing"]:
            self.stdout.write(f"  not in CRM: {name}")

    def loose_zones(self, city, ref):
        """Neighborhoods with an empty areaId, which is most of them outside the big cities."""
        try:
            zones = self.api.lookup("city_zones", id=ref)
        except VumelkError as e:
            self.stderr.write(f"neighborhoods of {city.name} without a district: {e}")
            return
        for zv in zones:
            self.tie(city.neighborhoods.all(), zv, lambda: Neighborhood(city=city, name=zv["name"]))

    def tie(self, qs, item, make):
        """Finds the CRM row for a platform item (by id, then by name) and stores the id."""
        row = qs.filter(vumelk_id=item["id"]).first()
        if not row:
            key = norm_name(item["name"])
            row = next((r for r in qs.filter(vumelk_id=None) if key in (norm_name(r.name), *map(norm_name, getattr(r, "known_as", "").split("\n")))), None)
        if row:
            if row.vumelk_id != item["id"]:
                row.vumelk_id = item["id"]
                row.save(update_fields=["vumelk_id"])
            self.trust(row)
            self.stats["matched"] += 1
            return row
        if not self.create:
            self.stats["missing"].append(item["name"])
            return None
        row = make()
        row.vumelk_id = item["id"]
        row.save()
        self.trust(row)
        self.stats["created"] += 1
        return row

    def trust(self, row):
        """Districts and neighborhoods on the platform's list need no learning."""
        if isinstance(row, (District, Neighborhood)) and not row.verified:
            row.verified = True
            row.save(update_fields=["verified"])
