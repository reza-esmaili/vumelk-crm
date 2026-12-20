"""Paying from the manager's Vumelk wallet (server to server).

The Vumelk side checks that `sid` is an open shared sign-in session of that
same user, so the CRM token alone can never spend anyone's money. Every debit
carries an idempotency key: sending it twice charges once, and a lost answer
is looked up by the same key. The contract for the Vumelk team is in
the Vumelk integration contract (wallet endpoints).
"""
import requests
from django.conf import settings


class WalletError(Exception):
    pass


class Insufficient(WalletError):
    pass


class NotFound(WalletError):
    """Vumelk answered 404: no such debit (or no such user)."""


class Unknown(WalletError):
    """We do not know whether the debit happened (timeout); look it up by key later."""


def factor():
    return settings.VUMELK["AMOUNT_FACTOR"]


class LiveWallet:
    def __init__(self):
        self.conf = settings.VUMELK

    def _req(self, method, name, json=None, params=None, **kw):
        url = self.conf["API_BASE"].rstrip("/") + self.conf["PATHS"][name].format(**kw)
        h = {"Accept": "application/json", "Authorization": f"Bearer {self.conf['API_TOKEN']}"}
        if json and json.get("idempotencyKey"):
            h["Idempotency-Key"] = json["idempotencyKey"]
        try:
            r = requests.request(method, url, json=json, params=params, headers=h, timeout=self.conf["TIMEOUT"])
        except requests.Timeout as e:
            raise Unknown("پاسخ ویوملک نرسید") from e
        except requests.RequestException as e:
            raise WalletError("ارتباط با ویوملک برقرار نشد") from e
        try:
            js = r.json()
        except ValueError:
            js = {}
        data = js.get("data", js) if isinstance(js, dict) else {}
        if r.status_code == 402 or (isinstance(data, dict) and data.get("code") == "insufficient_balance"):
            raise Insufficient("موجودی کیف پول ویوملک کافی نیست.")
        if r.status_code == 404:
            raise NotFound(f"ویوملک موردی پیدا نکرد ({r.status_code})")
        if r.status_code >= 500:
            raise Unknown(f"خطای {r.status_code} در ویوملک")
        if r.status_code >= 400:
            msg = (js.get("message") if isinstance(js, dict) else "") or f"ویوملک درخواست را نپذیرفت ({r.status_code})"
            raise WalletError(msg)
        return data

    def balance(self, user_ref, sid):
        d = self._req("GET", "wallet_balance", params={"userId": user_ref, "sid": sid})
        return int(d.get("balance") or 0) // factor()

    def debit(self, user_ref, sid, amount, key, description, reference):
        d = self._req("POST", "wallet_debit", json={
            "userId": user_ref, "sid": sid, "amount": int(amount) * factor(), "idempotencyKey": key,
            "description": description, "reference": reference})
        return {"id": str(d.get("id") or ""), "balance": int(d.get("balance") or 0) // factor()}

    def find(self, key):
        """The debit made with this key, or None."""
        try:
            d = self._req("GET", "wallet_debit_by_key", key=key)
        except NotFound:
            return None
        return {"id": str(d.get("id") or ""), "status": d.get("status")} if d.get("id") else None

    def refund(self, debit_id, key):
        return self._req("POST", "wallet_refund", json={"idempotencyKey": key}, debit_id=debit_id)


_MOCK_BALANCE = {}


class MockWallet:
    START = 50_000_000

    def balance(self, user_ref, sid):
        return _MOCK_BALANCE.setdefault(str(user_ref), self.START)

    def debit(self, user_ref, sid, amount, key, description, reference):
        bal = self.balance(user_ref, sid)
        if bal < amount:
            raise Insufficient("موجودی کیف پول ویوملک کافی نیست.")
        _MOCK_BALANCE[str(user_ref)] = bal - amount
        return {"id": f"mock-{key}", "balance": bal - amount}

    def find(self, key):
        return None

    def refund(self, debit_id, key):
        return {}


def wallet():
    return MockWallet() if settings.VUMELK["MODE"] == "mock" else LiveWallet()
