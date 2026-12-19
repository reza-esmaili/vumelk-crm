"""«آگهی‌های ویوملک»: the agency's ads on vumelk.ir and the visit requests they get.

Consultants see their own ads and requests; managers and secretaries see the
whole agency. An ad that is not a file yet can be registered as one from
here; the popup asks only for what the ad cannot know.
"""
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from apps.accounts.models import Member
from apps.crm import fa as F
from apps.crm.models import Ad, Contact, Neighborhood, Property, VisitRequest
from apps.crm.services import access, ads, places, visits
from apps.crm.views.base import find_or_create_contact, toast, valid_mobile
from apps.crm.views.cases import _parse_at

TABS = [("ads", "آگهی‌ها"), ("visits", "درخواست‌های بازدید")]
LINKED = [("all", "همه"), ("no", "هنوز فایل نشده"), ("yes", "فایل‌شده")]
VISIT_FILTERS = [("open", "باز"), ("today", "امروز و آینده"), ("done", "انجام‌شده"), ("canceled", "لغوشده"), ("all", "همه")]
SORT_OPTS = [("updated", "به‌روزترین"), ("views", "بیشترین مشاهده"), ("visits", "بیشترین درخواست بازدید"),
             ("price_desc", "گران‌ترین"), ("price_asc", "ارزان‌ترین")]
SORT_BY = {
    "updated": ("-remote_updated_at", "-id"),
    "views": ("-views", "-id"),
    "visits": ("-open_visits", "-remote_updated_at"),
    # Sale ads by price, rent ads by deposit, so both kinds sort together.
    "price_desc": ("-amount", "-id"),
    "price_asc": ("amount", "id"),
}
REPLY_STATUSES = [("confirmed", "تأیید زمان بازدید"), ("rescheduled", "پیشنهاد زمان دیگر"), ("answered", "فقط پاسخ"),
                  ("done", "بازدید انجام شد"), ("canceled", "لغو بازدید")]


def _ads(me):
    qs = Ad.objects.filter(agency=me.agency).exclude(status="deleted").select_related("agent", "property", "neighborhood")
    return qs.filter(agent=me) if access.level(me, "ads") == "own" else qs


def page(request):
    me = request.member
    g = request.GET
    tab = g.get("tab") if g.get("tab") in dict(TABS) else "ads"
    agent = g.get("agent", "all")
    base_ads, base_visits = _ads(me), visits.for_member(me)
    open_visits = base_visits.filter(status__in=VisitRequest.OPEN)
    # Table or cards, remembered per user like the property files list.
    view = g.get("view", request.session.get("ads_view", "table"))
    view = view if view in ("table", "card") else "table"
    request.session["ads_view"] = view
    f = {k: g.get(k, "all") for k in ("status", "deal", "linked")}
    unfiled = base_ads.filter(property__isnull=True).count()
    ctx = {
        "tab": tab, "agent": agent, "q": g.get("q", "").strip(), "view": view,
        "tabs": [(k, l, base_ads.count() if k == "ads" else open_visits.count()) for k, l in TABS],
        "agents": Member.objects.filter(agency=me.agency, active=True).exclude(role=Member.SECRETARY),
        # Each card is also a one-click filter; the active one is marked.
        "kpis": [
            {"label": "آگهی منتشرشده", "value": base_ads.filter(status="published").count(), "icon": "building", "tone": "green",
             "href": "?tab=ads&status=published", "active": tab == "ads" and f["status"] == "published"},
            {"label": "هنوز فایل نشده", "value": unfiled, "icon": "file", "tone": "amber", "alert": unfiled,
             "href": "?tab=ads&linked=no", "active": tab == "ads" and f["linked"] == "no"},
            {"label": "مشاهده آگهی‌ها", "value": base_ads.aggregate(n=Sum("views"))["n"] or 0, "icon": "eye", "tone": "info",
             "href": "?tab=ads&sort=views", "active": tab == "ads" and g.get("sort") == "views"},
            {"label": "درخواست بازدید باز", "value": open_visits.count(), "icon": "visit", "tone": "red", "alert": open_visits.count(),
             "href": "?tab=visits", "active": tab == "visits"},
        ],
    }
    if tab == "ads":
        qs = base_ads.annotate(open_visits=Count("visit_requests", filter=Q(visit_requests__status__in=VisitRequest.OPEN)),
                               amount=Coalesce("price", "deposit"))
        if f["status"] in dict(Ad.STATUSES):
            qs = qs.filter(status=f["status"])
        if f["deal"] in ("sale", "rent"):
            qs = qs.filter(deal=f["deal"])
        if f["linked"] == "no":
            qs = qs.filter(property__isnull=True)
        elif f["linked"] == "yes":
            qs = qs.filter(property__isnull=False)
        if agent != "all" and access.level(me, "ads") == "all":
            qs = qs.filter(agent_id=agent)
        if ctx["q"]:
            qe = F.to_en(ctx["q"])
            qs = qs.filter(Q(title__icontains=ctx["q"]) | Q(vumelk_id=qe) | Q(place__icontains=ctx["q"]))
        sort = g.get("sort") if g.get("sort") in SORT_BY else "updated"
        items = list(qs.order_by(*SORT_BY[sort]))
        for a in items:
            a.price_per_meter = a.price // a.size if a.deal == "sale" and a.price and a.size else None
        has_filter = bool(ctx["q"]) or any(v != "all" for v in f.values()) or (agent != "all")
        ctx.update(items=items, f=f, sort=sort, sort_opts=SORT_OPTS, has_filter=has_filter,
                   status_opts=Ad.STATUSES, linked_opts=LINKED,
                   contacts=access.contacts(me).order_by("first"),
                   hoods=places.trusted_hoods(),
                   file_statuses=[s for s in Property.STATUSES if s[0] in Property.OPEN_STATUSES])
    else:
        vf = g.get("vf") if g.get("vf") in dict(VISIT_FILTERS) else "open"
        qs = base_visits
        if vf == "open":
            qs = qs.filter(status__in=VisitRequest.OPEN)
        elif vf == "today":
            qs = qs.filter(status__in=VisitRequest.OPEN, visit_at__gte=F.start_of_day())
        elif vf in ("done", "canceled"):
            qs = qs.filter(status=vf)
        if agent != "all" and access.level(me, "ads") == "all":
            qs = qs.filter(agent_id=agent)
        if ctx["q"]:
            qe = F.to_en(ctx["q"])
            qs = qs.filter(Q(name__icontains=ctx["q"]) | Q(mobile__contains=qe) | Q(ad_ref=qe))
        ctx.update(items=list(qs.order_by("visit_at", "-created_at")), vf=vf, visit_filters=VISIT_FILTERS,
                   reply_statuses=REPLY_STATUSES, focus=g.get("v", ""))
    return render(request, "crm/ads.html", ctx)


