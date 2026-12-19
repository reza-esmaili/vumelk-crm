"""What each platform event does in the CRM.

The webhook view stores every delivery as a WebhookEvent and hands it to
process(). Events stored before the CRM knew how to handle them (or that
failed) are picked up again by `manage.py sync_vumelk`.
"""
import logging

from django.db import transaction

from apps.accounts.models import Agency, Member
from apps.crm.models import Ad, Lead, Notification, Property
from apps.crm.services import ads, visits
from apps.integrations.vumelk import ROLES, ad_status

log = logging.getLogger("apps.vumelk")
CHANNELS = {"call": "کلیک تماس", "chat": "چت", "visit_request": "درخواست بازدید"}
HANDLERS = {}
USER_HANDLERS = {}  # events about a user's sign-in, which belong to no agency


def handles(*events):
    def wrap(fn):
        for e in events:
            HANDLERS[e] = fn
        return fn
    return wrap


def handles_user(*events):
    def wrap(fn):
        for e in events:
            USER_HANDLERS[e] = fn
        return fn
    return wrap


@handles_user("session.revoked")
def _session_revoked(data):
    """A shared session was closed on Vumelk (sign-out there, or a phone
    change): its CRM sessions close too. Without a sid, all of the user's."""
    from apps.accounts import sso
    sso.end_sessions(str(data.get("sid") or ""), "" if data.get("sid") else str(data.get("userId") or ""))


def _prop(agency, ad_id):
    return Property.objects.filter(agency=agency, ad_id=str(ad_id or "")).first() if ad_id else None


@handles("ad.created", "ad.updated")
def _ad_upsert(agency, data):
    ads.import_ad(agency, data)


@handles("ad.status_changed")
def _ad_status(agency, data):
    status = ad_status(data.get("status"))
    prop = _prop(agency, data.get("id"))
    if not prop:
        Ad.objects.filter(agency=agency, vumelk_id=str(data.get("id") or "")).update(
            status=status, reject_reason=data.get("rejectReason") or "")
        return
    if data.get("version") and int(data["version"]) > (prop.ad_version or 0):
        prop.ad_version = int(data["version"])
    if data.get("completePath"):
        prop.ad_complete_path = data["completePath"]
    ads.apply_status(prop, status, data.get("rejectReason") or "", data.get("views"), data.get("calls"))


@handles("ad.deleted")
def _ad_deleted(agency, data):
    prop = _prop(agency, data.get("id"))
    if prop:
        ads.apply_status(prop, "deleted")
    else:
        Ad.objects.filter(agency=agency, vumelk_id=str(data.get("id") or "")).update(status="deleted")


@handles("ad.assigned")
def _ad_assigned(agency, data):
    agent = ads.agent_for(agency, str(data.get("userId") or ""), str(data.get("userMobile") or ""))
    ad = Ad.objects.filter(agency=agency, vumelk_id=str(data.get("id") or "")).first()
    if not ad:
        prop = _prop(agency, data.get("id"))
        if prop:
            ads.mirror(prop)
            ad = Ad.objects.filter(agency=agency, vumelk_id=prop.ad_id).first()
    if ad and agent:
        ads.reassign(ad, agent)


@handles("ad.stats")
def _ad_stats(agency, data):
    for item in data.get("items") or []:
        ref = str(item.get("id") or "")
        nums = {"views": int(item.get("views") or 0), "calls": int(item.get("calls") or 0)}
        Property.objects.filter(agency=agency, ad_id=ref).update(**nums)
        Ad.objects.filter(agency=agency, vumelk_id=ref).update(**nums)


@handles("visit_request.created", "visit_request.updated")
def _visit(agency, data):
    visits.upsert(agency, data)


@handles("lead.created")
def _lead(agency, data):
    ext = f"vm-{data.get('id')}" if data.get("id") else None
    if ext and Lead.objects.filter(external_id=ext).exists():
        return
    prop = _prop(agency, data.get("adId"))
    ad = Ad.objects.filter(agency=agency, vumelk_id=str(data.get("adId") or "")).first() if data.get("adId") else None
    lead = Lead.objects.create(
        agency=agency, name=data.get("name") or "ناشناس", mobile=str(data.get("mobile") or ""),
        source="vumelk", channel=CHANNELS.get(data.get("channel"), data.get("channel") or ""),
        property=prop, about=data.get("message") or "", external_id=ext,
        assignee=prop.agent if prop else (ad.agent if ad else None),
    )
    Notification.objects.create(agency=agency, member=lead.assignee, tone="info", text=f"سرنخ جدید از ویوملک · {lead.name}",
                                url="/leads/")


