"""Property documents move out of the public media folder.

Each stored document is moved from MEDIA_ROOT to PRIVATE_MEDIA_ROOT under a
random name; the name the agency sees stays in PropertyDocument.name. A file
that is already gone is left as it is (the row still shows, the download 404s).
"""
import os
import shutil
import uuid
from pathlib import Path

from django.conf import settings
from django.db import migrations, models

import apps.crm.services.documents
from apps.crm.services.documents import ALLOWED


def move_out(apps, schema_editor):
    Doc = apps.get_model("crm", "PropertyDocument")
    public, private = Path(settings.MEDIA_ROOT), Path(settings.PRIVATE_MEDIA_ROOT)
    for d in Doc.objects.exclude(file=""):
        src = public / d.file.name
        if not src.is_file():
            continue
        ext = os.path.splitext(d.file.name)[1].lower()
        ext = ext if ext in ALLOWED else ""
        folder = os.path.dirname(d.file.name) or "docs"
        name = f"{folder}/{uuid.uuid4().hex}{ext}"
        dst = private / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        d.file.name = name
        d.save(update_fields=["file"])


class Migration(migrations.Migration):

    dependencies = [
        ("crm", "0021_settings_log"),
    ]

    operations = [
        migrations.AlterField(
            model_name="propertydocument",
            name="file",
            field=models.FileField(max_length=200, storage=apps.crm.services.documents.private_storage, upload_to=apps.crm.services.documents.upload_to),
        ),
        migrations.RunPython(move_out, migrations.RunPython.noop),
    ]
