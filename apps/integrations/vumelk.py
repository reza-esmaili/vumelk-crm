"""Client for the Vumelk mother platform (Laravel, vumelk.ir).

The contract with the Laravel side is docs/vumelk-integration.md; field names
here follow the platform's own (camelCase, lookup ids).

The CRM never sends private data to the platform: owner mobile, exact address,
floor price and internal notes stay in the CRM. Only the public view of a
property file becomes the ad.

Publishing is hybrid. The CRM creates the ad as a draft, then sends the user
(signed in with a one-time ticket) to the Vumelk panel, where the platform
takes care of what it owns: tariff, wallet payment and moderation. The result
comes back through webhooks, or through sync_vumelk if a webhook is lost.

VUMELK_MODE=mock keeps everything local (development and demos): the "panel"
is a small page inside the CRM that simulates payment, and the ad is approved
or rejected a few seconds later.
"""
import hashlib
import hmac
import logging
import random
import re
import time

import requests
from django.conf import settings
from django.core import signing
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.crm.fa import to_en

log = logging.getLogger("apps.vumelk")

REJECT_REASONS = ["عکس شامل شماره تماس است.", "قیمت با متراژ همخوانی ندارد.", "توضیحات حاوی لینک خارجی است."]
# contractTypeId on the platform (/contractType/list)
CONTRACT_TYPES = {"sale": 2, "rent": 1}
# estateAdsPriceTypeId «مورد نظر کاربر»: the price written in the ad is shown as is.
PRICE_TYPE_FIXED = 4
STATUSES = {"draft": "draft", "awaiting_payment": "draft", "pending": "pending", "published": "published",
            "rejected": "rejected", "inactive": "inactive", "expired": "inactive", "deleted": "deleted"}
SIGNATURE_TOLERANCE = 300  # seconds


class VumelkError(Exception):
    pass


class Offline(VumelkError):
    """The CRM runs with its own sign-in (CRM_AUTH_MODE=local) and is not linked to Vumelk yet."""

    def __init__(self, msg="اتصال به ویوملک هنوز فعال نشده است"):
        super().__init__(msg)


class NotReady(VumelkError):
    """The file cannot be sent yet; the message is shown to the user as is."""


class Conflict(VumelkError):
    """The ad was changed on the platform after our last sync (HTTP 409)."""

    def __init__(self, msg, current=None):
        super().__init__(msg)
        self.current = current or {}


def to_platform(amount):
    """CRM amounts are tomans; VUMELK_AMOUNT_FACTOR converts them to the platform's unit."""
    return None if amount is None else amount * settings.VUMELK["AMOUNT_FACTOR"]


def from_platform(amount):
    return None if amount is None else amount // settings.VUMELK["AMOUNT_FACTOR"]


def norm_name(s):
    """Loose key for matching place names: «منطقه ۲» = «منطقه 2», «سعادت‌آباد» = «سعادت آباد»."""
    s = to_en(s or "").replace("ي", "ی").replace("ك", "ک")
    return re.sub(r"[\s‌\-_]+", "", s)


def absolute(url):
    if url.startswith(("http://", "https://")):
        return url
    return settings.VUMELK["CRM_BASE_URL"].rstrip("/") + url


def member_ref(member):
    """The platform user id of a CRM member, or None before their first SSO sign-in."""
    user = member.user if member and member.user_id else None
    return int(user.vumelk_user_id) if user and (user.vumelk_user_id or "").isdigit() else None


def floor_number(text):
    """«۳ از ۵» → 3, «همکف» → 0, empty → None."""
    t = to_en(text or "")
    if "همکف" in t:
        return 0
    m = re.search(r"-?\d+", t)
    return int(m.group()) if m else None


