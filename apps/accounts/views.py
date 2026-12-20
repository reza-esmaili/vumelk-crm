import secrets
import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout, update_session_auth_hash
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.contrib.sessions.models import Session
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils.dateparse import parse_datetime
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from apps.accounts import local_auth, sso
from apps.accounts.models import DeviceSession, Member, OTPCode, User
from apps.accounts.netinfo import client_ip
from apps.crm.fa import mask, to_en
from apps.integrations.sms import gateway

MOCK = lambda: settings.VUMELK["MODE"] == "mock"  # noqa: E731
# Set when signing out could not close the shared session on Vumelk: the next
# sign-in then asks for the sign-in page instead of slipping back in.
REAUTH_COOKIE = "vm_reauth"


def _device_name(request):
    ua = request.META.get("HTTP_USER_AGENT", "")
    browser = next((b for b in ("Edg", "Chrome", "Firefox", "Safari") if b in ua), "مرورگر")
    browser = {"Edg": "Edge"}.get(browser, browser)
    osn = next((o for k, o in (("Android", "اندروید"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Windows", "ویندوز"),
                                ("Mac OS", "مک"), ("Linux", "لینوکس")) if k in ua), "")
    return f"{browser} · {osn}" if osn else browser


def _safe_next(request, url):
    if url and url_has_allowed_host_and_scheme(url, {request.get_host()}, require_https=request.is_secure()):
        return url
    return "/"


def login_view(request):
    """The sign-in page is Vumelk's: go there at once. This page shows only
    after a failed attempt (?failed=1), so a fault never loops."""
    if request.user.is_authenticated and request.session.get("otp_ok"):
        return redirect("/")
    request.session["next"] = _safe_next(request, request.GET.get("next"))
    if settings.LOCAL_SIGN_IN:
        return _local_login(request)
    if not MOCK() and not request.GET.get("failed"):
        return redirect(sso.login_url(request, force=bool(request.COOKIES.get(REAUTH_COOKIE))))
    return render(request, "accounts/login.html", {"step": "login", "mock": MOCK(), "conf": settings.VUMELK,
                                                   "failed": bool(request.GET.get("failed"))})


def _local_login(request):
    """Mobile and password (CRM_AUTH_MODE=local), then the SMS code if CRM_LOCAL_OTP is on."""
    mobile, err = "", ""
    if request.method == "POST":
        mobile = request.POST.get("mobile", "")
        user, err = local_auth.check(mobile, request.POST.get("password", ""), client_ip(request))
        if user:
            if settings.LOCAL_SIGN_IN_OTP:
                return _start_otp(request, user)
            return _finish_login(request, user)
    return render(request, "accounts/login.html", {"step": "password", "mobile": local_auth.normalize(mobile), "err": err})


def password_view(request):
    """Change one's password (local sign-in). Required after a temporary password."""
    if not settings.LOCAL_SIGN_IN or not request.user.is_authenticated or not request.session.get("otp_ok"):
        return redirect("accounts:login")
    user, err = request.user, ""
    forced = user.must_change_password
    if request.method == "POST":
        P = request.POST
        new, again = P.get("new", ""), P.get("again", "")
        if not forced and not user.check_password(P.get("current", "")):
            err = "رمز فعلی درست نیست."
        elif new != again:
            err = "تکرار رمز با رمز جدید یکی نیست."
        elif user.check_password(new):
            err = "رمز جدید باید با رمز فعلی فرق داشته باشد."
        else:
            try:
                validate_password(new, user)
            except ValidationError as e:
                err = " ".join(e.messages)
        if not err:
            user.set_password(new)
            user.must_change_password = False
            user.save(update_fields=["password", "must_change_password"])
            old_key = request.session.session_key
            update_session_auth_hash(request, user)
            DeviceSession.objects.filter(session_key=old_key).update(session_key=request.session.session_key)
            local_auth.sign_out_everywhere(user, keep=request.session.session_key)
            messages.success(request, "رمز عبور عوض شد؛ نشست‌های دستگاه‌های دیگر بسته شد.")
            return redirect(_safe_next(request, request.session.pop("next", "/")))
    return render(request, "accounts/login.html", {"step": "new_password", "forced": forced, "err": err})


def sso_start(request):
    if settings.LOCAL_SIGN_IN:
        return redirect("accounts:login")
    if MOCK():
        members = Member.objects.select_related("agency").filter(active=True).order_by("agency_id", "id")[:20] \
            if settings.DEMO_TOOLS else []
        return render(request, "accounts/login.html", {"step": "mock", "mock": True, "members": members})
    return redirect(sso.login_url(request, force=bool(request.COOKIES.get(REAUTH_COOKIE))))


def _start_otp(request, user):
    request.session["otp_user"] = user.pk
    otp = OTPCode.issue(user)
    if otp:
        gateway().send_otp(user.mobile, otp.code)
    return redirect("accounts:otp")


@require_POST
def sso_mock(request):
    if not MOCK():
        return HttpResponseBadRequest()
    mobile = to_en(request.POST.get("mobile", "")).strip()
    try:
        user, member = sso.link_profile({"mobile": mobile, "id": f"mock-{mobile}",
                                         "name": (Member.objects.filter(mobile=mobile).first() or Member(name="")).name})
    except sso.SSOError as e:
        messages.error(request, str(e))
        return redirect("accounts:sso_start")
    return _start_otp(request, user)


FAILED = "/accounts/login/?failed=1"


def _no_trace(resp):
    """The callback address carries the one-time code: nothing caches it and
    no page it leads to receives it as a Referer."""
    resp["Referrer-Policy"] = "no-referrer"
    return resp


@never_cache
def sso_callback(request):
    return _no_trace(_sso_callback(request))


def _sso_callback(request):
    """Back from Vumelk's /sso/authorize. Only a sign-in this browser started
    is accepted: the state must be the one kept in its session, otherwise
    someone could sign a victim into the attacker's account. The flow is
    used up on the first answer, right or wrong, and goes stale after
    SSO_FLOW_TTL seconds."""
    flow = request.session.pop("sso_flow", None) or {}
    state = request.GET.get("state", "")
    if request.GET.get("error"):
        messages.error(request, "ورود در ویوملک انجام نشد؛ دوباره تلاش کنید.")
        return redirect(FAILED)
    if (not state or not flow.get("state") or not secrets.compare_digest(state, flow["state"])
            or not sso.flow_fresh(flow)):
        messages.error(request, "نشست ورود معتبر نیست؛ دوباره تلاش کنید.")
        return redirect(FAILED)
    try:
        profile = sso.exchange(request.GET.get("code", ""), flow.get("verifier", ""))
        user, member = sso.link_profile(profile)
    except sso.SSOError:
        messages.error(request, "ارتباط با ویوملک برقرار نشد؛ دوباره تلاش کنید.")
        return redirect(FAILED)
    shared = {"sid": profile.get("sid", ""), "expires": profile.get("session_expires_at", "")}
    if member and not settings.VUMELK["SSO_REQUIRE_OTP"]:
        return _finish_login(request, user, **shared)
    request.session["sso_shared"] = shared
    return _start_otp(request, user)


def _finish_login(request, user, sid="", expires=""):
    nxt = request.session.get("next", "/")
    old_key = request.session.session_key
    if request.user.is_authenticated and request.user.pk != user.pk:
        # signed in on Vumelk as someone else: this browser follows
        DeviceSession.objects.filter(session_key=old_key).delete()
        logout(request)
    # login() gives the session a new key, so an id planted before sign-in is worthless after it
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session["otp_ok"] = True
    request.session["auth_at"] = time.time()
    if sid:
        request.session["vm_sid"], request.session["vm_checked"] = sid, time.time()
    ends = parse_datetime(expires) if expires else None
    if ends and ends.tzinfo:
        request.session.set_expiry(ends)  # never outlives the shared session
    request.session.save()
    if old_key and old_key != request.session.session_key:
        DeviceSession.objects.filter(session_key=old_key).delete()
    DeviceSession.objects.update_or_create(
        session_key=request.session.session_key,
        defaults={"user": user, "device": _device_name(request), "ip": client_ip(request),
                  "vumelk_sid": sid},
    )
    resp = redirect(_safe_next(request, nxt))
    resp.delete_cookie(REAUTH_COOKIE)
    return resp


def otp_view(request):
    uid = request.session.get("otp_user")
    user = User.objects.filter(pk=uid).first() if uid else None
    if not user:
        return redirect("accounts:login")
    err = ""
    if request.method == "POST":
        if "resend" in request.POST:
            otp = OTPCode.issue(user)
            if otp:
                gateway().send_otp(user.mobile, otp.code)
                messages.success(request, "کد دوباره ارسال شد")
            else:
                messages.error(request, f"برای ارسال دوباره {OTPCode.wait_seconds(user)} ثانیه صبر کنید")
            return redirect("accounts:otp")
        code = to_en(request.POST.get("code", "")).strip()
        ok, err = OTPCode.verify(user, code)
        if ok:
            return _finish_login(request, user, **request.session.pop("sso_shared", {}))
    return render(request, "accounts/login.html", {
        "step": "code", "masked": mask(user.mobile or ""), "err": err, "demo_code": settings.DEMO_OTP if settings.DEMO_TOOLS else "",
    })


@require_POST
def logout_view(request):
    """Signing out of the CRM signs out of Vumelk too. The form is a POST with
    the CSRF token; the CRM then closes the shared session server to server,
    and Vumelk tells its other sessions. If Vumelk cannot be reached, this
    browser is marked so the next sign-in shows Vumelk's sign-in page."""
    key, sid = request.session.session_key, request.session.get("vm_sid")
    DeviceSession.objects.filter(session_key=key).delete()
    logout(request)
    if MOCK():
        return redirect("accounts:login")
    if settings.LOCAL_SIGN_IN:
        return redirect("/accounts/signed-out/")
    resp = redirect("/accounts/signed-out/")
    if sid and not sso.revoke(sid):
        resp.set_cookie(REAUTH_COOKIE, "1", max_age=settings.CRM_SESSION_ABSOLUTE, secure=not settings.DEBUG,
                        httponly=True, samesite="Lax")
    return resp


def devices(request):
    if not request.user.is_authenticated:
        return redirect("accounts:login")
    if request.method == "POST":
        cur = request.session.session_key
        qs = DeviceSession.objects.filter(user=request.user).exclude(session_key=cur)
        if request.POST.get("id"):
            qs = qs.filter(id=request.POST["id"])
        Session.objects.filter(session_key__in=list(qs.values_list("session_key", flat=True))).delete()
        qs.delete()
        messages.success(request, "خروج از دستگاه انجام شد" if request.POST.get("id") else "خروج از همه دستگاه‌های دیگر انجام شد")
        return redirect("crm:devices")
    rows = DeviceSession.objects.filter(user=request.user)
    return render(request, "accounts/devices.html", {"rows": rows, "current": request.session.session_key})


def state_view(request, kind):
    texts = {
        "expired": ("نشست منقضی شد", "برای ادامه دوباره با حساب ویوملک وارد شوید."),
        "detached": ("حساب شما از این آژانس جدا شده است",
                     "دسترسی شما به CRM این آژانس قطع شده است. اگر فکر می‌کنید اشتباه است، با مدیر آژانس تماس بگیرید."),
        "signed_out": ("از حساب خود خارج شدید", "از CRM خارج شدید. برای ادامه دوباره وارد شوید." if settings.LOCAL_SIGN_IN
                       else "از CRM و ویوملک خارج شدید. برای ادامه دوباره وارد شوید."),
        "suspended": ("آژانس در ویوملک معلق است",
                      "تا رفع تعلیق آژانس در ویوملک، CRM در دسترس نیست. اطلاعات آژانس محفوظ است."),
    }
    title, msg = texts[kind]
    if kind in ("detached", "suspended") and request.user.is_authenticated:
        logout(request)
    return render(request, "accounts/state.html", {"title": title, "msg": msg, "kind": kind, "local": settings.LOCAL_SIGN_IN})


@require_POST
def demo_switch(request):
    """Developer tool (mock mode with DEBUG on): switch to another member of the agency to compare roles."""
    if not settings.DEMO_TOOLS or not request.user.is_authenticated:
        return HttpResponseBadRequest()
    me = Member.objects.filter(user=request.user, pk=request.session.get("member_id")).first()
    target = Member.objects.filter(pk=request.POST.get("member"), agency_id=me.agency_id if me else None) \
        .select_related("user").first()
    if not target or not target.user:
        return redirect("/")
    nxt = request.POST.get("next") or "/"
    logout(request)
    login(request, target.user, backend="django.contrib.auth.backends.ModelBackend")
    request.session["otp_ok"] = True
    request.session["member_id"] = target.id
    request.session.save()
    DeviceSession.objects.update_or_create(session_key=request.session.session_key,
                                           defaults={"user": target.user, "device": _device_name(request)})
    messages.success(request, f"نقش: {target.get_role_display()} · {target.name}")
    return redirect(_safe_next(request, nxt))
