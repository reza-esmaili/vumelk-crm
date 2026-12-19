"""Webhooks from vumelk.ir; the full contract is docs/vumelk-integration.md.

POST /integrations/vumelk/webhook/
Headers  X-Vumelk-Timestamp: <unix seconds>
         X-Vumelk-Signature: sha256=<hex HMAC-SHA256 of "<timestamp>." + raw body, key VUMELK_WEBHOOK_SECRET>
Body     {"id": "<event id>", "event": "...", "occurredAt": "...", "agencyId": ..., "source": "site|crm|admin",
          "data": {...}}

Every delivery is stored under its id, so a retried delivery is acknowledged
without being applied twice. Events the CRM does not act on yet are stored
and acknowledged as well, to be replayed once they are supported. What each
event does is in events.py.
"""
import json
import logging

from django.conf import settings
from django.core import signing
from django.http import Http404, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.accounts.models import Agency, Member
from apps.crm.models import Property
from apps.crm.services import ads
from apps.integrations import events
from apps.integrations.models import WebhookEvent
from apps.integrations.vumelk import verify_signature

log = logging.getLogger("apps.vumelk")


@csrf_exempt
@require_POST
def webhook(request):
    if not verify_signature(request.body, request.headers.get("X-Vumelk-Signature", ""),
                            request.headers.get("X-Vumelk-Timestamp", "")):
        return HttpResponseForbidden("bad signature")
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except ValueError:
        return JsonResponse({"ok": False, "error": "invalid json"}, status=400)
    event_id, event = str(payload.get("id") or ""), str(payload.get("event") or "")
    if not event_id or not event:
        return JsonResponse({"ok": False, "error": "id and event are required"}, status=400)
    agency_ref = str(payload.get("agencyId") or "")
    if event not in events.USER_HANDLERS and not Agency.objects.filter(vumelk_agency_id=agency_ref).exists():
        return JsonResponse({"ok": False, "error": "unknown agency"}, status=404)

    ev, _ = WebhookEvent.objects.get_or_create(
        event_id=event_id, defaults={"event": event, "agency_ref": agency_ref, "payload": payload})
    if ev.processed:
        return JsonResponse({"ok": True, "duplicate": True})
    try:
        applied = events.process(ev)
    except Exception:
        log.exception("webhook %s %s failed", event, event_id)
        return JsonResponse({"ok": False, "error": "processing failed"}, status=500)
    return JsonResponse({"ok": True} if applied else {"ok": True, "stored": True})


def mock_complete(request, ad_id):
    """Stands in for the Vumelk panel page where a draft ad is paid for (mock mode only)."""
    if settings.VUMELK["MODE"] != "mock":
        raise Http404
    token = request.POST.get("t") or request.GET.get("t") or ""
    try:
        member = Member.objects.get(pk=signing.loads(token, salt="vumelk-mock", max_age=600))
    except (signing.BadSignature, Member.DoesNotExist):
        return HttpResponseForbidden("ticket expired")
    prop = get_object_or_404(Property, agency=member.agency, ad_id=ad_id)
    if request.method == "POST" and prop.ad_status == "draft":
        prop.ad_version = (prop.ad_version or 0) + 1
        ads.apply_status(prop, "pending")
        return redirect(f"/files/{prop.pk}/?tab=ad")
    return render(request, "integrations/mock_panel.html", {"p": prop, "member": member, "t": token,
                                                             "fee": 150_000 if prop.deal == "rent" else 250_000})