def missing_refs(prop):
    """What has to be fixed in the CRM before a live ad can be sent."""
    out = []
    if member_ref(prop.agent) is None:
        out.append(f"مشاور فایل ({prop.agent.name}) هنوز یک‌بار با حساب ویوملک وارد CRM نشده است")
    if not prop.city or not prop.city.vumelk_id:
        out.append("شهر این فایل در فهرست ویوملک نیست؛ مدیر سامانه باید فهرست مکان‌ها را همگام کند")
    if not prop.neighborhood_id:
        out.append("این فایل محله ندارد؛ نقطه فایل را روی نقشه مشخص کنید تا محله از نشان خوانده شود")
    return out


def public_payload(prop):
    """The public view of a property file — what the ad on vumelk.ir shows.

    A neighborhood may not be on the platform yet, since both sides learn them
    from Neshan one at a time. So the names travel with the ids: the platform
    finds or registers the place by name and answers with its ids. Most
    cities have no districts; areaId and areaName are then empty.
    """
    nb = prop.neighborhood
    dist = nb.district if nb and nb.district_id else None
    city = prop.city
    sale = prop.deal == "sale"
    return {
        "externalRef": prop.code,
        "userId": member_ref(prop.agent),
        "title": prop.title,
        "description": prop.description,
        "contractTypeId": CONTRACT_TYPES[prop.deal],
        "estateTypeId": prop.estate_type,
        "usageTypeId": prop.usage_type,
        "estateAdsPriceTypeId": PRICE_TYPE_FIXED,
        "provinceId": city.province.vumelk_id if city else None,
        "cityId": city.vumelk_id if city else None,
        "areaId": dist.vumelk_id if dist else None,
        "areaName": dist.name if dist else None,
        "zoneId": nb.vumelk_id if nb else None,
        "zoneName": nb.name if nb else None,
        "latLong": f"{prop.lat:.6f},{prop.lng:.6f}" if prop.lat is not None else None,
        "earthArea": prop.size,
        "bedCount": prop.rooms,
        "floor": floor_number(prop.floor),
        "createYear": prop.year,
        "totalPrice": to_platform(prop.price) if sale else None,
        "depositPrice": None if sale else to_platform(prop.deposit or 0),
        "rentalPrice": None if sale else to_platform(prop.rent or 0),
        "exchangeable": prop.swap,
        "facilities": list(prop.features),
        "images": [absolute(p.image.url) for p in prop.photos.all()],
    }


def _num(v):
    try:
        return int(float(to_en(v))) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def ad_status(raw):
    return STATUSES.get(str(raw or "").lower(), "inactive")


def ad_to_fields(ad):
    """Maps an ad resource of the platform to property-file fields."""
    from apps.crm.models import ESTATE_TYPES, USAGE_TYPES
    sale = _num(ad.get("contractTypeId")) != CONTRACT_TYPES["rent"]
    estate, usage = _num(ad.get("estateTypeId")), _num(ad.get("usageTypeId"))
    floor = ad.get("floor")
    images = [i.get("url") if isinstance(i, dict) else i for i in ad.get("images") or []]
    return {
        "ad_id": str(ad.get("id") or ""),
        "user_ref": str(ad.get("userId") or ""),
        "agent_mobile": to_en(ad.get("userMobile") or ""),
        "status": ad_status(ad.get("status")),
        "reject_reason": ad.get("rejectReason") or "",
        "version": _num(ad.get("version")),
        "updated_at": parse_datetime(ad.get("updatedAt") or "") if ad.get("updatedAt") else None,
        "complete_path": ad.get("completePath") or "",
        "title": ad.get("title") or "",
        "description": ad.get("description") or "",
        "deal": "sale" if sale else "rent",
        "estate_type": estate if estate in dict(ESTATE_TYPES) else 1,
        "usage_type": usage if usage in dict(USAGE_TYPES) else 1,
        "zone_ref": _num(ad.get("zoneId")),
        "place": ad.get("zoneName") or ad.get("areaName") or "",
        "image": next((u for u in images if u), "") or "",
        "public_url": ad.get("publicUrl") or "",
        "size": _num(ad.get("earthArea")) or 0,
        "rooms": _num(ad.get("bedCount")) or 0,
        "floor": "" if floor in (None, "") else str(floor),
        "year": _num(ad.get("createYear")),
        "price": from_platform(_num(ad.get("totalPrice"))) if sale else None,
        "deposit": None if sale else from_platform(_num(ad.get("depositPrice"))),
        "rent": None if sale else from_platform(_num(ad.get("rentalPrice"))),
        "swap": bool(ad.get("exchangeable")),
        "features": [str(x) for x in ad.get("facilities") or []],
        "views": _num(ad.get("views")) or 0,
        "calls": _num(ad.get("calls")) or 0,
    }


