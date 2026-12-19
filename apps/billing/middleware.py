"""Subscription gate. Runs after MembershipMiddleware (request.member is set).

- trial, active, grace: full use; past the plan's seats a consultant or secretary is held back.
- expired: read-only for the manager (see and export, renew); others see a notice.
- none (trial disabled or used): the manager goes to the plans page.
Suspension of the agency on Vumelk is handled by membership, not here, and does
not stop the subscription clock.
"""
from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import redirect, render

from apps.billing import services

EXEMPT = ("/billing/", "/accounts/", "/static/", "/media/", "/integrations/", "/" + settings.ADMIN_PATH, "/manifest.webmanifest", "/sw.js")
SAFE = ("GET", "HEAD", "OPTIONS")


def _ajax(request):
    return request.headers.get("x-requested-with") == "XMLHttpRequest" or "application/json" in request.headers.get("accept", "")


class SubscriptionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.billing = None
        member = getattr(request, "member", None)
        if not member:
            return self.get_response(request)
        if not settings.BILLING["ENFORCE"]:
            return self.get_response(request)
        services.ensure_trial(member)
        st = request.billing = services.state(member.agency)
        if request.path.startswith(EXEMPT):
            return self.get_response(request)
        if st.usable:
            if services.seat_ok(member, st):
                return self.get_response(request)
            return self._blocked(request, "seat", st, member)
        if member.is_manager:
            if st.code == services.NONE:
                return redirect("/billing/")
            if request.method in SAFE:
                return self.get_response(request)
            msg = "اشتراک آژانس منقضی شده و CRM فقط‌خواندنی است. برای ثبت و ویرایش، اشتراک را تمدید کنید."
            if _ajax(request):
                return JsonResponse({"ok": False, "error": msg, "renew": "/billing/"}, status=402)
            from apps.crm.views.base import toast
            toast(request, msg, "err", act_url="/billing/", act_label="تمدید اشتراک")
            return redirect(request.META.get("HTTP_REFERER") or "/billing/")
        return self._blocked(request, "expired", st, member)

    def _blocked(self, request, kind, st, member):
        if _ajax(request):
            return JsonResponse({"ok": False, "error": "دسترسی شما به CRM فعلاً بسته است."}, status=402)
        return render(request, "billing/blocked.html", {"kind": kind, "st": st, "me_": member}, status=402)
