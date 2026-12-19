"""Loads the location tree. Without a file it loads the built-in sample.

    python manage.py load_locations [tree.json]

tree.json: [{"name": "تهران", "cities": [{"name": "تهران", "districts":
            [{"name": "منطقه ۲", "neighborhoods": ["سعادت‌آباد", ...]}]}]}]
"""
import json

from django.core.management.base import BaseCommand

from apps.crm import locations


class Command(BaseCommand):
    help = "Loads provinces, cities, districts and neighborhoods"

    def add_arguments(self, parser):
        parser.add_argument("path", nargs="?")

    def handle(self, *args, path=None, **kw):
        tree = locations.LOC
        if path:
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            tree = [(p["name"], [(c["name"], [(d["name"], d["neighborhoods"]) for d in c["districts"]]) for c in p["cities"]])
                    for p in raw]
        n = len(locations.load(tree))
        self.stdout.write(self.style.SUCCESS(f"{n} neighborhoods loaded"))
