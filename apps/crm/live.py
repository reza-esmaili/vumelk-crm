"""Live updates for open pages, without websockets.

Every save of something a colleague's open page shows (files, ads, leads,
visit requests, notifications, cases, contracts, network requests) bumps
Agency.live_version. Open pages ask /live/ every few seconds while visible;
the answer is a couple of counts, so it costs about as much as a static file.
When the version moved, the page refreshes its badges, shows new
notifications and offers «به‌روزرسانی» instead of reloading under the user.
"""
from django.db.models import F
from django.db.models.signals import post_delete, post_save

TRACKED = ["Property", "Ad", "Lead", "VisitRequest", "Notification", "Case", "Activity", "Contract",
           "NetworkRequest", "CoopRequest"]


AGENCY_FIELDS = ("agency_id", "holder_agency_id", "requester_agency_id")


def bump(*agency_ids):
    ids = {a for a in agency_ids if a}
    if ids:
        from apps.accounts.models import Agency
        Agency.objects.filter(pk__in=ids).update(live_version=F("live_version") + 1)


def _changed(sender, instance, **kw):
    if kw.get("raw"):
        return
    bump(*(getattr(instance, f, None) for f in AGENCY_FIELDS))


def connect():
    from django.apps import apps
    for name in TRACKED:
        model = apps.get_model("crm", name)
        if not any(f.attname in AGENCY_FIELDS for f in model._meta.fields):
            continue
        post_save.connect(_changed, sender=model, dispatch_uid=f"live-save-{name}")
        post_delete.connect(_changed, sender=model, dispatch_uid=f"live-del-{name}")
