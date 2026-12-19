import json
import logging
import math
from types import SimpleNamespace
from urllib.parse import urlencode

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, prefetch_related_objects
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.models import Member, OTPCode
from apps.crm import fa as F
from apps.crm.models import (ESTATE_TYPES, FEATURES, USAGE_TYPES, Case, City, Contact, CoopRequest, Demand, District, Lead, LeadSource,
                             Neighborhood, Property,
                             PropertyDocument, PropertyPhoto, Province, VisitRequest)
from apps.crm.services import access, adimport, ads, documents, matching, network, photos, places, voice
from apps.crm.views.base import back, csv_writer, dial, find_or_create_contact, ok, fail, toast, valid_mobile
from apps.integrations import neshan
from apps.integrations.models import NeshanConfig
from apps.integrations.vault import VaultError
from apps.integrations.vumelk import NotReady, VumelkError

PRICE_OPTS = [("all", "همه قیمت‌ها"), ("lt5", "تا ۵ میلیارد"), ("5-10", "۵ تا ۱۰ میلیارد"), ("10-20", "۱۰ تا ۲۰ میلیارد"), ("gt20", "بیش از ۲۰ میلیارد")]
SIZE_OPTS = [("all", "همه متراژها"), ("lt80", "تا ۸۰ متر"), ("80-120", "۸۰ تا ۱۲۰"), ("120-160", "۱۲۰ تا ۱۶۰"), ("gt160", "بیش از ۱۶۰")]
ROOM_OPTS = [("all", "همه"), ("1", "۱+ خواب"), ("2", "۲+ خواب"), ("3", "۳+ خواب"), ("4", "۴+ خواب")]
SORT_OPTS = [("updated", "به‌روزترین"), ("new", "جدیدترین"), ("price_asc", "ارزان‌ترین"), ("price_desc", "گران‌ترین"), ("size", "بزرگ‌ترین")]
B = 1_000_000_000
RANGES = {"lt5": (0, 5 * B), "5-10": (5 * B, 10 * B), "10-20": (10 * B, 20 * B), "gt20": (20 * B, None),
          "lt80": (0, 80), "80-120": (80, 120), "120-160": (120, 160), "gt160": (160, None)}
STEPS = ["مالک", "مشخصات ملک", "موقعیت", "قیمت", "عکس و مدارک", "سطح دید"]
log = logging.getLogger(__name__)
PIN_LOOKUPS = 12  # place centres one page view may fetch from Neshan; the rest follow on the next view


def _ids(request, key):
    return [int(x) for x in request.GET.getlist(key) if x.isdigit()]


def _filter(request, qs):
    g = request.GET
    f = {k: g.get(k, "all") for k in ("deal", "price", "size", "rooms", "status", "ad", "agent")}
    f.update(prov=g.get("prov", ""), city=g.get("city", ""), dist=_ids(request, "dist"), hood=_ids(request, "hood"),
             sort=g.get("sort", "updated"), q=g.get("q", "").strip(), needs=g.get("needs", ""))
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
    if f["price"] in RANGES:
        lo, hi = RANGES[f["price"]]
        cond = Q(deal="sale", price__gte=lo) | Q(deal="rent", deposit__gte=lo)
        if hi:
            cond = (Q(deal="sale", price__gte=lo, price__lt=hi) | Q(deal="rent", deposit__gte=lo, deposit__lt=hi))
        qs = qs.filter(cond)
    if f["size"] in RANGES:
        lo, hi = RANGES[f["size"]]
        qs = qs.filter(size__gte=lo, **({"size__lt": hi} if hi else {}))
    if f["rooms"].isdigit():
        qs = qs.filter(rooms__gte=int(f["rooms"]))
    if f["status"] in dict(Property.STATUSES):
        qs = qs.filter(status=f["status"])
    if f["ad"] in dict(Property.AD_STATUSES):
        qs = qs.filter(ad_status=f["ad"])
    if f["agent"].isdigit():
        qs = qs.filter(agent_id=f["agent"])
    if f["needs"]:
        qs = qs.filter(needs_completion=True)
    if f["q"]:
        qs = qs.filter(Q(title__icontains=f["q"]) | Q(owner__first__icontains=f["q"]) | Q(owner__last__icontains=f["q"]))
    order = {"updated": "-updated_at", "new": "-created_at", "price_asc": "price", "price_desc": "-price", "size": "-size"}
    qs = qs.order_by(order.get(f["sort"], "-updated_at"))
    active = any(f[k] != "all" for k in ("deal", "price", "size", "rooms", "status", "ad", "agent")) or \
        bool(f["prov"] or f["dist"] or f["hood"] or f["needs"] or f["q"])
    return qs, f, active


def active_demand_contexts(agency):
    return [matching.DemandContext(d) for d in Demand.objects.filter(agency=agency, status="active").select_related("contact")]


def match_count(prop, ctxs, threshold=50):
    return sum(1 for c in ctxs if (m := matching.match(c, prop)) and m.score >= threshold)


def location_tree():
    return places.tree()


def loc_filter(f, counts):
    """Cascading province → city → districts (multi) → neighborhoods (multi)."""
    prov = Province.objects.filter(pk=f["prov"]).first() if f["prov"].isdigit() else None
    city = City.objects.filter(pk=f["city"], province=prov).first() if prov and f["city"].isdigit() else None
    dists, loose = places.open_regions(city) if city else ([], [])
    for d in dists:
        d.n = sum(counts.get(h.id, 0) for h in d.hoods)
        d.on = d.id in f["dist"]
    groups = [(d, d.hoods) for d in dists if d.on]
    if loose:
        groups.append((SimpleNamespace(name="سایر محله‌ها" if dists else "محله‌ها"), loose))
    for _, hs in groups:
        for h in hs:
            h.n = counts.get(h.id, 0)
            h.on = h.id in f["hood"]
    chips = [("dist", d.id, d.name) for d in dists if d.on] + [("hood", h.id, h.name) for _, hs in groups for h in hs if h.on]
    path = " › ".join(x.name for x in (prov, city) if x)
    return {"provs": Province.objects.order_by("name"), "prov": prov, "cities": prov.cities.order_by("name") if prov else [], "city": city,
            "dists": dists, "groups": groups, "chips": chips, "path": path,
            "note": places.LOCKED_NOTE if city and not dists and not loose else "",
            "dist_label": "، ".join(d.name for d in dists if d.on) or "همه مناطق",
            "hood_label": "، ".join(h.name for _, hs in groups for h in hs if h.on) or "همه محله‌ها"}


