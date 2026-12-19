"""Documents of a property file (deed, contract, ID scans) as the CRM keeps them.

They are private: only whoever may see the private parts of the file opens them
(access.can_private). So they are kept outside MEDIA_ROOT, which nginx serves to
anyone with the link, under a random name, and every download goes through
`serve()`, which checks access first. In production nginx sends the bytes
(X-Accel-Redirect to an internal location); elsewhere Django does.
"""
import mimetypes
import os
import uuid
from pathlib import Path
from urllib.parse import quote

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.http import FileResponse, Http404, HttpResponse
from django.utils import timezone

MAX_MB = 20
# What a consultant scans or exports; nothing a browser would run (html, svg, js).
ALLOWED = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif", ".tif", ".tiff",
           ".doc", ".docx", ".xls", ".xlsx", ".odt", ".ods", ".txt", ".zip", ".rar"}
INLINE = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
          ".webp": "image/webp", ".gif": "image/gif"}


class PrivateStorage(FileSystemStorage):
    """FileSystemStorage rooted at PRIVATE_MEDIA_ROOT, with no public URL."""

    @property
    def base_location(self):
        return Path(settings.PRIVATE_MEDIA_ROOT)

    @property
    def location(self):
        return os.path.abspath(self.base_location)

    @property
    def base_url(self):
        return None

    def url(self, name):
        raise ValueError("private files have no public address")


def private_storage():
    return PrivateStorage()


def upload_to(instance, filename):
    return timezone.now().strftime("docs/%Y/%m/") + uuid.uuid4().hex + extension(filename)


def extension(filename):
    ext = os.path.splitext(filename or "")[1].lower()
    return ext if ext in ALLOWED else ""


def problem(upload):
    """Why this upload cannot be kept, or "" if it can."""
    if not extension(upload.name):
        return f"«{upload.name}» پذیرفته نشد؛ فقط PDF، تصویر، Word، Excel، متن و فایل فشرده"
    if upload.size > MAX_MB * 1024 * 1024:
        return f"«{upload.name}» بزرگ‌تر از {MAX_MB} مگابایت است"
    return ""


def display_name(filename):
    """The name shown to the agency: the uploaded name without any folder part."""
    name = os.path.basename((filename or "").replace("\\", "/")).strip()
    return name[:200] or "مدرک"


def save_all(prop, uploads):
    """Keeps every acceptable upload; returns (how many were kept, messages for the rest)."""
    from apps.crm.models import PropertyDocument
    kept, errors = 0, []
    for f in uploads:
        why = problem(f)
        if why:
            errors.append(why)
            continue
        PropertyDocument.objects.create(property=prop, file=f, name=display_name(f.name))
        kept += 1
    return kept, errors


def _remove_file(sender, instance, **kwargs):
    """A deleted document (or a deleted property file) leaves nothing on disk."""
    if instance.file:
        instance.file.delete(save=False)


def connect():
    from django.db.models.signals import post_delete

    from apps.crm.models import PropertyDocument
    post_delete.connect(_remove_file, sender=PropertyDocument, dispatch_uid="documents-remove-file")


def serve(doc):
    """The download response for a document the caller may already see."""
    if not doc.file or not doc.file.storage.exists(doc.file.name):
        raise Http404("document")
    ext = os.path.splitext(doc.file.name)[1].lower()
    inline = ext in INLINE
    ctype = INLINE.get(ext) or mimetypes.guess_type("x" + ext)[0] or "application/octet-stream"
    name = display_name(doc.name)
    if not os.path.splitext(name)[1] and ext:
        name += ext
    disposition = f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(name)}"
    prefix = settings.PRIVATE_MEDIA_INTERNAL_URL
    if prefix:
        resp = HttpResponse(content_type=ctype)
        resp["X-Accel-Redirect"] = prefix.rstrip("/") + "/" + quote(doc.file.name)
    else:
        resp = FileResponse(doc.file.open("rb"), content_type=ctype)
    resp["Content-Disposition"] = disposition
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, no-store"
    return resp
