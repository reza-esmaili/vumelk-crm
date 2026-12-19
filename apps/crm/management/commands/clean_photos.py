"""Rewrites stored property photos the way new ones are saved (services/photos.py).

    python manage.py clean_photos

Run once after deploying: photos uploaded earlier may still carry EXIF, with
the GPS point of the building, under a predictable name. Safe to run again.
"""
from django.core.management.base import BaseCommand

from apps.crm.models import PropertyPhoto
from apps.crm.services import photos


class Command(BaseCommand):
    help = "Strips metadata from stored property photos and renames them"

    def handle(self, *args, **kw):
        done = failed = 0
        for row in PropertyPhoto.objects.iterator():
            try:
                with row.image.open("rb") as f:
                    body = photos.to_jpeg(f.read())
            except OSError:
                body = None
            if not body:
                failed += 1
                continue
            old, clean = row.image.name, photos.as_file(body)
            row.image.save(clean.name, clean, save=True)
            row.image.storage.delete(old)
            done += 1
        self.stdout.write(self.style.SUCCESS(f"{done} photos rewritten, {failed} could not be read"))