def _ad(request, pk):
    me = request.member
    ad = get_object_or_404(_ads(me), pk=pk)
    return me, ad


@require_POST
@transaction.atomic
def to_file(request, pk):
    """«ثبت به‌عنوان فایل»: an ad from the site becomes a property file."""
    me, ad = _ad(request, pk)
    if ad.property_id:
        return redirect(f"/files/{ad.property_id}/")
    if not access.can_create_property(me):
        raise PermissionDenied("edit")
    P = request.POST
    errors = []
    owner = None
    if P.get("owner_mode") == "new":
        name, mobile = P.get("oname", "").strip(), F.to_en(P.get("omob", "")).strip()
        if not name or not valid_mobile(mobile):
            errors.append("نام و موبایل ۱۱ رقمی مالک را وارد کنید")
        else:
            owner, _ = find_or_create_contact(me.agency, name, mobile, me)
    else:
        owner = access.contacts(me).filter(pk=F.parse_int(P.get("owner"))).first()
        if not owner:
            errors.append("مالک را انتخاب کنید")
    address = P.get("address", "").strip()
    if len(address) < 8:
        errors.append("آدرس دقیق را کامل‌تر بنویسید")
    hood = ad.neighborhood or Neighborhood.objects.filter(pk=F.parse_int(P.get("hood"))).first()
    if not hood:
        errors.append("محله ملک را انتخاب کنید")
    floor_price = F.parse_int(P.get("floor_price")) or None
    if ad.deal == "sale" and floor_price and ad.price and floor_price > ad.price:
        errors.append("کف قیمت نباید از قیمت آگهی بیشتر باشد")
    status = P.get("status") if P.get("status") in Property.OPEN_STATUSES else "active"
    if errors:
        transaction.set_rollback(True)
        toast(request, " · ".join(errors), "err")
        return redirect(f"/ads/?q={ad.vumelk_id}")
    prop = ads.to_property(ad, me, owner, address, floor_price, P.get("pnote", "").strip(), status,
                           P.get("note", "").strip(), hood)
    n = ad.visit_requests.count()
    toast(request, f"فایل {F.fa(prop.code)} از آگهی ویوملک ثبت شد" + (f" · {F.fa(n)} درخواست بازدید به آن وصل شد" if n else ""))
    return redirect(f"/files/{prop.pk}/")


@require_POST
def visit_reply(request, pk):
    me = request.member
    v = get_object_or_404(visits.for_member(me), pk=pk)
    if not access.can_reply_visits(me):
        raise PermissionDenied("visit")
    P = request.POST
    status = P.get("status") if P.get("status") in dict(REPLY_STATUSES) else "answered"
    text = P.get("text", "").strip()
    at = _parse_at(P) if status == "rescheduled" else None
    if not text and status in ("answered", "rescheduled"):
        toast(request, "متن پاسخ را بنویسید", "err")
    else:
        err = visits.reply(v, me, text, status, at)
        if err:
            toast(request, err, "err")
        else:
            toast(request, f"پاسخ برای {v.name} در ویوملک ثبت شد" + (" · تقویم به‌روز شد" if v.activity_id else ""))
    return redirect(f"/ads/?tab=visits&v={v.pk}")