def loc_chips(request, loc):
    """The chosen districts and neighborhoods as chips that remove themselves."""
    chips = []
    for key, val, label in loc["chips"]:
        q = request.GET.copy()
        q.setlist(key, [v for v in q.getlist(key) if v != str(val)])
        if key == "dist":  # dropping a district drops its neighborhoods too
            hood_ids = {str(h.id) for d in loc["dists"] if d.id == val for h in d.hoods}
            q.setlist("hood", [v for v in q.getlist("hood") if v not in hood_ids])
        chips.append({"label": label, "url": "?" + q.urlencode()})
    return chips


def _price_line(p):
    if p.deal == "sale":
        return F.money(p.price) if p.price else "توافقی"
    if p.deposit and p.rent:
        return f"ودیعه {F.money(p.deposit)} · اجاره {F.money(p.rent)}"
    if p.deposit or p.rent:
        return f"ودیعه {F.money(p.deposit)}" if p.deposit else f"اجاره {F.money(p.rent)}"
    return "توافقی"


def _pin_price(p):
    if p.deal == "sale":
        return F.money(p.price) if p.price else "توافقی"
    return f"ودیعه {F.money(p.deposit)}" if p.deposit else (f"اجاره {F.money(p.rent)}" if p.rent else "توافقی")


def map_pins(me, items):
    """Files for the real map, with only what the pin and its card show.

    The exact point is private like the address: whoever may not see a file's
    private parts gets it rounded to about 100 metres. A file with no point
    sits near the centre of its neighborhood or city, marked as approximate
    and spread a little so files of one neighborhood do not cover each other.
    Returns (pins, how many files could not be placed)."""
    budget = [PIN_LOOKUPS]
    pins, unplaced = [], 0
    for p in items:
        approx = p.lat is None
        point = (p.lat, p.lng) if not approx else places.center(p, budget)
        if not point:
            unplaced += 1
            continue
        lat, lng = point
        if approx:
            lat += 0.0016 * math.cos(p.pk * 2.4) * (1 + p.pk % 3)
            lng += 0.0016 * math.sin(p.pk * 2.4) * (1 + p.pk % 3)
        elif not access.can_private(me, p):
            lat, lng, approx = round(lat, 3), round(lng, 3), True
        photo = next(iter(p.photos.all()), None)
        pins.append({
            "url": f"/files/{p.pk}/", "lat": round(lat, 6), "lng": round(lng, 6), "approx": approx, "deal": p.deal,
            "label": f"{p.get_estate_type_display()} · {_pin_price(p)}", "title": p.title, "code": F.fa(p.code),
            "kind": f"{p.get_estate_type_display()} · {p.get_deal_display()}", "price": _price_line(p),
            "facts": f"{F.fa(p.size)} متر · {F.fa(p.rooms)} خواب", "region": p.region, "status": p.get_status_display(),
            "tone": p.status_tone, "agent": p.agent.name, "photo": photo.image.url if photo else "",
        })
    return pins, unplaced


def files_list(request):
    me = request.member
    base = access.properties(me)
    qs, f, active = _filter(request, base)
    view = request.GET.get("view", request.session.get("files_view", "table"))
    if view in ("table", "card", "map"):
        request.session["files_view"] = view
    items = list(qs)
    ctxs = active_demand_contexts(me.agency)
    for p in items:
        p.match_n = match_count(p, ctxs)
        p.owner_masked = F.mask(p.owner.mobile) if p.owner else ""
        p.stale = (timezone.now() - p.updated_at).days > 30 and p.status in Property.OPEN_STATUSES
    counts = {}
    for nid in base.values_list("neighborhood_id", flat=True):
        counts[nid] = counts.get(nid, 0) + 1
    if request.GET.get("sync") == "err":
        items = [p for p in items if p.sync_error]
    loc = loc_filter(f, counts)
    loc["chips"] = loc_chips(request, loc)
    neshan_map = _neshan_map() if view == "map" else None
    pins, unplaced = [], 0
    picked = [("prov", loc["prov"].pk if loc["prov"] else None), ("city", loc["city"].pk if loc["city"] else None)]
    picked += [("dist", x) for x in f["dist"]] + [("hood", x) for x in f["hood"]]
    prefetch_related_objects(items, "photos")
    if neshan_map:
        pins, unplaced = map_pins(me, items)
    return render(request, "crm/files_list.html", {
        "neshan": neshan_map, "pins": pins, "unplaced": unplaced, "approx_n": sum(1 for x in pins if x["approx"]),
        "shape_query": urlencode([(k, v) for k, v in picked if v]),
        "loc_clear": "?" + urlencode({"view": view, "deal": f["deal"], "status": f["status"], "ad": f["ad"]}),
        # A place with no files is still shown on the map, with its outline.
        "place_map": bool(neshan_map and any(v for _, v in picked)),
        "items": items, "f": f, "has_filter": active, "view": view, "loc": loc,
        "o": {"deal": [("all", "همه"), ("sale", "فروش"), ("rent", "اجاره")], "price": PRICE_OPTS, "size": SIZE_OPTS,
              "rooms": ROOM_OPTS, "status": [("all", "همه وضعیت‌ها")] + Property.STATUSES,
              "ad": [("all", "همه")] + Property.AD_STATUSES, "sort": SORT_OPTS},
        "hidden_personal": Property.objects.filter(agency=me.agency, visibility="personal").exclude(agent=me).count(),
        "coop_pending": CoopRequest.objects.filter(agency=me.agency, property__agent=me, status="pending").count(),
        "agents": Member.objects.filter(agency=me.agency, active=True).exclude(role=Member.SECRETARY),
        "loc_tree": location_tree(), "loc_counts": counts,
    })


