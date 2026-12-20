"""Shared sign-in with Vumelk (docs/vumelk-sso.md).

Vumelk owns the sign-in page and a shared session, kept in a cookie on
vumelk.ir. The CRM never shows a sign-in form of its own:

- a visitor without a CRM session is sent to Vumelk's /sso/authorize with a
  state and a PKCE challenge. With a shared session open, Vumelk sends the
  browser straight back with a one-time code; otherwise it shows its sign-in
  page first;
- the callback exchanges the code server to server for the profile and the
  id of the shared session (sid), which the CRM session keeps;
- every few minutes the CRM asks Vumelk whether that sid is still open, and
  Vumelk also sends session.revoked when it is closed, so signing out on
  either side signs out of both;
- signing out here closes the shared session server to server (revoke), so
  no page on vumelk.ir changes state on a plain GET.
"""
import base64
import hashlib
import secrets
import time
from urllib.parse import urlencode

from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import transaction

from apps.accounts.models import Agency, DeviceSession, Member, User
from apps.crm.fa import to_en
from apps.integrations.vumelk import VumelkError, client


class SSOError(Exception):
    pass


def callback_url():
    return settings.VUMELK["CRM_BASE_URL"].rstrip("/") + "/accounts/sso/callback/"


def login_url(request, force=False):
    """Vumelk's authorize address for a new sign-in. The state and the PKCE
    verifier are new for every sign-in and wait in this browser's session for
    the callback, which accepts them once and only for SSO_FLOW_TTL seconds.
    force asks Vumelk for the sign-in page even with a shared session open."""
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    request.session["sso_flow"] = {"state": state, "verifier": verifier, "at": time.time()}
    q = {"client_id": settings.VUMELK["SSO_CLIENT_ID"], "redirect_uri": callback_url(), "state": state,
         "code_challenge": challenge, "code_challenge_method": "S256"}
    if force:
        q["prompt"] = "login"
    return settings.VUMELK["SSO_AUTHORIZE_URL"] + "?" + urlencode(q)


def flow_fresh(flow):
    return time.time() - float(flow.get("at") or 0) <= settings.VUMELK["SSO_FLOW_TTL"]


def revoke(sid):
    """Closes the shared session on Vumelk. False when Vumelk could not be reached."""
    try:
        client().sso_revoke(sid, "logout")
        return True
    except VumelkError:
        return False


def exchange(code, verifier=""):
    if not code:
        raise SSOError("code missing")
    try:
        return client().sso_exchange(code, verifier, callback_url())
    except VumelkError as e:
        raise SSOError(str(e)) from e


def still_open(sid, user):
    """Whether the shared session is open and still this user's. None when
    Vumelk could not be asked, so a network hiccup signs nobody out."""
    try:
        js = client().sso_introspect(sid)
    except VumelkError:
        return None
    if not js.get("active"):
        return False
    uid = str(js.get("userId") or "")
    return not (uid and user.vumelk_user_id and uid != str(user.vumelk_user_id))


def end_sessions(sid="", vumelk_user_id=""):
    """Closes the CRM sessions of a shared session, or of every session of a
    Vumelk user when no sid is given. Returns how many were closed."""
    if sid:
        rows = DeviceSession.objects.filter(vumelk_sid=sid)
    elif vumelk_user_id:
        rows = DeviceSession.objects.filter(user__vumelk_user_id=str(vumelk_user_id))
    else:
        return 0
    keys = list(rows.values_list("session_key", flat=True))
    Session.objects.filter(session_key__in=keys).delete()
    rows.delete()
    return len(keys)


@transaction.atomic
def link_profile(profile):
    """profile: {id, mobile, name, agency_id, agency_name, is_agency_owner, role}.
    Returns (user, member or None)."""
    mobile = to_en(profile.get("mobile") or "")
    vid = str(profile.get("id") or "")
    if not mobile:
        raise SSOError("پروفایل ویوملک شماره موبایل ندارد")
    user = User.objects.filter(vumelk_user_id=vid).first() if vid else None
    user = user or User.objects.filter(mobile=mobile).first()
    if not user:
        user = User.objects.create(username=f"vm{mobile}", mobile=mobile, vumelk_user_id=vid or None)
        user.set_unusable_password()
    user.display_name = profile.get("name") or user.display_name
    if vid:
        user.vumelk_user_id = vid
    user.mobile = mobile
    user.save()

    agency_ref = str(profile.get("agency_id") or "")
    if agency_ref:
        # the agency Vumelk says this user works for now
        member = Member.objects.filter(user=user, agency__vumelk_agency_id=agency_ref).first() or \
            Member.objects.filter(mobile=mobile, user__isnull=True, agency__vumelk_agency_id=agency_ref).first()
    else:
        member = Member.objects.filter(user=user).first() or Member.objects.filter(mobile=mobile, user__isnull=True).first()
    if not member and agency_ref:
        # an agency that started on the CRM's own sign-in (CRM_AUTH_MODE=local) joins its Vumelk agency
        member = Member.objects.filter(user=user, agency__vumelk_agency_id__isnull=True).select_related("agency").first()
        if member and not Agency.objects.filter(vumelk_agency_id=agency_ref).exists():
            member.agency.vumelk_agency_id = agency_ref
            member.agency.save(update_fields=["vumelk_agency_id"])
        else:
            member = None
    if member and agency_ref:
        role = Member.MANAGER if profile.get("is_agency_owner") else profile.get("role")
        if role and member.role != role:
            member.role = role
        if profile.get("agency_name") and member.agency.name != profile["agency_name"]:
            member.agency.name = profile["agency_name"]
            member.agency.save(update_fields=["name"])
    if not member and agency_ref:
        agency = Agency.objects.filter(vumelk_agency_id=agency_ref).first()
        if profile.get("is_agency_owner"):
            agency = agency or Agency.objects.create(vumelk_agency_id=agency_ref, name=profile.get("agency_name") or "آژانس من")
            member = Member.objects.create(agency=agency, name=user.name, mobile=mobile, role=Member.MANAGER)
        elif agency and profile.get("role"):
            # The platform is the source of truth for agency membership.
            member = Member.objects.create(agency=agency, name=user.name, mobile=mobile, role=profile["role"])
    if member:
        from apps.crm.services.defaults import ensure_agency_defaults
        ensure_agency_defaults(member.agency)
        member.user = user
        member.pending = False
        if not member.name:
            member.name = user.name
        member.save()
    return user, member
