"""Visit requests placed on Vumelk ads.

A request belongs to the consultant who owns the ad (on the platform it is
sent to them, not to the agency). In the CRM it becomes:

- a lead linked to the ad's file, so the person can be followed up like any
  other customer;
- a «بازدید» activity on that consultant's calendar at the time the person
  picked, which the manager sees on the agency calendar as well.

Replies and status changes made in the CRM go back to the platform, so the
applicant sees them on vumelk.ir.
"""
import datetime as dt
import logging

from django.db.models import Q
from django.utils import timezone

from apps.crm import fa as F
from apps.crm.models import Activity, Ad, Lead, Notification, Property, VisitRequest
from apps.integrations.vumelk import VumelkError, client, visit_to_fields

log = logging.getLogger("apps.visits")
VISIT_MINUTES = 60


def upsert(agency, raw):
    """Takes one visit-request resource from the platform. Returns (visit or None, created)."""
    from apps.crm.services.ads import agent_for
    f = visit_to_fields(raw)
    if not f["id"]:
        return None, False
    v = VisitRequest.objects.filter(agency=agency, vumelk_id=f["id"]).first()
    created = v is None
    if v and f["version"] and v.version and f["version"] < v.version:
        return v, False
    v = v or VisitRequest(agency=agency, vumelk_id=f["id"])
    ad = Ad.objects.filter(agency=agency, vumelk_id=f["ad_ref"]).first() if f["ad_ref"] else None
    v.ad, v.ad_ref = ad, f["ad_ref"]
    v.agent = (agent_for(agency, f["user_ref"]) if f["user_ref"] else None) or (ad.agent if ad else None) or v.agent
    v.name, v.mobile, v.description = f["name"], f["mobile"], f["description"]
    v.visit_at, v.status, v.reply_text = f["visit_at"] or v.visit_at, f["status"], f["reply_text"]
    v.version = f["version"] or v.version
    if f["created_at"]:
        v.created_at = f["created_at"]
    v.updated_at = f["updated_at"] or timezone.now()
    v.save()
    _ensure_lead(v)
    sync_activity(v)
    if created and v.is_open:
        when = f" · {F.d_m(v.visit_at)} ساعت {F.hm(v.visit_at)}" if v.visit_at else ""
        Notification.objects.create(agency=agency, member=v.agent, tone="info",
                                    text=f"درخواست بازدید جدید از ویوملک: {v.name}{when}", url=f"/ads/?tab=visits&v={v.pk}")
    return v, created


def _property(v):
    if v.ad_id and v.ad.property_id:
        return v.ad.property
    return Property.objects.filter(agency=v.agency, ad_id=v.ad_ref).first() if v.ad_ref else None


def _ensure_lead(v):
    if v.lead_id or not v.mobile:
        return
    ext = f"vr-{v.vumelk_id}"
    lead = Lead.objects.filter(external_id=ext).first()
    if not lead:
        when = f"بازدید درخواستی: {F.full(v.visit_at)}" if v.visit_at else ""
        lead = Lead.objects.create(
            agency=v.agency, name=v.name, mobile=v.mobile, source="vumelk", channel="درخواست بازدید",
            property=_property(v), about="\n".join(x for x in (when, v.description) if x), assignee=v.agent,
            external_id=ext, at=v.created_at,
        )
    v.lead = lead
    v.save(update_fields=["lead"])


def sync_activity(v):
    """Keeps the calendar event of a visit request in step with it."""
    act = v.activity
    if not v.visit_at or not v.agent_id:
        return
    if v.status == "canceled":
        if act and act.status == "planned":
            act.status = "canceled"
            act.save(update_fields=["status"])
        return
    status = "done" if v.status == "done" else "planned"
    if act is None:
        act = Activity(agency=v.agency, type="visit", duration=VISIT_MINUTES)
    moved = act.pk and (act.at != v.visit_at or act.agent_id != v.agent_id)
    act.agent, act.at, act.property = v.agent, v.visit_at, _property(v)
    act.title = f"بازدید {v.name} (درخواست ویوملک)"
    act.note = v.description
    if act.status in ("planned", "canceled") or status == "done":
        act.status = status
    if moved:
        act.reminded = False
    act.save()
    if v.activity_id != act.pk:
        v.activity = act
        v.save(update_fields=["activity"])
    clash = overlapping(act)
    if clash and (moved or v.status == "new"):
        Notification.objects.create(agency=v.agency, member=v.agent, tone="amber",
                                    text=f"تداخل بازدید {v.name} با «{clash.title}» در {F.hm(act.at)}",
                                    url="/calendar/?mode=agenda")


def overlapping(act):
    """Another planned activity of the same consultant that overlaps this one."""
    end = act.at + dt.timedelta(minutes=act.duration)
    for other in Activity.objects.filter(agency=act.agency, agent=act.agent, status="planned",
                                         at__lt=end, at__gte=act.at - dt.timedelta(hours=4)).exclude(pk=act.pk):
        if other.at + dt.timedelta(minutes=other.duration) > act.at:
            return other
    return None


def reply(v, member, text, status, visit_at=None):
    """Answers a visit request from the CRM; the platform shows it to the applicant.
    Returns an error message, or None."""
    try:
        res = client().reply_visit(v, text, status, visit_at)
    except VumelkError as e:
        log.warning("visit reply %s failed: %s", v.vumelk_id, e)
        return "ارسال پاسخ به ویوملک ناموفق بود · دوباره امتحان کنید"
    f = visit_to_fields({**res, "id": v.vumelk_id}) if res else None
    v.reply_text = text
    v.status = (f["status"] if f and res.get("status") else status)
    if visit_at:
        v.visit_at = visit_at
    if f and f["version"]:
        v.version = f["version"]
    v.updated_at = timezone.now()
    v.save()
    if v.lead_id and not v.lead.answered:
        v.lead.answered = True
        v.lead.save(update_fields=["answered"])
    sync_activity(v)
    return None


def for_member(member):
    qs = VisitRequest.objects.filter(agency=member.agency).select_related("ad__property", "agent", "activity")
    from apps.crm.services.access import level
    if level(member, "ads") == "own":
        return qs.filter(Q(agent=member) | Q(ad__agent=member))
    return qs
