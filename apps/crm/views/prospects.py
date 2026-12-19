"""«آگهی دیوار و شیپور»: owners' own ads on Divar or Sheypoor that consultants call.

A consultant pastes the ad link (and the number if the ad shows it), calls
the owner and records the outcome. When the owner agrees to work with the
agency, «ساخت فایل» opens the property form filled from the ad. Links and
numbers are checked across the whole agency, so two consultants never call
the same owner, and an owner who said no is not called again for a while.

Pasting a link fills the form from the ad page (services/adimport.py): one
page, read when the user asks, never a crawl of the sites.
"""
import datetime as dt
import json
import re
from urllib.parse import unquote, urlsplit

from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.models import Member
from apps.crm import fa as F
from apps.crm.models import Activity, City, Neighborhood, Property, Prospect
from apps.crm.services import access, adimport, places
from apps.crm.views.base import ajax, fail, ok, toast, valid_mobile
from apps.crm.views.cases import _parse_at
from apps.integrations.vumelk import norm_name

QUIET_DAYS = 90
FILTERS = [("open", "باز"), ("callback", "تماس دوباره"), ("interested", "مایل به همکاری"), ("converted", "فایل‌شده"),
           ("closed", "بسته‌شده"), ("all", "همه")]
OUTCOMES = [("no_answer", "جواب نداد"), ("callback", "بعداً تماس بگیرید"), ("interested", "مایل به همکاری"),
            ("declined", "مایل نیست"), ("other_agency", "با آژانس دیگر کار می‌کند")]


def url_key(url):
    """One key per ad, whatever the slug, query string or www prefix: Divar
    identifies a post by its last path segment, Sheypoor by the number before .html."""
    u = urlsplit((url or "").strip())
    host = u.netloc.lower().removeprefix("www.")
    if not host:
        return ""
    path = unquote(u.path).rstrip("/")
    if host == "divar.ir" and "/v/" in path:
        return f"divar.ir/v/{path.rsplit('/', 1)[-1]}".lower()
    m = re.search(r"-(\d+)\.html$", path) if host == "sheypoor.com" else None
    if m:
        return f"sheypoor.com/v/{m.group(1)}"
    return (host + path).lower()[:300]


AD_KEYS = {f for f in adimport.AdData.__dataclass_fields__}


def _ad_data(raw):
    """The ad details posted back by the add form, limited to known fields."""
    raw = raw or "{}"
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    if not isinstance(data, dict) or len(raw) > 20_000:
        return {}
    return {k: v for k, v in data.items() if k in AD_KEYS}


def fetch(request):
    """Reads the ad behind a pasted link and returns its fields for the add form."""
    me = request.member
    url = request.GET.get("url", "").strip()
    if url and not url.startswith(("http://", "https://")):
        url = "https://" + url
    try:
        ad = adimport.fetch(url)
    except adimport.ImportFailed as e:
        return JsonResponse({"ok": False, "error": str(e)}, status=400)
    return JsonResponse({"ok": True, "ad": ad.as_dict(), "duplicate": duplicate(me.agency, url_key(ad.url), "")})


def guess_source(url):
    host = urlsplit(url or "").netloc.lower()
    return "divar" if "divar" in host else "sheypoor" if "sheypoor" in host else "other"


def duplicate(agency, key, mobile, exclude=None):
    """A reason this ad should not be queued again, or ''."""
    qs = Prospect.objects.filter(agency=agency)
    if exclude:
        qs = qs.exclude(pk=exclude)
    cond = Q(pk__in=[])
    if key:
        cond |= Q(url_key=key)
    if mobile:
        cond |= Q(mobile=mobile)
    old = qs.filter(cond).select_related("agent", "property").order_by("-created_at").first()
    if old:
        who = old.agent.name if old.agent else "همکار"
        if old.status == "converted" and old.property:
            return f"این آگهی قبلاً فایل {old.property.code} شده است"
        if old.status == "declined" and old.last_call_at and timezone.now() - old.last_call_at < dt.timedelta(days=QUIET_DAYS):
            return f"این مالک {F.ago(old.last_call_at)} به {who} گفته مایل به همکاری نیست"
        if old.is_open:
            return f"این آگهی در صف {who} است ({old.get_status_display()})"
    if mobile and Property.objects.filter(agency=agency, owner__mobile=mobile).exists():
        return "این شماره مالک یکی از فایل‌های آژانس است"
    return ""


