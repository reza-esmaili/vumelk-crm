"""Outbound queue: CRM changes that Vumelk did not accept on the first try.

The CRM always tries to send a change straight away, inside the request. When
that fails because vumelk.ir is slow or down, enqueue() records what to send
and vumelk_worker (a long-running process, see docs/deploy.md) sends it again
after 5 s, 15 s, 1 min, 5 min, … and then hourly for a day. A conflict or a
refusal that needs a person (NotReady) is not retried: the file keeps its
«خطای همگام‌سازی» mark and the consultant decides.
"""
import datetime as dt
import logging

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from apps.integrations.models import OutboundJob
from apps.integrations.vumelk import Conflict, NotReady, VumelkError, client

log = logging.getLogger("apps.outbox")
BACKOFF = [5, 15, 60, 300, 900, 1800, 3600]   # seconds; then hourly
GIVE_UP = dt.timedelta(hours=24)


def enqueue(kind, prop, error=""):
    """Queues a send for the file, or brings an open one forward."""
    when = timezone.now() + dt.timedelta(seconds=BACKOFF[0])
    job = OutboundJob.objects.filter(kind=kind, property=prop, done=False).first()
    if job:
        job.next_at = min(job.next_at, when)
        job.last_error = str(error)[:300]
        job.save(update_fields=["next_at", "last_error"])
        return job
    try:
        with transaction.atomic():
            return OutboundJob.objects.create(kind=kind, property=prop, next_at=when, last_error=str(error)[:300])
    except IntegrityError:   # another request queued it a moment ago
        return OutboundJob.objects.filter(kind=kind, property=prop, done=False).first()


def pending(prop):
    return OutboundJob.objects.filter(property=prop, done=False).exists()


def _send(job):
    from apps.crm.services import ads
    prop = job.property
    if job.kind == "push_ad":
        if prop.ad_status not in ads.LIVE or not prop.ad_id:
            return
        ads._take(prop, client().update_ad(prop))
        prop.synced_at = timezone.now()
    elif job.kind == "deactivate_ad":
        if prop.ad_id:
            client().deactivate_ad(prop)
    elif job.kind == "delete_ad":
        client().delete_ad(prop)
        ads._archive(prop, "آگهی حذف شد · فایل آرشیو شد (ارسال دوباره خودکار)")
        return
    # the error mark goes only when nothing else is still waiting for this file
    if not OutboundJob.objects.filter(property=prop, done=False).exclude(pk=job.pk).exists():
        prop.sync_error = False
    prop.save()
    ads.mirror(prop)


def _close(job, ok, error=""):
    job.done = True
    job.failed = not ok
    job.finished_at = timezone.now()
    job.last_error = str(error)[:300]
    job.save(update_fields=["done", "failed", "finished_at", "last_error"])


def _stop(job, text):
    """Gives up: the file keeps its error mark and its consultant is told."""
    from apps.crm.models import Notification
    prop = job.property
    _close(job, False, text)
    prop.sync_error = True
    prop.save(update_fields=["sync_error"])
    prop.log.create(text=f"{job.get_kind_display()} در ویوملک ناموفق ماند: {text}")
    Notification.objects.create(agency=prop.agency, member=prop.agent, tone="danger",
                                text=f"{job.get_kind_display()} فایل {prop.code} به ویوملک نرسید", url=f"/files/{prop.pk}/")


def run_one(job):
    try:
        _send(job)
    except Conflict:
        _stop(job, "آگهی هم‌زمان در ویوملک ویرایش شده است")
        return False
    except NotReady as e:
        _stop(job, str(e))
        return False
    except VumelkError as e:
        job.attempts += 1
        if timezone.now() - job.created_at >= GIVE_UP:
            _stop(job, "ویوملک یک روز در دسترس نبود")
            return False
        wait = BACKOFF[job.attempts] if job.attempts < len(BACKOFF) else 3600
        job.next_at = timezone.now() + dt.timedelta(seconds=wait)
        job.last_error = str(e)[:300]
        job.save(update_fields=["attempts", "next_at", "last_error"])
        return False
    _close(job, True)
    return True


def run_due(limit=50):
    """Sends what is due. Safe to run from several processes at once.
    Until the CRM is linked to Vumelk the queue just waits."""
    if not settings.VUMELK_LINKED:
        return 0
    sent = 0
    for _ in range(limit):
        with transaction.atomic():
            qs = OutboundJob.objects.filter(done=False, next_at__lte=timezone.now()).order_by("next_at")
            if connection.features.has_select_for_update_skip_locked:
                qs = qs.select_for_update(skip_locked=True)
            job = qs.select_related("property__agency", "property__agent").first()
            if job is None:
                break
            try:
                sent += run_one(job)
            except Exception:   # never let one bad job stop the queue
                log.exception("outbox job %s", job.pk)
                job.attempts += 1
                job.next_at = timezone.now() + dt.timedelta(seconds=300)
                job.save(update_fields=["attempts", "next_at"])
    return sent