@require_POST
def export(request):
    """CSV export for roles allowed to export, after an SMS code; owner numbers stay masked."""
    me = request.member
    if not access.can_export(me):
        raise PermissionDenied("export")
    ok_, err = OTPCode.verify(request.user, F.to_en(request.POST.get("code", "")).strip(), purpose="export")
    if not ok_:
        toast(request, err, "err")
        return back(request, "/files/")
    qs, _, _ = _filter(request, access.properties(me))
    resp = HttpResponse(content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = 'attachment; filename="vumelk-files.csv"'
    resp.write("﻿")
    w = csv_writer(resp)
    w.writerow(["کد", "عنوان", "معامله", "منطقه", "متراژ", "خواب", "قیمت", "ودیعه", "اجاره", "وضعیت", "آگهی", "مالک", "موبایل مالک", "مسئول"])
    rows = list(qs)
    for p in rows:
        w.writerow([p.code, p.title, p.get_deal_display(), p.region, p.size, p.rooms, p.price or "", p.deposit or "", p.rent or "",
                    p.get_status_display(), p.get_ad_status_display(), p.owner.name if p.owner else "",
                    (p.owner.mobile[:4] + "***" + p.owner.mobile[-4:]) if p.owner else "", p.agent.name])
    access.log(me, "export", f"فایل‌های ملک · {F.fa(len(rows))} ردیف", request.POST.get("reason", ""))
    return resp


@require_POST
def send_export_otp(request):
    from apps.integrations.sms import gateway
    if not access.can_export(request.member):
        raise PermissionDenied("export")
    otp = OTPCode.issue(request.user, purpose="export")
    if not otp:
        return fail(f"برای ارسال دوباره {F.fa(OTPCode.wait_seconds(request.user, 'export'))} ثانیه صبر کنید", 429)
    gateway().send_otp(request.user.mobile or request.member.mobile, otp.code)
    from django.conf import settings
    return ok(masked=F.mask(request.member.mobile), demo=settings.DEMO_OTP if settings.DEMO_TOOLS else "")


# ── form ─────────────────────────────────────────────────────────────────
def _form_initial(p=None, lead=None):
    if not p:
        d = {"step": 0, "owner_mode": "pick", "owner": "", "oname": lead.name if lead else "",
             "omob": lead.mobile if lead else "", "deal": "sale", "etype": 1, "utype": 1, "size": "", "rooms": "", "floor": "", "year": "",
             "feats": [], "desc": "", "prov": "", "city": "", "dist": "", "hood": "", "x": "", "y": "", "address": "", "locality": "",
             "price": "", "floor_price": "", "swap": False, "pnote": "", "deposit": "", "rent": "", "vis": "agency",
             "note": "", "version": 0, "lead": lead.pk if lead else "", "agent": "", "lat": "", "lng": "",
             "src": lead.source if lead else "walkin", "src_url": "", "cover": ""}
        if lead:
            d["owner_mode"] = "new"
        return d
    nb = p.neighborhood
    return {"step": 0, "owner_mode": "pick", "owner": p.owner_id or "", "oname": "", "omob": "", "deal": p.deal,
            "etype": p.estate_type, "utype": p.usage_type,
            "size": p.size or "", "rooms": p.rooms, "floor": p.floor, "year": p.year or "", "feats": p.features,
            "desc": p.description, "prov": p.city.province_id if p.city_id else "", "city": p.city_id or "",
            "dist": p.district_id or "", "hood": nb.id if nb else "", "locality": p.locality, "x": p.x if p.x is not None else "",
            "y": p.y if p.y is not None else "", "address": p.address, "price": p.price or "", "floor_price": p.floor_price or "",
            "swap": p.swap, "pnote": p.price_note, "deposit": p.deposit or "", "rent": p.rent or "", "vis": p.visibility,
            "note": p.note, "version": p.version, "lead": "", "agent": p.agent_id, "src": p.source, "src_url": p.source_url,
            "lat": p.lat if p.lat is not None else "", "lng": p.lng if p.lng is not None else "", "cover": ""}


AD_SALT = "file-form-ad-images"


def _ad_urls(me, d, pr=None):
    """The photo links of the ad behind this form: the queued ad's, or those
    of a link read on the form itself, which travel signed so the browser
    cannot slip in links of its own."""
    pr = pr or (access.prospects(me).filter(pk=F.parse_int(d.get("prospect"))).first() if d.get("prospect") else None)
    if pr:
        return list((pr.data or {}).get("images") or [])
    try:
        urls = signing.loads(d.get("ad_images") or "", salt=AD_SALT, max_age=86400)
    except signing.BadSignature:
        return []
    return [u for u in urls if isinstance(u, str)][:adimport.MAX_IMAGES] if isinstance(urls, list) else []


def _ad_photos(me, d, request):
    """The ad's photos for the form. Those left ticked come first, in the
    order they were arranged, so a failed save keeps the choice."""
    urls = _ad_urls(me, d)
    if request.method != "POST":
        return [{"url": u, "on": True} for u in urls]
    if "fetch_ad" in request.POST:
        return [{"url": u, "on": True} for u in urls]
    picked = [u for u in request.POST.getlist("ad_photo") if u in urls]
    return [{"url": u, "on": True} for u in picked] + [{"url": u, "on": False} for u in urls if u not in picked]


def _take_ad_photos(request, p, known):
    """Copies the photos left ticked into the file. Only links the ad itself
    gave are fetched, never what the browser posts. The ad's copies vanish
    with the ad, so the file keeps its own."""
    urls = [u for u in request.POST.getlist("ad_photo") if u in known]
    taken = {}
    for url, body in zip(urls, adimport.download_images(urls)):
        if body:
            taken[url] = PropertyPhoto.objects.create(property=p, image=photos.as_file(body), order=len(taken))
    if len(taken) < len(urls):
        toast(request, f"{F.fa(len(urls) - len(taken))} عکس آگهی دریافت نشد؛ می‌توانید در ویرایش فایل اضافه کنید", "err")
    return taken


def _form_data(post):
    d = {k: post.get(k, "").strip() for k in ("owner_mode", "owner", "oname", "omob", "deal", "etype", "utype", "size", "rooms",
                                              "floor", "year", "desc",
                                              "prov", "city", "dist", "hood", "x", "y", "address", "price", "floor_price", "pnote",
                                              "deposit", "rent", "vis", "note", "version", "lead", "step", "agent", "src",
                                              "src_url", "prospect", "lat", "lng", "locality", "cover", "ad_images")}
    d["feats"] = [x for x in post.getlist("feats") if x in FEATURES]
    d["swap"] = bool(post.get("swap"))
    return d


def _point(d):
    """The (lat, lng) posted by the Neshan map, or None if there is none or it is not in Iran."""
    try:
        lat, lng = float(F.to_en(d["lat"])), float(F.to_en(d["lng"]))
    except ValueError:
        return None
    return (lat, lng) if neshan.in_iran(lat, lng) else None


def form_errors(d, member):
    """Per-step validation, the same rules as the design's file form."""
    n = F.parse_int
    e = {}
    if d["owner_mode"] == "pick":
        if not access.contacts(member).filter(pk=n(d["owner"])).exists():
            e["owner"] = (0, "مالک را انتخاب کنید")
    else:
        if not d["oname"]:
            e["oname"] = (0, "نام مالک را وارد کنید")
        if not valid_mobile(d["omob"]):
            e["omob"] = (0, "موبایل ۱۱ رقمی و با ۰۹ شروع شود")
    if n(d["etype"]) not in dict(ESTATE_TYPES):
        e["etype"] = (1, "نوع ملک را انتخاب کنید")
    if n(d["utype"]) not in dict(USAGE_TYPES):
        e["utype"] = (1, "کاربری را انتخاب کنید")
    if not 15 <= n(d["size"]) <= 5000:
        e["size"] = (1, "متراژ بین ۱۵ تا ۵۰۰۰ متر")
    if d["rooms"] == "":
        e["rooms"] = (1, "تعداد خواب را وارد کنید")
    if d["year"] and not 1300 <= n(d["year"]) <= 1410:
        e["year"] = (1, "سال ساخت شمسی، مثلاً ۱۳۹۸")
    city = City.objects.filter(pk=n(d["city"])).first()
    if not city:
        e["city"] = (2, "استان و شهر را انتخاب کنید")
    else:
        why = places.check(city, District.objects.filter(pk=n(d["dist"])).first(), Neighborhood.objects.filter(pk=n(d["hood"])).first())
        if why:
            e["hood"] = (2, why)
    if d["lat"] or d["lng"]:
        if _point(d) is None:
            e["map"] = (2, "نقطه انتخاب‌شده معتبر نیست")
    elif d["x"] == "" or d["y"] == "":
        e["map"] = (2, "نقطه ملک را روی نقشه انتخاب کنید")
    if len(d["address"]) < 8:
        e["address"] = (2, "آدرس دقیق را کامل‌تر بنویسید")
    if d["deal"] == "sale":
        if n(d["price"]) < 1e8:
            e["price"] = (3, "قیمت اعلامی را به تومان وارد کنید")
        if d["floor_price"] and n(d["floor_price"]) > n(d["price"]):
            e["floor_price"] = (3, "کف قیمت نباید از قیمت اعلامی بیشتر باشد")
    elif n(d["deposit"]) < 1e6 and n(d["rent"]) < 1e5:
        e["deposit"] = (3, "ودیعه یا اجاره را وارد کنید")
    if d["src_url"] and not d["src_url"].startswith(("http://", "https://")):
        e["src_url"] = (0, "لینک آگهی باید با https:// شروع شود")
    if d["vis"] == "personal" and member.is_secretary:
        e["vis"] = (5, "فایل شخصی فقط برای مشاور و مدیر است")
    if d["vis"] not in dict(Property.VISIBILITY):
        e["vis"] = (5, "سطح دید را انتخاب کنید")
    if d["vis"] == "network" and not network.is_member(member.agency):
        e["vis"] = (5, "برای این سطح دید، مدیر آژانس باید قوانین شبکه همکاران را بپذیرد")
    return e


DIFF_FIELDS = [("estate_type", "نوع ملک"), ("usage_type", "کاربری"), ("price", "قیمت"), ("deposit", "ودیعه"), ("rent", "اجاره"), ("size", "متراژ"), ("rooms", "خواب"),
               ("address", "آدرس"), ("visibility", "سطح دید"), ("description", "توضیحات"), ("status", "وضعیت")]


def _apply(p, d, member):
    n = F.parse_int
    city = City.objects.get(pk=n(d["city"]))
    hood = Neighborhood.objects.filter(pk=n(d["hood"])).first()
    dist = District.objects.filter(pk=n(d["dist"])).first()
    point = _point(d) or (None, None)
    # District and neighborhood may be locked in the form; they stay as long as the place does.
    if hood or dist or p.city_id != city.pk or point != (p.lat, p.lng):
        p.neighborhood, p.district = hood, dist or (hood.district if hood else None)
    p.city, p.locality = city, d["locality"][:120]
    sale = d["deal"] == "sale"
    p.deal, p.size, p.rooms = d["deal"], n(d["size"]), n(d["rooms"])
    p.estate_type, p.usage_type = n(d["etype"]), n(d["utype"])
    p.floor, p.year, p.features, p.description = d["floor"], n(d["year"]) or None, d["feats"], d["desc"]
    p.lat, p.lng = point
    p.x = float(d["x"]) if d["x"] != "" else None
    p.y = float(d["y"]) if d["y"] != "" else None
    p.address = d["address"]
    p.price = n(d["price"]) if sale else None
    p.floor_price = (n(d["floor_price"]) or n(d["price"])) if sale else None
    p.deposit = n(d["deposit"]) if not sale else None
    p.rent = n(d["rent"]) if not sale else None
    p.swap, p.price_note, p.visibility, p.note = d["swap"], d["pnote"], d["vis"], d["note"]
    p.source, p.source_url = d["src"][:30], d["src_url"][:500]
    p.title = p.build_title()


def _neshan_map():
    """What the page needs to load the real map; None falls back to the schematic one."""
    try:
        key = NeshanConfig.load().map_key
    except VaultError:
        return None
    return {"key": key, "center": [35.7, 51.39]} if key else None


def file_form(request, pk=None):
    me = request.member
    p = get_object_or_404(access.properties(me), pk=pk) if pk else None
    if (p and not access.can_edit_property(me, p)) or (not p and not access.can_create_property(me)):
        raise PermissionDenied("edit")
    from apps.crm.models import Lead
    lead = Lead.objects.filter(agency=me.agency, pk=request.GET.get("lead")).first() if request.GET.get("lead", "").isdigit() else None
    errors, conflict = {}, None
    d = _form_initial(p, lead)
    d.setdefault("prospect", "")
    d.setdefault("ad_images", "")
    if not p and request.GET.get("prospect", "").isdigit():
        from apps.crm.views.prospects import prefill
        d.update(prefill(me, int(request.GET["prospect"]))[1])
    if request.method == "POST" and "fetch_ad" in request.POST and not p:
        d = _form_data(request.POST)
        errors = _fill_from_ad(request, d)
    elif request.method == "POST" and "voice_apply" in request.POST:
        d = _form_data(request.POST)
        _fill_from_voice(request, d)
    elif request.method == "POST":
        d = _form_data(request.POST)
        errors = form_errors(d, me)
        if p and d["vis"] == "personal" and p.agent_id != me.pk:
            errors["vis"] = (5, "فقط مشاور مسئول فایل می‌تواند آن را شخصی کند")
        if errors:
            d["step"] = min(s for s, _ in errors.values())
            toast(request, f"مرحله «{STEPS[d['step']]}» ناقص است", "err")
        elif p and F.parse_int(d["version"]) != p.version and not request.POST.get("force"):
            fresh = Property(pk=p.pk, agency=p.agency, agent=p.agent)
            _apply(fresh, d, me)
            conflict = [(label, getattr(p, f), getattr(fresh, f)) for f, label in DIFF_FIELDS if getattr(p, f) != getattr(fresh, f)]
            if not conflict:
                conflict = None
                d["version"] = p.version
        if not errors and not conflict:
            return _save(request, p, d, lead)
    contacts = access.contacts(me).order_by("first")
    can_pick = not p and access.level(me, "files_edit") == "all"
    return render(request, "crm/file_form.html", {
        "sources": LeadSource.objects.filter(agency=me.agency, deleted=False).exclude(key="vumelk"),
        "can_pick_agent": can_pick, "neshan": _neshan_map(), "agents": Member.objects.filter(agency=me.agency, active=True, role=Member.AGENT) if can_pick else [],
        "p": p, "d": d, "errors": {k: v[1] for k, v in errors.items()}, "steps": STEPS, "features": FEATURES,
        "ad_photos": _ad_photos(me, d, request), "network_ok": network.is_member(me.agency),
        "estate_types": ESTATE_TYPES, "usage_types": USAGE_TYPES,
        "contacts": contacts, "loc_tree": location_tree(), "vis_opts": Property.VISIBILITY, "conflict": conflict,
        "voice_on": voice.enabled(), "voice_max": settings.STT["MAX_SECONDS"],
        "voice_max_min": F.fa(round(settings.STT["MAX_SECONDS"] / 60)),
    })


VOICE_RATE = (30, 3600)  # transcriptions per member per hour; each holds the speech server for seconds


@require_POST
def voice_read(request):
    """«ثبت با ویس»: the recording (or its corrected text) in, the form values read from it out.
    Nothing is saved here; the consultant reviews the values and applies them to the form."""
    me = request.member
    if not (access.can_create_property(me) or access.properties(me).exists()):
        raise PermissionDenied("voice")
    form = {k: request.POST.get(k, "") for k in ("deal", "size", "desc")}
    text = request.POST.get("text", "").strip()[:4000]
    meta = {}
    if not text:
        audio = request.FILES.get("audio")
        if not audio:
            return fail("ویسی دریافت نشد")
        key = f"voice-rate:{me.pk}"
        used = cache.get(key, 0)
        if used >= VOICE_RATE[0]:
            return fail("سقف ویس‌های این ساعت پر شده است؛ کمی بعد دوباره تلاش کنید", 429)
        cache.set(key, used + 1, VOICE_RATE[1])
        try:
            meta = voice.transcribe(audio)
        except voice.VoiceFailed as e:
            return fail(str(e), 502)
        text = meta["text"]
        if not text:
            return fail("صدایی در ویس شنیده نشد؛ نزدیک‌تر به گوشی و در محیط آرام‌تر دوباره ضبط کنید", 422)
    r = voice.read(text, me, form)
    log.info("voice: member %s, %s fields from %s s", me.pk, len(r.found), meta.get("duration"))
    return ok(text=F.fa(text), rows=r.rows(), duration=meta.get("duration"), seconds=meta.get("seconds"),
              low_conf=meta.get("low_conf", False))


def _fill_from_voice(request, d):
    """Applies the values the consultant kept in the voice review panel."""
    try:
        values = json.loads(request.POST.get("voice_values") or "{}")
    except ValueError:
        values = {}
    if not isinstance(values, dict):
        values = {}
    allowed = set(voice.FIELD_LABELS)
    values = {k: v for k, v in values.items() if k in allowed}
    if values.get("hood") and not isinstance(values["hood"], dict):
        values.pop("hood")
    voice.apply(d, values)
    names = [voice.FIELD_LABELS[k] for k in values if k not in ("note", "feats_off")]
    pin = "" if d.get("lat") else " · نقطه ملک روی نقشه را خودتان انتخاب کنید"
    toast(request, f"{F.fa(len(names))} مورد از ویس در فرم وارد شد؛ همه مراحل را بررسی کنید{pin}" if names
          else "موردی از ویس انتخاب نشده بود", "ok" if names else "err")


def _fill_from_ad(request, d):
    """«دریافت اطلاعات»: reads the Divar or Sheypoor ad at the source link
    and puts what it says into the form. What the ad tells replaces the
    form's value; the rest (the owner, above all) stays as typed."""
    from apps.crm.views.prospects import ad_values, duplicate, guess_source, url_key
    me = request.member
    url = d["src_url"]
    if url and not url.startswith(("http://", "https://")):
        url = d["src_url"] = "https://" + url
    if not adimport.site_of(url):
        return {"src_url": (0, "برای دریافت خودکار، لینک آگهی دیوار یا شیپور را وارد کنید")}
    try:
        ad = adimport.fetch(url).as_dict()
    except adimport.ImportFailed as e:
        return {"src_url": (0, str(e))}
    values = ad_values(ad)
    if values.get("city"):  # a place is taken whole, so no district of another city is left behind
        for k in ("prov", "city", "dist", "hood"):
            d[k] = str(values.pop(k, ""))
    feats = values.pop("feats", [])
    d["feats"] = d["feats"] + [f for f in feats if f not in d["feats"]]
    d.update({k: str(v) if isinstance(v, (int, float)) else v for k, v in values.items()})
    d["src_url"] = ad["url"] or url
    source = guess_source(d["src_url"])
    if LeadSource.objects.filter(agency=me.agency, key=source, deleted=False).exists():
        d["src"] = source
    d["ad_images"] = signing.dumps(ad["images"][:adimport.MAX_IMAGES], salt=AD_SALT) if ad["images"] else ""
    d["ad_dup"] = duplicate(me.agency, url_key(d["src_url"]), "")
    d["ad_notes"] = ad["notes"]
    pics = f" · {F.fa(len(ad['images']))} عکس در مرحله تصاویر" if ad["images"] else ""
    toast(request, "اطلاعات آگهی وارد شد؛ همه مراحل را بررسی کنید" + pics)
    return {}


@transaction.atomic
def _save(request, p, d, lead):
    me = request.member
    publish = "publish" in request.POST and d["vis"] == "public"
    if d["owner_mode"] == "new":
        owner, _ = find_or_create_contact(me.agency, d["oname"], d["omob"], me, personal=d["vis"] == "personal")
    else:
        owner = access.contacts(me).get(pk=F.parse_int(d["owner"]))
    created = p is None
    if created:
        picked = None
        if access.level(me, "files_edit") == "all":
            picked = Member.objects.filter(agency=me.agency, pk=F.parse_int(d["agent"]), active=True, role=Member.AGENT).first()
        if d["vis"] == "personal":
            agent = me
        else:
            agent = picked or (me if not me.is_secretary else (lead.assignee if lead and lead.assignee else
                               Member.objects.filter(agency=me.agency, role=Member.AGENT, active=True).first() or me))
        p = Property(agency=me.agency, agent=agent)
        old = {}
    else:
        old = {f: getattr(p, f) for f in ("price", "size", "rooms", "neighborhood_id", "visibility", "address")}
    was = (p.lat, p.lng)
    _apply(p, d, me)
    if p.lat is not None and (p.lat, p.lng) != was:
        places.from_point(p, p.lat, p.lng)
    p.owner = owner
    if created:
        p.status = "pricing" if (p.price or p.deposit) else "received"
    if p.needs_completion and p.owner_id and p.address:
        p.needs_completion = False
    p.version += 0 if created else 1
    p.touch()
    p.save()
    _personal_owner(p)
    ad_photos, new_photos = {}, {}
    if created and F.parse_int(d.get("prospect")):
        pr = access.prospects(me).filter(pk=F.parse_int(d["prospect"])).first()
        if pr:
            pr.status, pr.property = "converted", p
            pr.save(update_fields=["status", "property"])
            p.log.create(by=me, text=f"از صف تماس آگهی {pr.get_source_display()} ساخته شد")
            ad_photos = _take_ad_photos(request, p, _ad_urls(me, d, pr))
    elif created and d.get("ad_images"):
        ad_photos = _take_ad_photos(request, p, _ad_urls(me, d))
    if created and p.agent_id != me.pk and p.visibility != "personal":
        from apps.crm.services import routing
        from apps.crm.views.routing import notify_assigned
        routing.record(me.agency, "property", p.pk, p.deal, routing.for_property(p), p.agent, me)
        notify_assigned(me, p.agent, f"فایل ملک {p.code}", f"/files/{p.pk}/", False)
    if not created:
        for ph in p.photos.filter(pk__in=[F.parse_int(x) for x in request.POST.getlist("del_photo")]):
            ph.image.delete(save=False)
            ph.delete()
    for i, f in enumerate(request.FILES.getlist("photos")):
        image = photos.from_upload(f)
        if image:
            new_photos[i] = PropertyPhoto.objects.create(property=p, image=image, order=p.photos.count())
        else:
            toast(request, f"«{f.name}» تصویر معتبر نیست و ذخیره نشد", "err")
    photos.make_cover(p, photos.cover_from_key(d.get("cover"), p.photos.all(), ad_photos, new_photos))
    for why in documents.save_all(p, request.FILES.getlist("docs"))[1]:
        toast(request, why, "err")
    if created:
        if p.price:
            p.price_history.create(value=p.price, by=me)
        p.log.create(by=me, text="فایل ثبت شد")
        if lead:
            lead.status, lead.converted_property = "converted", p
            lead.save(update_fields=["status", "converted_property"])
    else:
        names = {"price": "قیمت", "size": "متراژ", "rooms": "خواب", "neighborhood_id": "منطقه", "visibility": "سطح دید", "address": "آدرس"}
        changed = [names[f] for f, v in old.items() if getattr(p, f) != v]
        if old["price"] != p.price and p.deal == "sale" and p.price:
            p.price_history.create(value=p.price, by=me)
        p.log.create(by=me, text="ویرایش" + (": " + "، ".join(changed) if changed else ""))
        ads.push_update(p, me)
    network.safely(network.on_property_change, p)
    toast(request, f"فایل {F.fa(p.code)} ثبت شد" if created else "تغییرات ذخیره شد")
    if publish:
        return _send_ad(request, p, me)
    return redirect(f"/files/{p.pk}/")


def _personal_owner(p):
    """A personal file keeps its owner private to the consultant, unless the agency already knows that person."""
    owner = p.owner
    if not owner:
        return
    if p.visibility == "personal" and owner.personal_of_id is None:
        known = owner.demands.exists() or owner.owned.exclude(pk=p.pk).exists() or \
            Lead.objects.filter(agency=p.agency, mobile=owner.mobile).exists()
        if not known:
            owner.personal_of = p.agent
            owner.save(update_fields=["personal_of"])
    elif p.visibility != "personal" and owner.personal_of_id == p.agent_id and \
            not owner.owned.filter(visibility="personal").exists():
        owner.personal_of = None
        owner.save(update_fields=["personal_of"])


# ── detail ───────────────────────────────────────────────────────────────
TABS = [("spec", "مشخصات"), ("ad", "آگهی"), ("match", "متقاضیان منطبق"), ("cases", "پرونده‌ها"),
        ("price", "تاریخچه قیمت"), ("docs", "مدارک"), ("log", "سوابق تغییرات")]


GALLERY = 5


def _prop(request, pk):
    return get_object_or_404(access.properties(request.member), pk=pk)


def _facts(p):
    return [("ruler", "متراژ", f"{F.fa(p.size)} متر"), ("bed", "خواب", F.fa(p.rooms)), ("building", "طبقه", F.fa(p.floor or "—")),
            ("cal", "سال ساخت", F.fa(p.year or "—")), ("home", "نوع ملک", p.get_estate_type_display()), ("target", "کاربری", p.get_usage_type_display())]


def _spec(p):
    rows = [("نوع معامله", p.get_deal_display()), ("موقعیت", p.place_path or "—"), ("سطح دید", p.get_visibility_display())]
    if p.deal == "sale":
        rows.append(("قابل معاوضه", "بله" if p.swap else "خیر"))
    return rows + [("تاریخ ثبت", F.d_m_y(p.created_at)), ("آخرین تغییر", F.d_m_y(p.updated_at))]


def _spot(me, p):
    """Where to centre the file's map. map_pins already blurs the point for
    those who may not see the address; they get an area, not a pin."""
    pins, _ = map_pins(me, [p])
    if not pins:
        return None
    pin = pins[0]
    query = urlencode([("hood", p.neighborhood_id)] if p.neighborhood_id else [("city", p.city_id)] if p.city_id else [])
    return {"lat": pin["lat"], "lng": pin["lng"], "exact": not pin["approx"] and access.can_private(me, p), "query": query}


def file_detail(request, pk):
    me = request.member
    p = _prop(request, pk)
    if p.ad_status in ("draft", "pending"):
        ads.refresh(p)
    tab = request.GET.get("tab", "spec")
    if tab not in dict(TABS):
        tab = "spec"
    demands = Demand.objects.filter(agency=me.agency, status="active").select_related("contact", "agent")
    matches = matching.demands_for_property(p, demands)
    open_cases = {c.demand_id: c for c in p.cases.exclude(stage="closed")}
    rows = [{"d": d, "m": m, "case": open_cases.get(d.pk)} for d, m in matches]
    cases = list(p.cases.select_related("demand__contact", "agent").order_by("-created_at"))
    from apps.crm.services.pipeline import stage_map
    smap = stage_map(me.agency)
    for c in cases:
        c.st = smap.get(c.stage)
    hist = list(p.price_history.select_related("by"))
    mx = max([h.value for h in hist] or [1])
    for h in hist:
        h.h = max(8, round(100 * h.value / mx))
    from django.conf import settings
    urls = [x.image.url for x in p.photos.all()]
    neshan_map = _neshan_map() if tab == "spec" else None
    return render(request, "crm/file_detail.html", {
        "photos": urls, "gallery": urls[:GALLERY], "more_photos": max(len(urls) - GALLERY, 0), "photo_urls": urls,
        "neshan": neshan_map, "spot": _spot(me, p) if neshan_map else None,
        "facts": _facts(p), "spec": _spec(p),
        "perf": [("مشاهده آگهی", F.fa_num(p.views)), ("تماس از آگهی", F.fa_num(p.calls)),
                 ("متقاضی منطبق", F.fa(sum(1 for r in rows if r["m"].score >= 50))), ("روز در فهرست", F.fa((timezone.now() - p.created_at).days))],
        "p": p, "tab": tab, "tabs": [(k, l, len(rows) if k == "match" else len(cases) if k == "cases" else None) for k, l in TABS],
        "rows": rows, "cases": cases, "hist": hist[-8:], "private": access.can_private(me, p),
        "can_reveal": access.can_reveal(me), "can_edit": access.can_edit_property(me, p),
        "can_case": access.can_see(me, "cases"), "owner_masked": F.mask(p.owner.mobile) if p.owner else "",
        "status_opts": Property.STATUSES, "ad_link": settings.VUMELK["AD_LINK"].format(ad_id=p.ad_id) if p.ad_id else "",
        "agents": Member.objects.filter(agency=me.agency, active=True).exclude(role=Member.SECRETARY),
        "reveal_reasons": ["هماهنگی بازدید", "به‌روزرسانی فایل", "مذاکره قیمت", "پیگیری مدارک"],
        "visit_reqs": list(VisitRequest.objects.filter(agency=me.agency).filter(
            Q(ad__property=p) | Q(ad_ref=p.ad_id or "-")).select_related("agent").order_by("-created_at")[:20]),
    })


def ad_status(request, pk):
    p = _prop(request, pk)
    changed = ads.refresh(p)
    return JsonResponse({"status": p.ad_status, "label": p.get_ad_status_display(), "changed": changed, "reason": p.reject_reason})


@require_POST
def set_status(request, pk):
    me = request.member
    p = _prop(request, pk)
    if not access.can_edit_property(me, p):
        raise PermissionDenied("edit")
    st = request.POST.get("status")
    if st not in dict(Property.STATUSES):
        return back(request)
    deact = ads.set_status(p, st, me)
    network.safely(network.on_property_change, p)
    toast(request, f"وضعیت {F.fa(p.code)}: «{p.get_status_display()}»" + (" · آگهی خودکار غیرفعال شد" if deact else ""))
    return back(request)


def _ad_action(request, pk, fn):
    me = request.member
    p = _prop(request, pk)
    if not access.can_edit_property(me, p):
        raise PermissionDenied("edit")
    fn(p, me)
    return redirect(f"/files/{p.pk}/?tab=ad")


def _send_ad(request, p, me):
    """Sends the file to Vumelk; a new ad continues in the Vumelk panel for payment."""
    url, err = ads.publish(p, me, request.build_absolute_uri(f"/files/{p.pk}/?tab=ad"))
    if err:
        toast(request, err, "err")
    elif url:
        return redirect(url)
    elif p.ad_status == "pending":
        toast(request, "آگهی برای تأیید به ویوملک ارسال شد")
    return redirect(f"/files/{p.pk}/?tab=ad")


@require_POST
def publish(request, pk):
    me = request.member
    p = _prop(request, pk)
    if not access.can_edit_property(me, p):
        raise PermissionDenied("edit")
    return _send_ad(request, p, me)


@require_POST
def complete_ad(request, pk):
    """Back to the Vumelk panel to finish and pay for a draft ad."""
    me = request.member
    p = _prop(request, pk)
    if not access.can_edit_property(me, p):
        raise PermissionDenied("edit")
    if p.ad_status == "draft":
        try:
            return redirect(ads.complete_url(p, me))
        except VumelkError as e:
            toast(request, str(e) if isinstance(e, NotReady) else "ورود به پنل ویوملک ممکن نشد · دوباره امتحان کنید", "err")
    return redirect(f"/files/{p.pk}/?tab=ad")


@require_POST
def deactivate(request, pk):
    def go(p, me):
        ads.deactivate(p, me)
        toast(request, "آگهی غیرفعال شد")
    return _ad_action(request, pk, go)


@require_POST
def delete_ad(request, pk):
    def go(p, me):
        res = ads.delete(p, me)
        if res == "queued":
            toast(request, "ویوملک در دسترس نبود · حذف آگهی خودکار دوباره ارسال می‌شود", "err")
        elif res:
            toast(request, "آگهی حذف شد · فایل آرشیو شد (حذف نشد)")
        else:
            toast(request, "حذف آگهی در ویوملک ناموفق بود", "err")
    return _ad_action(request, pk, go)


@require_POST
def retry_sync(request, pk):
    def go(p, me):
        if p.ad_status in ("none", "rejected") or not p.ad_id:
            ok_ = not ads.publish(p, me, request.build_absolute_uri(f"/files/{p.pk}/?tab=ad"))[1] if p.ad_status != "none" else True
        else:
            ads.push_update(p, me)
            ok_ = not p.sync_error
        if ok_:
            p.sync_error = False
            p.save(update_fields=["sync_error"])
        toast(request, "همگام‌سازی انجام شد" if ok_ else "همگام‌سازی دوباره ناموفق بود", "ok" if ok_ else "err")
    return _ad_action(request, pk, go)


@require_POST
def new_price(request, pk):
    me = request.member
    p = _prop(request, pk)
    v = F.parse_int(request.POST.get("price"))
    if p.deal != "sale" or v < 1e8 or not access.can_edit_property(me, p):
        toast(request, "قیمت معتبر وارد کنید", "err")
        return redirect(f"/files/{p.pk}/?tab=price")
    p.price = v
    if p.floor_price and p.floor_price > v:
        p.floor_price = v
    p.version += 1
    p.touch()
    p.save()
    p.price_history.create(value=v, by=me)
    p.log.create(by=me, text=f"قیمت جدید: {F.money(v)}")
    ads.push_update(p, me)
    toast(request, f"قیمت جدید ثبت شد · {F.money(v)}")
    return redirect(f"/files/{p.pk}/?tab=price")


@require_POST
def add_docs(request, pk):
    p = _prop(request, pk)
    if not access.can_private(request.member, p):
        raise PermissionDenied("docs")
    n, errors = documents.save_all(p, request.FILES.getlist("docs"))
    for why in errors:
        toast(request, why, "err")
    if n:
        p.log.create(by=request.member, text=f"افزودن {F.fa(n)} مدرک")
        toast(request, f"{F.fa(n)} مدرک افزوده شد")
    return redirect(f"/files/{p.pk}/?tab=docs")


def open_doc(request, pk, doc):
    """Download of a private document, for whoever may see the file's private parts."""
    p = _prop(request, pk)
    if not access.can_private(request.member, p):
        raise PermissionDenied("docs")
    return documents.serve(get_object_or_404(PropertyDocument, property=p, pk=doc))


@require_POST
def delete_doc(request, pk, doc):
    p = _prop(request, pk)
    if not access.can_private(request.member, p):
        raise PermissionDenied("docs")
    d = get_object_or_404(PropertyDocument, property=p, pk=doc)
    p.log.create(by=request.member, text=f"حذف مدرک «{d.name}»")
    d.delete()
    toast(request, "مدرک حذف شد")
    return redirect(f"/files/{p.pk}/?tab=docs")


@require_POST
def reveal(request, pk):
    me = request.member
    p = _prop(request, pk)
    if not access.can_reveal(me) or not p.owner:
        return fail("دسترسی ندارید", 403)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        return fail("دلیل نمایش شماره را انتخاب کنید")
    access.log(me, "reveal", p.owner.name, reason)
    return ok(mobile=F.fmob(p.owner.mobile))


@require_POST
def call_owner(request, pk):
    p = _prop(request, pk)
    if not p.owner:
        return fail("مالک ثبت نشده است")
    access.log(request.member, "call", f"{p.owner.name} · {F.fa(p.code)}")
    return dial(request, p.owner.mobile)


@require_POST
def confirm_fresh(request, pk):
    p = _prop(request, pk)
    p.touch()
    p.save(update_fields=["updated_at"])
    p.log.create(by=request.member, text="تأیید به‌روز بودن اطلاعات")
    toast(request, f"{F.fa(p.code)} به‌روز شد")
    return back(request)


@require_POST
def move_agent(request, pk):
    me = request.member
    access.require_manager(me)
    p = _prop(request, pk)
    to = get_object_or_404(Member, agency=me.agency, pk=request.POST.get("agent"), active=True)
    if to.pk != p.agent_id:
        p.agent = to
        p.touch()
        p.save()
        p.log.create(by=me, text=f"جابه‌جایی به {to.name}")
        toast(request, f"{F.fa(p.code)} به {to.name} منتقل شد")
    return back(request)


@require_POST
def make_case(request, pk):
    me = request.member
    if not access.can_see(me, "cases"):
        raise PermissionDenied("cases")
    p = _prop(request, pk)
    d = get_object_or_404(Demand, agency=me.agency, pk=request.POST.get("demand"))
    existing = Case.objects.filter(demand=d, property=p).exclude(stage="closed").first()
    if existing:
        return redirect(f"/cases/{existing.pk}/")
    c = Case.objects.create(agency=me.agency, demand=d, property=p, agent=d.agent)
    toast(request, f"پرونده {F.fa(c.code)} ساخته شد", act_url=f"/cases/{c.pk}/", act_label="مشاهده")
    return back(request)
