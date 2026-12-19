"""Property photos as the CRM stores them.

Photos leave the CRM (ads, the network) and /media/ is open to anyone with the
link, so each one is decoded and written again as a plain JPEG. That drops
EXIF, where a phone keeps the GPS point of the building, and gives the file a
name nobody can guess, since photos of private files sit in the same folder.
"""
import uuid
from io import BytesIO

from django.core.files.base import ContentFile
from PIL import Image, ImageOps

MAX_SIDE = 2000


def to_jpeg(raw):
    """JPEG bytes of an image, or None if it is not one."""
    try:
        img = ImageOps.exif_transpose(Image.open(BytesIO(raw)))
        img.thumbnail((MAX_SIDE, MAX_SIDE))
        out = BytesIO()
        img.convert("RGB").save(out, "JPEG", quality=85, optimize=True)
        return out.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        return None


def as_file(body):
    return ContentFile(body, name=f"{uuid.uuid4().hex}.jpg")


def from_upload(upload):
    """A photo sent through a form, ready for an ImageField; None if it is not an image."""
    body = to_jpeg(upload.read())
    return as_file(body) if body else None


def make_cover(prop, photo):
    """Put `photo` first among the property's photos; the first one is the cover
    (تصویر شاخص) in lists, cards and the ad. The others keep their order."""
    if photo is None or photo.property_id != prop.pk:
        return
    rest = [ph for ph in prop.photos.exclude(pk=photo.pk).order_by("order", "id")]
    for i, ph in enumerate([photo, *rest]):
        if ph.order != i:
            ph.order = i
            ph.save(update_fields=["order"])


def cover_from_key(key, saved, ad_photos, new_photos):
    """The photo a form's cover key points at.

    key        "old:<pk>" | "ad:<url>" | "new:<index of the uploaded file>"
    saved      queryset of the property's photos (for old:)
    ad_photos  {url: photo} copied from the source ad in this save
    new_photos {index: photo} uploaded in this save
    """
    kind, _, ref = (key or "").partition(":")
    if kind == "old" and ref.isdigit():
        return saved.filter(pk=int(ref)).first()
    if kind == "ad":
        return ad_photos.get(ref)
    if kind == "new" and ref.isdigit():
        return new_photos.get(int(ref))
    return None