def page(request):
    me = request.member
    g = request.GET
    base = access.prospects(me)
    flt = g.get("f") if g.get("f") in dict(FILTERS) else "open"
    agent = g.get("agent", "all")
    mine = base.filter(agent_id=agent) if agent != "all" and access.level(me, "prospects") == "all" else base
    conds = {"open": Q(status__in=Prospect.OPEN), "callback": Q(status="callback"), "interested": Q(status="interested"),
             "converted": Q(status="converted"), "closed": Q(status__in=["declined", "other_agency"]), "all": Q()}
    counts = mine.aggregate(**{k: Count("pk", filter=c) if k != "all" else Count("pk") for k, c in conds.items()})
    qs = mine.filter(conds[flt])
    q = g.get("q", "").strip()
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(mobile__contains=F.to_en(q)) | Q(url__icontains=q))
    month = timezone.now() - dt.timedelta(days=30)
    recent = base.filter(created_at__gte=month)
    called = recent.exclude(status="new").count()
    won = recent.filter(status__in=["interested", "converted"]).count()
    kpis = [("در صف تماس", base.filter(status__in=Prospect.OPEN).count(), "phone", "info"),
            ("تماس‌های ۳۰ روز", called, "repeat", "neutral"),
            ("مایل به همکاری", f"{F.fa(round(100 * won / called))}٪" if called else "—", "check", "green"),
            ("فایل‌شده در ۳۰ روز", recent.filter(status="converted").count(), "building", "purple")]
    order = "callback_at" if flt == "callback" else "-created_at"
    return render(request, "crm/prospects.html", {
        "items": qs.select_related("agent", "property", "neighborhood").order_by(order)[:300], "flt": flt,
        "filters": [(k, label, counts[k]) for k, label in FILTERS], "q": q, "agent": agent, "kpis": kpis,
        "outcomes": OUTCOMES, "agents": Member.objects.filter(agency=me.agency, active=True, role=Member.AGENT),
        # the add dialog is not part of an in-place refresh, so its long list of neighborhoods is left out
        "hoods": [] if request.headers.get("x-swap") else places.trusted_hoods(),
        "can_convert": access.can_create_property(me),
    })


@require_POST
def add(request):
    me = request.member
    P = request.POST
    url, mobile = P.get("url", "").strip(), F.to_en(P.get("mobile", "")).strip()
    if url and not url.startswith(("http://", "https://")):
        url = "https://" + url
    js = ajax(request)

    def refuse(msg, back="/prospects/"):
        if js:
            return fail(msg)
        toast(request, msg, "err")
        return redirect(back)

    if not url and not mobile:
        return refuse("لینک آگهی یا شماره آگهی‌دهنده را وارد کنید")
    if mobile and not valid_mobile(mobile):
        return refuse("شماره باید ۱۱ رقم و با ۰۹ شروع شود")
    key = url_key(url)
    why = duplicate(me.agency, key, mobile)
    if why:
        return refuse(why, "/prospects/?f=all&q=" + (mobile or url))
    nb = Neighborhood.objects.filter(pk=F.parse_int(P.get("hood"))).first()
    p = Prospect.objects.create(
        agency=me.agency, agent=me, source=guess_source(url) if url else P.get("source", "other"), url=url[:500], url_key=key,
        mobile=mobile, title=P.get("title", "").strip()[:200], deal=P.get("deal") if P.get("deal") in ("sale", "rent") else "sale",
        neighborhood=nb, price_text=P.get("price", "").strip()[:80], note=P.get("note", "").strip(),
        data=_ad_data(P.get("data")))
    if js:
        # the add dialog goes on to the call result for this ad
        return ok(id=p.pk, call_url=f"/prospects/{p.pk}/call/", title=p.title or p.mobile or "آگهی", mobile=p.mobile)
    toast(request, "آگهی به صف تماس اضافه شد")
    return redirect("/prospects/")


