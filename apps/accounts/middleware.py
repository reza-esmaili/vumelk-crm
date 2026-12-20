import time

from django.conf import settings
from django.contrib.auth import logout
from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils import timezone

from apps.accounts import sso
from apps.accounts.models import DeviceSession, Member

OPEN_PREFIXES = ("/accounts/", "/static/", "/media/", "/integrations/", "/" + settings.ADMIN_PATH, "/manifest.webmanifest", "/sw.js",
                 "/billing/callback/", "/billing/mock-pay/")


class MembershipMiddleware:
    """Attaches request.member (the user's membership in the current agency)
    and enforces the second factor and remote sign-out."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.member = None
        path = request.path
        if path.startswith(OPEN_PREFIXES):
            return self.get_response(request)
        user = request.user
        live = settings.VUMELK["MODE"] != "mock"
        if not user.is_authenticated:
            # A session cookie without a live session means it expired or was
            # ended from another device: say so instead of a bare login page.
            # With the shared sign-in there is nothing to say: the sign-in
            # page brings the user back at once if Vumelk still knows them.
            if request.COOKIES.get(settings.SESSION_COOKIE_NAME) and not live:
                return redirect("/accounts/expired/")
            return redirect(f"/accounts/login/?next={path}")
        key = request.session.session_key
        ds = DeviceSession.objects.filter(session_key=key, user=user).first() if key else None
        if ds is None:
            # Signed out from another device, or the session predates tracking.
            logout(request)
            return redirect("/accounts/expired/")
        # however active, a session lasts CRM_SESSION_ABSOLUTE from sign-in
        auth_at = request.session.setdefault("auth_at", time.time())
        if time.time() - auth_at > settings.CRM_SESSION_ABSOLUTE:
            ds.delete()
            logout(request)
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return JsonResponse({"ok": False, "error": "نشست شما به پایان رسید؛ صفحه را دوباره باز کنید."}, status=401)
            return redirect(f"/accounts/login/?next={path}")
        # /live/ is polled by open tabs in the background: it must not keep the
        # device or the Vumelk session alive on its own. A sign-out on Vumelk
        # still reaches it at once through session.revoked.
        background = path == "/live/"
        if not background and (timezone.now() - ds.last_seen).total_seconds() > 60:
            ds.last_seen = timezone.now()
            ds.save(update_fields=["last_seen"])
        sid = request.session.get("vm_sid")
        every = settings.VUMELK["SSO_RECHECK"]
        if live and sid and not background and time.time() - request.session.get("vm_checked", 0) >= every:
            open_ = sso.still_open(sid, user)
            if open_ is False:
                # signed out on Vumelk, or signed in there as someone else
                ds.delete()
                logout(request)
                if request.headers.get("x-requested-with") == "XMLHttpRequest":
                    return JsonResponse({"ok": False, "error": "از حساب ویوملک خارج شده‌اید؛ صفحه را دوباره باز کنید."}, status=401)
                return redirect(f"/accounts/login/?next={path}")
            # could not ask: try again in a minute instead of signing anyone out
            request.session["vm_checked"] = time.time() if open_ else time.time() - every + 60
        member_id = request.session.get("member_id")
        member = Member.objects.select_related("agency").filter(id=member_id, user=user).first() if member_id else None
        if member is None:
            member = Member.objects.select_related("agency").filter(user=user).order_by("-active", "id").first()
            if member:
                request.session["member_id"] = member.id
        if member is None or not member.active:
            return redirect("/accounts/detached/")
        if settings.LOCAL_SIGN_IN and user.must_change_password:
            if request.headers.get("x-requested-with") == "XMLHttpRequest":
                return JsonResponse({"ok": False, "error": "اول رمز عبور خود را عوض کنید."}, status=403)
            request.session["next"] = path
            return redirect("/accounts/password/")
        if member.agency.suspended:
            return redirect("/accounts/suspended/")
        request.member = member
        return self.get_response(request)