def _find_member(agency, data):
    qs = Member.objects.filter(agency=agency)
    uid, mobile = str(data.get("userId") or ""), str(data.get("mobile") or "")
    return (qs.filter(user__vumelk_user_id=uid).first() if uid else None) or (qs.filter(mobile=mobile).first() if mobile else None)


def attach_member(agency, data):
    """A platform member of the agency: added, brought back or updated in the CRM.
    Vumelk is the source of truth for membership, role and name."""
    mobile = str(data.get("mobile") or "")
    role = ROLES.get(str(data.get("role") or "").lower())
    member = _find_member(agency, data)
    if member is None:
        if not mobile:
            return None
        return Member.objects.create(agency=agency, mobile=mobile, name=data.get("name") or mobile,
                                     role=role or Member.AGENT, pending=True, active=data.get("active", True) is not False)
    changed = []
    active = data.get("active", True) is not False
    if member.active != active:
        member.active = active
        changed.append("active")
    if role and member.role != role and member.role != Member.MANAGER:
        member.role = role
        changed.append("role")
    if data.get("name") and member.name != data["name"]:
        member.name = data["name"]
        changed.append("name")
    if mobile and member.mobile != mobile and not Member.objects.filter(agency=agency, mobile=mobile).exclude(pk=member.pk).exists():
        member.mobile = mobile
        changed.append("mobile")
    if changed:
        member.save(update_fields=changed)
    return member


@handles("member.attached", "member.updated")
def _member_attached(agency, data):
    attach_member(agency, data)


@handles("agency.updated")
def _agency_updated(agency, data):
    """Name, branch and approval state (agencies.state: 1 approved, 0 not) follow Vumelk."""
    if data.get("name"):
        agency.name = data["name"]
    if "branch" in data:
        agency.branch = data.get("branch") or ""
    if data.get("state") is not None:
        agency.suspended = str(data["state"]) not in ("1", "true", "True", "approved")
    agency.save(update_fields=["name", "branch", "suspended"])


@handles("agency.approved")
def _agency_approved(agency, data):
    agency.suspended = False
    agency.save(update_fields=["suspended"])


@handles("agency.suspended")
def _agency_suspended(agency, data):
    """The CRM closes for every member; the subscription clock keeps running."""
    agency.suspended = True
    agency.save(update_fields=["suspended"])


@handles_user("user.updated")
def _user_updated(data):
    """A Vumelk user changed name or mobile: follow it in every agency."""
    from apps.accounts.models import User
    uid = str(data.get("userId") or "")
    user = User.objects.filter(vumelk_user_id=uid).first() if uid else None
    if not user:
        return
    mobile = str(data.get("mobile") or "")
    if data.get("name"):
        user.display_name = data["name"]
    if mobile and mobile != user.mobile and not User.objects.filter(mobile=mobile).exclude(pk=user.pk).exists():
        user.mobile = mobile
    user.save(update_fields=["display_name", "mobile"])
    for m in Member.objects.filter(user=user):
        attach_member(m.agency, {"userId": uid, "mobile": mobile, "name": data.get("name")})


@handles("member.detached")
def _member_detached(agency, data):
    qs = Member.objects.filter(agency=agency)
    if data.get("userId"):
        qs.filter(user__vumelk_user_id=str(data["userId"])).update(active=False)
    if data.get("mobile"):
        qs.filter(mobile=str(data["mobile"])).update(active=False)


def process(ev):
    """Applies a stored event once. Returns True when it was applied, False
    when the CRM has no handler for it yet; raises if the handler fails."""
    if ev.processed:
        return True
    user_handler = USER_HANDLERS.get(ev.event)
    handler = HANDLERS.get(ev.event)
    if not handler and not user_handler:
        return False
    agency = None if user_handler else Agency.objects.filter(vumelk_agency_id=ev.agency_ref).first()
    if not agency and not user_handler:
        return False
    try:
        with transaction.atomic():
            if user_handler:
                user_handler(ev.payload.get("data") or {})
            else:
                handler(agency, ev.payload.get("data") or {})
    except Exception as e:
        ev.error = str(e)[:300]
        ev.save(update_fields=["error"])
        raise
    ev.processed, ev.error = True, ""
    ev.save(update_fields=["processed", "error"])
    return True
