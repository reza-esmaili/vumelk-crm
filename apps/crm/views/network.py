"""«شبکه همکاران»: files open to consultants of other agencies.

The rules on what crosses between agencies are in services/network.py. Views
here hand templates cards and never a Property of another agency. Lists are
paged and every member is limited, so the network cannot be copied wholesale.
"""
import time
from urllib.parse import urlencode

from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.crm import fa as F
from apps.crm.services import access, network, places
from apps.crm.views.base import toast
from apps.crm.views.properties import PRICE_OPTS, RANGES, _ids, _neshan_map, loc_chips, loc_filter, location_tree

PER_PAGE = 24
LIST_PER_MINUTE = 60
VIEWS_PER_MINUTE = 40
VIEWS_PER_DAY = 500
SLOW = "درخواست‌ها زیاد است؛ کمی بعد دوباره امتحان کنید"
DEALS = [("all", "همه"), ("sale", "فروش"), ("rent", "اجاره")]


def _over(member, name, limit, seconds):
    key = f"net:{name}:{member.pk}:{int(time.time() // seconds)}"
    cache.add(key, 0, seconds * 2)
    return cache.incr(key) > limit


def _too_fast(member, name, per_minute):
    if _over(member, name, per_minute, 60) or (name == "view" and _over(member, "day", VIEWS_PER_DAY, 86400)):
        return HttpResponse(SLOW, status=429, content_type="text/plain; charset=utf-8", headers={"Retry-After": "60"})
    return None


def _enter(request):
    """The member, if allowed in; a redirect to the terms if the agency has not joined."""
    me = request.member
    access.require(me, "network")
    return me, None if network.is_member(me.agency) else redirect("/network/join/")


def _filter(request, qs):
    g = request.GET
    f = {"prov": g.get("prov", ""), "city": g.get("city", ""), "dist": _ids(request, "dist"), "hood": _ids(request, "hood"),
         "deal": g.get("deal", "all"), "price": g.get("price", "all")}
    if f["hood"]:
        qs = qs.filter(neighborhood_id__in=f["hood"])
    elif f["dist"]:
        qs = qs.filter(district_id__in=f["dist"])
    elif f["city"].isdigit():
        qs = qs.filter(city_id=f["city"])
    elif f["prov"].isdigit():
        qs = qs.filter(city__province_id=f["prov"])
    if f["deal"] in ("sale", "rent"):
        qs = qs.filter(deal=f["deal"])
    if f["price"] in dict(PRICE_OPTS) and f["price"] in RANGES:
        lo, hi = RANGES[f["price"]]
        sale, rent = Q(deal="sale", price__gte=lo), Q(deal="rent", deposit__gte=lo)
        if hi:
            sale, rent = sale & Q(price__lt=hi), rent & Q(deposit__lt=hi)
        qs = qs.filter(sale | rent)
    return qs, f


@require_GET
def page(request):
    me, stop = _enter(request)
    if stop:
        return stop
    slow = _too_fast(me, "list", LIST_PER_MINUTE)
    if slow:
        return slow
    base = network.listings()
    qs, f = _filter(request, base)
    view = "map" if request.GET.get("view") == "map" else "list"
    counts = {}
    for nid in base.values_list("neighborhood_id", flat=True):
        counts[nid] = counts.get(nid, 0) + 1
    loc = loc_filter(f, counts)
    loc["chips"] = loc_chips(request, loc)
    pages = Paginator(qs, PER_PAGE)
    shown = pages.get_page(request.GET.get("page"))
    neshan_map = _neshan_map() if view == "map" else None
    picked = [("prov", loc["prov"].pk if loc["prov"] else None), ("city", loc["city"].pk if loc["city"] else None)]
    picked += [("dist", x) for x in f["dist"]] + [("hood", x) for x in f["hood"]]
    return render(request, "crm/network.html", {
        "cards": [network.card(p, me) for p in shown], "shown": shown, "total": pages.count, "view": view, "f": f, "loc": loc,
        "loc_clear": "?" + urlencode({"view": view, "deal": f["deal"], "price": f["price"]}), "loc_tree": location_tree(),
        "deals": DEALS, "prices": PRICE_OPTS, "neshan": neshan_map, "pins": network.pins(qs, me) if neshan_map else [],
        "shape_query": urlencode([(k, v) for k, v in picked if v]), "pending": network.pending_count(me),
    })