@require_POST
def call(request, pk):
    """Records the outcome of a call to the owner."""
    me = request.member
    p = get_object_or_404(access.prospects(me), pk=pk)
    P = request.POST
    status = P.get("status") if P.get("status") in dict(OUTCOMES) else "no_answer"
    mobile = F.to_en(P.get("mobile", "")).strip()
    if mobile and valid_mobile(mobile) and mobile != p.mobile:
        why = duplicate(me.agency, "", mobile, exclude=p.pk)
        if why:
            if ajax(request):
                return fail(why)
            toast(request, why, "err")
            return redirect("/prospects/")
        p.mobile = mobile
    now = timezone.now()
    p.status, p.attempts, p.last_call_at = status, p.attempts + 1, now
    p.agent = p.agent or me
    note = P.get("note", "").strip()
    if note:
        p.note = (p.note + "\n" if p.note else "") + f"{F.d_m(now)}: {note}"
    if status == "callback":
        p.callback_at = _parse_at(P)
        Activity.objects.create(agency=me.agency, agent=p.agent, type="call", at=p.callback_at, duration=15,
                                title=f"تماس دوباره با آگهی {p.get_source_display()}: {p.title or p.mobile}",
                                note=p.url)
    p.save()
    file_url = f"/files/new/?prospect={p.pk}" if status == "interested" and access.can_create_property(me) else ""
    if ajax(request):
        return ok(status=p.status, msg=f"نتیجه تماس ثبت شد: {p.get_status_display()}", file_url=file_url)
    if file_url:
        toast(request, "مالک مایل به همکاری است · اطلاعات ملک را با او چک کنید و فایل بسازید",
              act_url=f"/files/new/?prospect={p.pk}", act_label="ساخت فایل")
    else:
        toast(request, f"نتیجه تماس: {p.get_status_display()}")
    return redirect("/prospects/")


def ad_values(ad, nb=None):
    """Property-form values read from an ad (AdData.as_dict()); nb is a
    neighborhood already chosen for it, which wins over the ad's own."""
    from apps.crm.models import FEATURES
    if not nb and ad.get("hood_id"):
        nb = Neighborhood.objects.select_related("city__province").filter(pk=ad["hood_id"]).first()
    city = nb.city if nb else (City.objects.select_related("province").filter(pk=ad.get("city_id")).first()
                               or next((c for c in City.objects.select_related("province")
                                        if norm_name(c.name) == norm_name(ad.get("city"))), None) if ad.get("city") else None)
    etype, utype = adimport.estate_type(ad.get("category", ""), ad.get("title", ""))
    values = {
        "size": ad.get("size"), "rooms": ad.get("rooms"), "year": ad.get("year") if (ad.get("year") or 0) > 1300 else None,
        "floor": ad.get("floor"), "price": ad.get("price"), "floor_price": ad.get("price"), "deposit": ad.get("deposit"),
        "rent": ad.get("rent"), "feats": [f for f in ad.get("features") or [] if f in FEATURES],
        "lat": ad.get("lat"), "lng": ad.get("lng"), "address": ad.get("address"), "etype": etype, "utype": utype,
        "deal": ad.get("deal") if ad.get("deal") in ("sale", "rent") else None,
        "desc": (ad.get("description") or re.sub(r"\s+", " ", ad.get("title") or "")).strip(),
        "prov": city.province_id if city else None, "city": city.pk if city else None,
        "dist": (nb.district_id if nb else ad.get("dist_id")), "hood": nb.pk if nb else None,
    }
    return {k: v for k, v in values.items() if v not in (None, "", [])}


def prefill(member, pk):
    """Property-form values taken from a queued ad, for «ساخت فایل»."""
    p = access.prospects(member).filter(pk=pk).first()
    if not p:
        return None, {}
    known = access.contacts(member).filter(mobile=p.mobile).first() if p.mobile else None
    ad = dict(p.data or {})
    ad.setdefault("title", p.title)
    values = ad_values(ad, p.neighborhood)
    return p, {**values, "owner_mode": "pick" if known else "new", "owner": known.pk if known else "", "omob": p.mobile,
               "deal": p.deal, "src": p.source, "src_url": p.url, "prospect": p.pk,
               "prov": values.get("prov", ""), "city": values.get("city", ""), "dist": values.get("dist", ""),
               "hood": values.get("hood", "")}