VISIT_STATUSES = ("new", "answered", "confirmed", "rescheduled", "canceled", "done")


def visit_to_fields(v):
    """Maps a visit-request resource of the platform."""
    who = v.get("applicant") or {}
    status = str(v.get("status") or "new").lower()
    return {
        "id": str(v.get("id") or ""),
        "ad_ref": str(v.get("adId") or ""),
        "user_ref": str(v.get("userId") or ""),
        "name": who.get("name") or v.get("name") or "ناشناس",
        "mobile": to_en(who.get("mobile") or v.get("mobile") or "")[:11],
        "visit_at": parse_datetime(v.get("visitAt") or "") if v.get("visitAt") else None,
        "description": v.get("description") or "",
        "status": status if status in VISIT_STATUSES else "new",
        "reply_text": v.get("replyText") or "",
        "version": _num(v.get("version")),
        "created_at": parse_datetime(v.get("createdAt") or "") if v.get("createdAt") else None,
        "updated_at": parse_datetime(v.get("updatedAt") or "") if v.get("updatedAt") else None,
    }


ROLES = {"owner": "manager", "manager": "manager", "consultant": "agent", "agent": "agent", "secretary": "secretary"}


def profile_from(data):
    """Normalises the user profile returned by /integration/sso/exchange."""
    role = str(data.get("role") or "").lower()
    return {
        "id": data.get("userId") or data.get("id"),
        "mobile": data.get("mobile") or "",
        "name": data.get("name") or "",
        "agency_id": data.get("agencyId") or data.get("agency_id") or "",
        "agency_name": data.get("agencyName") or data.get("agency_name") or "",
        "is_agency_owner": bool(data.get("isAgencyOwner") or data.get("is_agency_owner") or role == "owner"),
        "role": ROLES.get(role, ""),
        # the shared session this sign-in belongs to, and when it ends
        "sid": str(data.get("sid") or ""),
        "session_expires_at": data.get("sessionExpiresAt") or "",
    }


