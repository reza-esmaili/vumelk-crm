"""The file form's bridge to Neshan.

The browser never sees the service key: it asks these two endpoints, which
are open only to signed-in members who may register files, limited per member
and cached, and which answer with just what the form needs.

GET /geo/reverse/?lat=&lng=          address and CRM location ids of a point
GET /geo/locate/?prov=&city=&dist=&hood=   where to centre the map
GET /geo/shape/?prov=&city=&dist=&hood=    outline of the chosen place

Outlines come from the CRM's own tables and hold nothing about any file, so
/geo/shape/ is open to every member and the browser may keep the answer.
"""
import time

from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from apps.crm import fa as F
from apps.crm.models import City, District, Neighborhood, Province
from apps.crm.services import access, boundaries, places
from apps.integrations import neshan

PER_MINUTE = 60
LOCATE_TTL = 30 * 24 * 3600
SHAPE_TTL = 24 * 3600
ZOOM = {"prov": 8, "city": 11, "dist": 13, "hood": 15}


def _guard(request):
    """Returns an error response, or None when the request may go on."""
    me = request.member
    if not access.can_create_property(me):
        raise PermissionDenied("geo")
    key = f"geo:{me.pk}:{int(time.time() // 60)}"
    cache.add(key, 0, 120)
    if cache.incr(key) > PER_MINUTE:
        return JsonResponse({"ok": False, "error": "درخواست‌ها زیاد است؛ یک دقیقه دیگر امتحان کنید"}, status=429)
    return None


def match_place(r):
    """The CRM's ids for a Neshan address, plus the names to show. Nothing is
    stored here: a click is not yet a decision. The file's save does that."""
    prov, city, outside = places.find_city(r)
    dist, hood = (None, None) if outside else places.read(r, city)
    return {"prov": prov.pk if prov else None, "city": city.pk if city else None, "dist": dist.pk if dist else None,
            "hood": hood.pk if hood else None, "outside": outside,
            "zone_name": "" if outside else (dist.name if dist else places.zone_name(r["municipality_zone"])),
            "hood_name": "" if outside else (hood.name if hood else r["neighbourhood"]),
            "missing": [] if city else [f"شهر «{r['city'] or r['county']}»"]}


def _float(v):
    try:
        return float(F.to_en(v))
    except (TypeError, ValueError):
        return None


@require_GET
@never_cache
def reverse(request):
    stop = _guard(request)
    if stop:
        return stop
    lat, lng = _float(request.GET.get("lat")), _float(request.GET.get("lng"))
    if lat is None or lng is None or not neshan.in_iran(lat, lng):
        return JsonResponse({"ok": False, "error": "نقطه انتخاب‌شده داخل ایران نیست"}, status=400)
    try:
        r = places.lookup(lat, lng)
    except neshan.NeshanError as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=502)
    return JsonResponse({"ok": True, "address": r["formatted_address"], **match_place(r)})


def _ids(values):
    return [n for n in (F.parse_int(v) for v in values) if n]


@require_GET
def shape(request):
    g = request.GET
    if g.get("level") == "country":
        rows = boundaries.country()
        resp = JsonResponse({"ok": True, "bounds": [24.8, 44.0, 39.8, 63.4], "shapes": rows, "parts": []})
        resp["Cache-Control"] = f"private, max-age={SHAPE_TTL}"
        return resp
    prov = Province.objects.filter(pk=F.parse_int(g.get("prov"))).first()
    city = City.objects.filter(pk=F.parse_int(g.get("city"))).first()
    chosen, parts = boundaries.for_selection(prov, city, _ids(g.getlist("dist")), _ids(g.getlist("hood")))
    resp = JsonResponse({"ok": True, **boundaries.payload(chosen, parts)})
    resp["Cache-Control"] = f"private, max-age={SHAPE_TTL}"
    return resp


@require_GET
@never_cache
def locate(request):
    stop = _guard(request)
    if stop:
        return stop
    g = request.GET
    hood = Neighborhood.objects.select_related("district", "city__province").filter(pk=F.parse_int(g.get("hood"))).first()
    dist = (hood.district if hood else None) or District.objects.select_related("city__province").filter(pk=F.parse_int(g.get("dist"))).first()
    city = hood.city if hood else (dist.city if dist else City.objects.select_related("province").filter(pk=F.parse_int(g.get("city"))).first())
    prov = city.province if city else Province.objects.filter(pk=F.parse_int(g.get("prov"))).first()
    if not prov:
        return JsonResponse({"ok": False, "error": "استان را انتخاب کنید"}, status=400)
    level, target = next((lv, x) for lv, x in (("hood", hood), ("dist", dist), ("city", city), ("prov", prov)) if x)
    if level in ("city", "prov") and target.lat:
        return JsonResponse({"ok": True, "lat": target.lat, "lng": target.lng, "zoom": ZOOM[level]})
    key = f"geo:loc:{level}:{target.pk}"
    point = cache.get(key)
    if point is None:
        parts = [x.name for x in (prov, city, dist, hood) if x]
        try:
            point = neshan.geocode(" ".join(parts), prov.name, city.name if city else "")
        except neshan.NeshanError as e:
            return JsonResponse({"ok": False, "error": str(e)}, status=502)
        if not point:
            return JsonResponse({"ok": False, "error": "این محدوده روی نقشه پیدا نشد"}, status=404)
        cache.set(key, point, LOCATE_TTL)
        if level == "city":
            target.lat, target.lng = point
            target.save(update_fields=["lat", "lng"])
    return JsonResponse({"ok": True, "lat": point[0], "lng": point[1], "zoom": ZOOM[level]})