@require_GET
def detail(request, pk):
    me, stop = _enter(request)
    if stop:
        return stop
    slow = _too_fast(me, "view", VIEWS_PER_MINUTE)
    if slow:
        return slow
    p = get_object_or_404(network.listings(), pk=pk)
    if p.agency_id == me.agency_id:
        return redirect(f"/files/{p.pk}/")
    c = network.card(p, me)
    can_ask = network.can_request(me)
    demands = network.demands_for(me, p) if can_ask else []
    wanted = F.parse_int(request.GET.get("demand"))
    neshan_map = _neshan_map()
    point = places.center(p, [1]) if neshan_map else None
    return render(request, "crm/network_detail.html", {
        "c": c, "gallery": c["photos"][:5], "more_photos": max(len(c["photos"]) - 5, 0), "photos": c["photos"], "photo_urls": c["photos"],
        "facts": [("ruler", "متراژ", f"{F.fa(c['size'])} متر"), ("bed", "خواب", F.fa(c["rooms"])), ("home", "نوع ملک", c["kind"])],
        "demands": demands, "wanted": wanted if any(d["id"] == wanted for d in demands) else None, "can_ask": can_ask,
        "sent": network.outgoing(me).filter(property_id=p.pk).order_by("-created_at"), "neshan": neshan_map if point else None,
        "spot": {"lat": point[0], "lng": point[1], "query": urlencode([("hood", p.neighborhood_id)] if p.neighborhood_id else [("city", p.city_id)])} if point else None,
    })


@require_POST
def ask(request, pk):
    me, stop = _enter(request)
    if stop:
        return stop
    p = get_object_or_404(network.listings(), pk=pk)
    demand = get_object_or_404(access.demands(me).filter(status="active"), pk=F.parse_int(request.POST.get("demand")))
    try:
        req, created = network.ask(me, p, demand, request.POST.get("note", "").strip())
    except network.NetworkError as e:
        toast(request, str(e), "err")
        return redirect(f"/network/{p.pk}/")
    toast(request, f"درخواست همکاری برای {p.agent.name} فرستاده شد" if created else f"درخواست قبلاً فرستاده شده است · {req.get_status_display()}")
    return redirect("/network/requests/")


@require_GET
def requests_page(request):
    me, stop = _enter(request)
    if stop:
        return stop
    return render(request, "crm/network_requests.html", {"incoming": network.incoming(me), "outgoing": network.outgoing(me)})


@require_POST
def answer(request, pk):
    me, stop = _enter(request)
    if stop:
        return stop
    accept = bool(request.POST.get("accept"))
    try:
        req = network.answer(me, pk, accept, request.POST.get("commission", "").strip())
    except network.NetworkError as e:
        toast(request, str(e), "err")
        return redirect("/network/requests/")
    toast(request, f"همکاری پذیرفته شد · پرونده {F.fa(req.case.code)} با مسئولیت صاحب فایل باز شد" if accept else "درخواست رد شد")
    return redirect("/network/requests/")


@require_POST
def cancel(request, pk):
    me, stop = _enter(request)
    if stop:
        return stop
    try:
        network.cancel(me, pk)
        toast(request, "درخواست لغو شد")
    except network.NetworkError as e:
        toast(request, str(e), "err")
    return redirect("/network/requests/")


@require_http_methods(["GET", "POST"])
def join(request):
    me = request.member
    access.require(me, "network")
    member = network.is_member(me.agency)
    if request.method == "POST":
        if not me.is_manager:
            raise PermissionDenied("manager")
        if not request.POST.get("accept"):
            toast(request, "برای عضویت باید قوانین را بپذیرید", "err")
            return redirect("/network/join/")
        network.join(me)
        toast(request, "آژانس شما عضو شبکه همکاران شد")
        return redirect("/network/")
    return render(request, "crm/network_join.html", {"terms": network.TERMS, "member": member, "version": network.TERMS_VERSION})


@require_POST
def leave(request):
    network.leave(request.member)
    toast(request, "از شبکه همکاران خارج شدید · فایل‌های آژانس از شبکه برداشته شد")
    return redirect("/network/join/")