def verify_signature(body: bytes, signature: str, timestamp: str) -> bool:
    """X-Vumelk-Signature = sha256=HMAC(secret, "<X-Vumelk-Timestamp>." + raw body)."""
    secrets_ = [s.strip() for s in settings.VUMELK["WEBHOOK_SECRET"].split(",") if s.strip()]
    if not secrets_:
        # unsigned events only on a developer's machine, never on a server
        return settings.VUMELK["MODE"] == "mock" and settings.DEBUG
    if not timestamp.isdigit() or abs(time.time() - int(timestamp)) > SIGNATURE_TOLERANCE:
        return False
    given = (signature or "").removeprefix("sha256=")
    # several keys only while the key is being changed; each is compared in constant time
    return any(hmac.compare_digest(hmac.new(s.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest(), given)
               for s in secrets_)


def _data(js):
    return js.get("data", js) if isinstance(js, dict) else {}


class LiveClient:
    def __init__(self):
        self.conf = settings.VUMELK

    def _url(self, name, **kw):
        return self.conf["API_BASE"].rstrip("/") + self.conf["PATHS"][name].format(**kw)

    def _req(self, method, name, json=None, params=None, headers=None, **kw):
        h = {"Accept": "application/json", "X-Change-Source": "crm"}
        if self.conf["API_TOKEN"]:
            h["Authorization"] = f"Bearer {self.conf['API_TOKEN']}"
        h.update(headers or {})
        try:
            r = requests.request(method, self._url(name, **kw), json=json, params=params, headers=h,
                                 timeout=self.conf["TIMEOUT"])
        except requests.RequestException as e:
            raise VumelkError(str(e)) from e
        try:
            js = r.json()
        except ValueError:
            js = {}
        if r.status_code == 409:
            raise Conflict("HTTP 409", current=_data(js))
        if r.status_code >= 400:
            raise VumelkError(f"HTTP {r.status_code}: {r.text[:200]}")
        return js

    def _check(self, prop):
        problems = missing_refs(prop)
        if problems:
            raise NotReady(" · ".join(problems))

    def list_ads(self, agency_ref, updated_since=None, page=1):
        params = {"agencyId": agency_ref, "page": page, "perPage": 100, "sort": "updatedAt"}
        if updated_since:
            params["updatedSince"] = updated_since.isoformat()
        js = self._req("GET", "ads_list", params=params)
        meta = js.get("meta") or {}
        return list(js.get("data") or []), int(meta.get("last_page") or meta.get("lastPage") or page)

    def get_ad(self, prop):
        return _data(self._req("GET", "ad_get", ad_id=prop.ad_id))

    def create_draft(self, prop, return_url, key):
        self._check(prop)
        body = {**public_payload(prop), "status": "draft", "returnUrl": return_url}
        return _data(self._req("POST", "ad_create", json=body, headers={"Idempotency-Key": key}))

    def update_ad(self, prop):
        self._check(prop)
        headers = {"If-Match": str(prop.ad_version)} if prop.ad_version else {}
        return _data(self._req("PUT", "ad_update", json=public_payload(prop), headers=headers, ad_id=prop.ad_id))

    def submit_ad(self, prop):
        return _data(self._req("POST", "ad_submit", ad_id=prop.ad_id))

    def activate_ad(self, prop, return_url):
        return _data(self._req("POST", "ad_activate", json={"returnUrl": return_url}, ad_id=prop.ad_id))

    def deactivate_ad(self, prop):
        self._req("POST", "ad_deactivate", ad_id=prop.ad_id)

    def delete_ad(self, prop):
        self._req("DELETE", "ad_delete", ad_id=prop.ad_id)

    def sso_ticket(self, member, next_path):
        """A one-time sign-in link into the Vumelk panel for this member."""
        ref = member_ref(member)
        if ref is None:
            raise NotReady("حساب شما هنوز به کاربر ویوملک متصل نشده است. یک‌بار از ویوملک خارج و دوباره وارد CRM شوید.")
        url = _data(self._req("POST", "sso_ticket", json={"userId": ref, "next": next_path})).get("url")
        if not url:
            raise VumelkError("sso ticket without url")
        return url

    def lookup(self, name, **kw):
        res = _data(self._req("GET", name, **kw))
        return res if isinstance(res, list) else []

    def list_visits(self, agency_ref, updated_since=None, page=1):
        params = {"agencyId": agency_ref, "page": page, "perPage": 100}
        if updated_since:
            params["updatedSince"] = updated_since.isoformat()
        js = self._req("GET", "visits_list", params=params)
        meta = js.get("meta") or {}
        return list(js.get("data") or []), int(meta.get("last_page") or meta.get("lastPage") or page)

    def reply_visit(self, visit, text, status, visit_at=None):
        body = {"replyText": text, "status": status}
        if visit_at:
            body["visitAt"] = visit_at.isoformat()
        return _data(self._req("POST", "visit_reply", json=body, visit_id=visit.vumelk_id))

    def members(self, agency_ref):
        res = _data(self._req("GET", "members", agency_id=agency_ref))
        return res if isinstance(res, list) else []

    def sso_exchange(self, code, verifier="", redirect_uri=""):
        body = {"code": code, "codeVerifier": verifier, "redirectUri": redirect_uri}
        return profile_from(_data(self._req("POST", "sso_exchange", json=body)))

    def sso_introspect(self, sid):
        """{"active": bool, "userId": ..., "expiresAt": ...} for a shared session.

        Read only: Vumelk does not extend the session for it (docs/vumelk-sso.md 4-5),
        otherwise an open CRM tab would keep the shared session alive for ever."""
        return _data(self._req("POST", "sso_introspect", json={"sid": sid}))

    def sso_revoke(self, sid, reason="logout"):
        """Closes a shared session; Vumelk answers 200 for one already closed."""
        self._req("POST", "sso_revoke", json={"sid": sid, "reason": reason})


class MockClient:
    """No network. The Vumelk panel is simulated by /integrations/vumelk/mock/…
    and moderation finishes a few seconds after payment."""

    def list_ads(self, agency_ref, updated_since=None, page=1):
        return [], 1

    def _resource(self, prop, status, **extra):
        return {"id": prop.ad_id, "status": status, "version": (prop.ad_version or 0) + 1,
                "views": prop.views, "calls": prop.calls, **extra}

    def get_ad(self, prop):
        if prop.ad_status != "pending" or not prop.ad_pending_since:
            return {"id": prop.ad_id, "status": prop.ad_status, "version": prop.ad_version,
                    "rejectReason": prop.reject_reason, "views": prop.views, "calls": prop.calls}
        if (timezone.now() - prop.ad_pending_since).total_seconds() < 3:
            return {"id": prop.ad_id, "status": "pending", "version": prop.ad_version}
        rnd = random.Random(f"{prop.pk}-{prop.ad_pending_since.timestamp()}")
        if rnd.random() < 0.7:
            return {"id": prop.ad_id, "status": "published", "version": prop.ad_version}
        return {"id": prop.ad_id, "status": "rejected", "rejectReason": rnd.choice(REJECT_REASONS),
                "version": prop.ad_version}

    def create_draft(self, prop, return_url, key):
        ad_id = str(1300 + random.Random(key).randint(0, 8000))
        return {"id": ad_id, "status": "draft", "version": 1, "completePath": f"/complete/{ad_id}"}

    def update_ad(self, prop):
        return self._resource(prop, prop.ad_status)

    def submit_ad(self, prop):
        return self._resource(prop, "pending")

    def activate_ad(self, prop, return_url):
        return self._resource(prop, "pending")

    def deactivate_ad(self, prop):
        pass

    def delete_ad(self, prop):
        pass

    def sso_ticket(self, member, next_path):
        return f"/integrations/vumelk/mock{next_path}?t={signing.dumps(member.pk, salt='vumelk-mock')}"

    def lookup(self, name, **kw):
        return []

    def list_visits(self, agency_ref, updated_since=None, page=1):
        return [], 1

    def reply_visit(self, visit, text, status, visit_at=None):
        return {"id": visit.vumelk_id, "status": status, "replyText": text, "version": (visit.version or 0) + 1,
                "visitAt": (visit_at or visit.visit_at).isoformat() if (visit_at or visit.visit_at) else None}

    def members(self, agency_ref):
        return []

    def sso_exchange(self, code, verifier="", redirect_uri=""):
        raise VumelkError("no sso in mock mode")

    def sso_introspect(self, sid):
        return {"active": True}

    def sso_revoke(self, sid, reason="logout"):
        pass


class OfflineClient:
    """Stands in for the platform until the CRM is linked to it: every call says so."""

    def __getattr__(self, name):
        def offline(*args, **kwargs):
            raise Offline()
        return offline


def client():
    if settings.VUMELK["MODE"] == "mock":
        return MockClient()
    return LiveClient() if settings.VUMELK_LINKED else OfflineClient()
