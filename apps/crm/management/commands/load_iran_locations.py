"""Loads Iran's provinces and cities (official divisions, end of 1404).

    python manage.py load_iran_locations

Safe to run again: existing rows are matched loosely by name and kept, so
files and demands stay attached. Districts and neighborhoods are not part of
this list; they are learned from the map (services/places.py).
"""
import json
from pathlib import Path

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.crm.models import City, County, Province
from apps.crm.services.places import find_county
from apps.integrations.vumelk import norm_name

DATA = Path(__file__).resolve().parents[2] / "data" / "iran_locations.json"


class Command(BaseCommand):
    help = "Loads the official list of Iran's provinces and cities"

    @transaction.atomic
    def handle(self, *args, **kw):
        tree = json.loads(DATA.read_text(encoding="utf-8"))
        provinces = {norm_name(p.name): p for p in Province.objects.all()}
        added = 0
        for row in tree:
            prov = provinces.get(norm_name(row["name"])) or Province.objects.create(name=row["name"])
            prov.lat, prov.lng = row["lat"], row["lng"]
            prov.save(update_fields=["lat", "lng"])
            cities = {norm_name(c.name): c for c in prov.cities.all()}
            for r in row["cities"]:
                city = cities.get(norm_name(r["name"]))
                if city is None:
                    city = City(province=prov, name=r["name"])
                    added += 1
                if r["county"]:
                    city.county = find_county(prov, r["county"]) or County.objects.create(province=prov, name=r["county"][:60])
                city.lat, city.lng = r["lat"] or city.lat, r["lng"] or city.lng
                city.save()
            for county in prov.counties.filter(seat=None):
                county.seat = next((c for c in prov.cities.all() if norm_name(c.name) == norm_name(county.name)), None) or                     county.cities.first()
                county.save(update_fields=["seat"])
        self.stdout.write(self.style.SUCCESS(f"{Province.objects.count()} provinces, {City.objects.count()} cities ({added} added)"))
