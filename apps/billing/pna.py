"""Pardakht Novin (PNA, pna.shaparak.ir): the same bank gateway Vumelk uses.

Flow, as in Vumelk's PaymentController, with the gaps closed:
1. NormalSale {CorporationPin, Amount (rial), OrderId, CallBackUrl, AdditionalData, Originator}
   → {status: 0, token}
2. The browser goes to {BASE}/mhui/home/index/{token}.
3. The bank sends the browser back to CallBackUrl with Token, OrderId and status.
   This request carries no CRM session (it comes from another site), so the
   payment is found by OrderId and the token is compared in constant time.
4. confirm {CorporationPin, Token} → status 0 (or 2: already confirmed), RRN, CardNumberMasked.
   Until confirm succeeds the money is not ours: the bank returns it on its own.
5. reverse {CorporationPin, Token} gives the money back after a confirm we cannot use
   (for example a wrong amount).
"""
import logging

import requests
from django.conf import settings

log = logging.getLogger("apps.billing")


class GatewayError(Exception):
    pass


def _pick(data, *names):
    """PNA answers in PascalCase or camelCase depending on the endpoint and version."""
    if not isinstance(data, dict):
        return None
    lower = {str(k).lower(): v for k, v in data.items()}
    for n in names:
        if n.lower() in lower and lower[n.lower()] not in (None, ""):
            return lower[n.lower()]
    return None


class PnaGateway:
    def __init__(self):
        self.conf = settings.BILLING

    def _post(self, path, body):
        url = self.conf["PNA_BASE"].rstrip("/") + path
        try:
            r = requests.post(url, json={"CorporationPin": self.conf["PNA_CORPORATION_PIN"], **body},
                              headers={"Accept": "application/json"}, timeout=self.conf["PNA_TIMEOUT"])
        except requests.RequestException as e:
            raise GatewayError(f"ارتباط با درگاه برقرار نشد ({e.__class__.__name__})") from e
        try:
            data = r.json()
        except ValueError:
            data = {}
        if not r.ok:
            raise GatewayError(f"درگاه پاسخ {r.status_code} داد")
        return data

    def sale(self, ref, amount, callback_url, mobile=""):
        body = {"Amount": int(amount), "OrderId": int(ref), "CallBackUrl": callback_url,
                "AdditionalData": "اشتراک CRM ویوملک"}
        if mobile or self.conf["PNA_ORIGINATOR"]:
            body["Originator"] = mobile or self.conf["PNA_ORIGINATOR"]
        data = self._post("/mhipg/api/Payment/NormalSale", body)
        token = _pick(data, "token")
        if str(_pick(data, "status")) != "0" or not token:
            raise GatewayError(str(_pick(data, "message") or "درگاه درخواست پرداخت را نپذیرفت"))
        return str(token), data

    def pay_url(self, token):
        return self.conf["PNA_BASE"].rstrip("/") + "/mhui/home/index/" + requests.utils.quote(token, safe="")

    def confirm(self, token):
        """{"ok", "rrn", "card", "amount", "raw"}; raises GatewayError when the bank cannot be asked."""
        data = self._post("/mhipg/api/Payment/confirm", {"Token": token})
        status = str(_pick(data, "status"))
        rrn = str(_pick(data, "RRN", "rrn") or "")
        amount = _pick(data, "Amount", "amount")
        return {"ok": status in ("0", "2") and rrn not in ("", "0"), "status": status, "rrn": rrn,
                "card": str(_pick(data, "CardNumberMasked", "cardNumberMasked") or ""),
                "amount": int(amount) if str(amount or "").isdigit() else None, "raw": data}

    def reverse(self, token):
        try:
            data = self._post("/mhipg/api/Payment/reverse", {"Token": token})
        except GatewayError as e:
            log.warning("PNA reverse failed: %s", e)
            return False
        return str(_pick(data, "status")) == "0"


class MockGateway:
    """No bank: /billing/mock-pay/<token>/ stands in for the bank page."""

    def sale(self, ref, amount, callback_url, mobile=""):
        return f"MOCK{ref}", {"status": 0}

    def pay_url(self, token):
        return f"/billing/mock-pay/{token}/"

    def confirm(self, token):
        return {"ok": True, "status": "0", "rrn": token[-10:], "card": "6037-99**-****-1234", "amount": None, "raw": {}}

    def reverse(self, token):
        return True


def gateway():
    return MockGateway() if settings.BILLING["GATEWAY_MODE"] == "mock" else PnaGateway()
