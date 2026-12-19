"""Client for the Neshan map platform (https://platform.neshan.org/docs/).

Neshan issues two kinds of key:

- the service key calls the web services (reverse geocoding, geocoding). It
  stays on the server: the browser talks to /geo/… in the CRM and only the
  fields the form needs come back;
- the map key loads the map in the browser, so by its nature it reaches
  signed-in users of the page. Restrict it to the CRM's domain in the Neshan
  panel.

Both are stored encrypted (NeshanConfig). The key travels in a header, never
in a URL, and is never logged.
"""
import json
import logging

import requests
from django.views.decorators.debug import sensitive_variables

from apps.integrations.models import NeshanConfig
from apps.integrations.vault import VaultError

log = logging.getLogger("apps.neshan")

REVERSE_URL = "https://api.neshan.org/v5/reverse"
GEOCODE_URL = "https://api.neshan.org/geocoding/v1"
REGION_URL = "https://api.neshan.org/v2/region"
TIMEOUT = (3, 6)  # connect, read
REGION_TIMEOUT = (5, 60)  # the outlines of all provinces are a few megabytes
# The map only makes sense inside Iran; anything else is a bad request.
IRAN = {"lat": (24.0, 40.5), "lng": (43.5, 64.0)}
MESSAGES = {
    470: "مختصات انتخاب‌شده معتبر نیست",
    480: "کلید سرویس نشان معتبر نیست؛ مدیر سامانه باید آن را بررسی کند",
    481: "سهمیه سرویس نشان تمام شده است",
    482: "تعداد درخواست‌ها به نشان زیاد است؛ کمی بعد دوباره امتحان کنید",
    483: "نوع کلید نشان با این سرویس همخوانی ندارد؛ مدیر سامانه باید «کلید سرویس» را بررسی کند",
    484: "این کلید نشان برای این سرور مجاز نشده است",
    485: "این سرویس برای کلید نشان فعال نشده است",
}


class NeshanError(Exception):
    """The message is safe to show to the user."""


def in_iran(lat, lng):
    return IRAN["lat"][0] <= lat <= IRAN["lat"][1] and IRAN["lng"][0] <= lng <= IRAN["lng"][1]


@sensitive_variables("key")
def _get(url, params=None, timeout=TIMEOUT, shape=dict):
    try:
        key = NeshanConfig.load().service_key
    except VaultError as e:
        log.error("neshan key: %s", e)
        raise NeshanError("کلید نشان قابل خواندن نیست؛ مدیر سامانه باید آن را دوباره ثبت کند") from e
    if not key:
        raise NeshanError("سرویس نشان هنوز تنظیم نشده است")
    try:
        r = requests.get(url, params=params, headers={"Api-Key": key, "Accept": "application/json"},
                         timeout=timeout, allow_redirects=False)
    except requests.RequestException as e:
        log.warning("neshan request failed: %s", type(e).__name__)
        raise NeshanError("ارتباط با سرویس نشان برقرار نشد") from e
    if r.status_code != 200:
        log.warning("neshan answered %s", r.status_code)
        raise NeshanError(MESSAGES.get(r.status_code, "سرویس نشان پاسخ نداد؛ دوباره امتحان کنید"))
    try:
        data = r.json()
    except ValueError as e:
        raise NeshanError("پاسخ سرویس نشان قابل خواندن نیست") from e
    if not isinstance(data, shape):
        raise NeshanError("پاسخ سرویس نشان قابل خواندن نیست")
    return data


def _text(data, key):
    v = data.get(key)
    return v.strip()[:300] if isinstance(v, str) else ""


def reverse(lat, lng):
    """The address of a point, reduced to the fields the CRM uses."""
    d = _get(REVERSE_URL, {"lat": f"{lat:.6f}", "lng": f"{lng:.6f}"})
    if d.get("status") != "OK":
        raise NeshanError("برای این نقطه آدرسی پیدا نشد")
    return {k: _text(d, k) for k in ("formatted_address", "state", "city", "neighbourhood", "municipality_zone",
                                     "village", "county")}


def province_shapes():
    """Every province as {id, name, geometry}; the geometry is WKT, longitude first."""
    return _get(f"{REGION_URL}/provinces/geometry", timeout=REGION_TIMEOUT, shape=list)


def city_shapes(province_id):
    return _get(f"{REGION_URL}/provinces/{int(province_id)}/cities/geometry", timeout=REGION_TIMEOUT, shape=list)


def geocode(address, province="", city=""):
    """The first location found for a text address, as (lat, lng), or None."""
    query = {"address": address}
    if province:
        query["province"] = province
    if city:
        query["city"] = city
    d = _get(GEOCODE_URL, {"json": json.dumps(query, ensure_ascii=False)})
    items = d.get("items")
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        return None
    loc = items[0].get("location") or {}
    try:
        lat, lng = float(loc["latitude"]), float(loc["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    return (lat, lng) if in_iran(lat, lng) else None
