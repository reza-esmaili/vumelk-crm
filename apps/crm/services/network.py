"""The network of agencies: files one agency opens to consultants of the others.

Everywhere else in the CRM a query starts from the member's agency. This is
the one place data crosses that line, so the rules are kept here:

- An agency takes part only after its manager accepts the terms, and sees
  nothing before that.
- A file reaches another agency only as card(): a list of allowed fields. The
  Property itself never goes to a template, so a field added to the model
  later stays private until someone adds it there. Free text is left out
  (title, description), since people write phone numbers in it.
- The map uses the centre of the neighborhood, never the file's own point.
- A match score is worked out without the floor price, or a few test demands
  would show what the owner would really accept.
- Each side keeps its own client. On acceptance the case opens in the holder's
  agency against a stand-in demand naming the colleague, so the buyer's name
  and number stay in their agency as the owner's stay in the holder's. All the
  two consultants exchange is each other's mobile.
"""
import copy
import datetime as dt
import logging
import math

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.crm import fa as F
from apps.crm.models import Case, Contact, Demand, NetworkMatch, NetworkMembership, NetworkRequest, Notification, Property
from apps.crm.services import access, matching, places

log = logging.getLogger("apps.network")
TERMS_VERSION = 1
TERMS = [
    "فایل‌هایی که با سطح دید «شبکه همکاری» ثبت می‌کنید برای مشاوران همه آژانس‌های عضو در سراسر کشور دیده می‌شوند: نوع، متراژ، خواب، قیمت اعلامی، محله، عکس‌ها، نام آژانس و نام مشاور.",
    "نام و شماره مالک، آدرس دقیق، نقطه روی نقشه، کف قیمت، توضیحات و یادداشت‌ها به هیچ آژانس دیگری نشان داده نمی‌شود.",
    "پیش از گذاشتن فایل در شبکه، از مالک برای انتشار مشخصات و عکس‌های ملک اجازه می‌گیرید.",
    "با پذیرش درخواست همکاری، شماره موبایل دو مشاور برای هماهنگی به یکدیگر نشان داده می‌شود. مشخصات مالک نزد مشاور صاحب فایل و مشخصات مشتری نزد مشاور درخواست‌دهنده می‌ماند.",
    "تقسیم کمیسیون توافقی است و بین دو آژانس تعیین می‌شود. ویوملک طرف این توافق نیست.",
    "استفاده از اطلاعات شبکه برای تماس مستقیم با مالک یا مشتری طرف مقابل، یا کپی فایل‌ها، مجاز نیست و می‌تواند به قطع عضویت منجر شود.",
    "مدیر آژانس هر زمان می‌تواند از شبکه خارج شود. با خروج، فایل‌های آژانس از شبکه برداشته می‌شوند.",
]
MATCH_MIN = 70
MATCH_SCAN = 300
MAX_PINS = 500
REQUESTS_PER_DAY = 30
PIN_LOOKUPS = 12
NOTE_MAX = 300


class NetworkError(Exception):
    """The message is shown to the user."""


# ── membership ──

def _live():
    return Q(left_at__isnull=True, terms_version__gte=TERMS_VERSION)


def is_member(agency):
    return NetworkMembership.objects.filter(_live(), agency=agency).exists()


def join(member):
    access.require_manager(member)
    NetworkMembership.objects.update_or_create(agency=member.agency, defaults={
        "terms_version": TERMS_VERSION, "accepted_by": member, "accepted_at": timezone.now(), "left_at": None})
    access.log(member, "network", "پذیرش قوانین شبکه همکاران", f"نسخه {TERMS_VERSION}")


@transaction.atomic
def leave(member):
    access.require_manager(member)
    agency = member.agency
    NetworkMembership.objects.filter(agency=agency).update(left_at=timezone.now())
    Property.objects.filter(agency=agency, visibility="network").update(visibility="agency")
    open_ = NetworkRequest.objects.filter(Q(holder_agency=agency) | Q(requester_agency=agency), status="pending")
    for req in open_.select_related("requester", "property__agent"):
        other = req.requester if req.holder_agency_id == agency.pk else req.property.agent
        _notify(other, "neutral", f"درخواست همکاری روی فایل {F.fa(req.property.code)} لغو شد: آژانس طرف مقابل از شبکه خارج شد", "/network/requests/")
    open_.update(status="canceled", answered_at=timezone.now())
    access.log(member, "network", "خروج از شبکه همکاران")


# ── what other agencies may see ──

def listings():
    live = Q(agency__network__left_at__isnull=True, agency__network__terms_version__gte=TERMS_VERSION)
    return Property.objects.filter(live, visibility="network", status__in=Property.MATCHABLE, agent__active=True) \
        .select_related("agency", "agent", "city", "neighborhood").prefetch_related("photos").order_by("-updated_at", "-id")


def _price(p):
    if p.deal == "sale":
        return F.money(p.price) if p.price else "توافقی"
    if p.deposit and p.rent:
        return f"ودیعه {F.money(p.deposit)} · اجاره {F.money(p.rent)}"
    if p.deposit or p.rent:
        return f"ودیعه {F.money(p.deposit)}" if p.deposit else f"اجاره {F.money(p.rent)}"
    return "توافقی"


def card(p, member):
    """All another agency may know about a file."""
    kind = p.get_estate_type_display()
    hood = p.neighborhood.name if p.neighborhood_id else ""
    city = p.city.name if p.city_id else ""
    return {"id": p.pk, "url": f"/network/{p.pk}/", "code": p.code, "deal": p.deal, "deal_label": p.get_deal_display(), "kind": kind,
            "size": p.size, "rooms": p.rooms, "price": _price(p), "hood": hood, "city": city,
            "title": f"{kind} {F.fa(p.size)} متری {hood or city}".strip(), "photos": [x.image.url for x in p.photos.all()],
            "agency": p.agency.name, "agent": p.agent.name, "own": p.agency_id == member.agency_id, "updated_at": p.updated_at}


def pins(properties, member):
    """Map pins near the centre of each neighborhood. The spread only keeps
    the files of one neighborhood apart; it depends on nothing but the id."""
    budget, out = [PIN_LOOKUPS], []
    for p in properties[:MAX_PINS]:
        point = places.center(p, budget)
        if not point:
            continue
        c = card(p, member)
        angle = p.pk * 2.4
        reach = 0.0016 * (1 + p.pk % 3)
        out.append({"url": c["url"], "lat": round(point[0] + reach * math.sin(angle), 6), "lng": round(point[1] + reach * math.cos(angle), 6),
                    "approx": True, "deal": c["deal"], "label": f"{c['kind']} · {c['price']}", "kind": f"{c['kind']} · {c['deal_label']}",
                    "price": c["price"], "facts": f"{F.fa(c['size'])} متر · {F.fa(c['rooms'])} خواب", "region": c["hood"], "status": c["agency"],
                    "tone": "outline", "title": c["title"], "photo": c["photos"][0] if c["photos"] else "", "code": c["code"], "agent": c["agent"]})
    return out


def score(ctx, p):
    """Match score from what the holder publishes, never the floor price."""
    public = copy.copy(p)
    public.floor_price = None
    m = matching.match(ctx, public)
    return m.score if m else 0


def demands_for(member, p):
    """The member's own open demands that could take this file, best first."""
    rows = [{"id": d.pk, "code": d.code, "name": d.contact.name, "score": score(matching.DemandContext(d), p)}
            for d in access.demands(member).filter(status="active", deal=p.deal)[:MATCH_SCAN]]
    return sorted(rows, key=lambda r: -r["score"])


# ── requests ──

def _notify(member, tone, text, url):
    Notification.objects.create(agency=member.agency, member=member, tone=tone, text=text[:200], url=url)


def can_request(member):
    return access.level(member, "network") == "request"


@transaction.atomic
def ask(member, p, demand, note=""):
    """Sends a request; returns (request, created). The holder learns the
    colleague's name and agency, and nothing about their client."""
    if p.agency_id == member.agency_id:
        raise NetworkError("این فایل متعلق به آژانس خود شماست")
    if not can_request(member):
        raise NetworkError("اجازه درخواست همکاری ندارید")
    if demand.deal != p.deal:
        raise NetworkError("نوع معامله متقاضی با این فایل یکی نیست")
    since = timezone.now() - dt.timedelta(days=1)
    if NetworkRequest.objects.filter(requester=member, created_at__gte=since).count() >= REQUESTS_PER_DAY:
        raise NetworkError("سقف درخواست‌های امروز شما پر شده است؛ فردا دوباره امتحان کنید")
    req, created = NetworkRequest.objects.get_or_create(property=p, demand=demand, defaults={
        "holder_agency": p.agency, "requester_agency": member.agency, "requester": member,
        "score": score(matching.DemandContext(demand), p), "note": note[:NOTE_MAX]})
    if not created and req.status != "canceled":
        return req, False
    if not created:
        req.status, req.note, req.requester, req.answered_at = "pending", note[:NOTE_MAX], member, None
        req.created_at = timezone.now()
        req.save()
    _notify(p.agent, "purple", f"{member.name} از آژانس {member.agency.name} برای فایل {F.fa(p.code)} شما درخواست همکاری داد ({F.fa(req.score)}٪ تطبیق)", "/network/requests/")
    access.log(member, "network", f"درخواست همکاری روی فایل {p.code}", p.agency.name)
    return req, True


def incoming(member):
    qs = NetworkRequest.objects.filter(holder_agency=member.agency).select_related("property__neighborhood", "property__agent", "requester", "requester_agency", "case")
    return qs if member.is_manager else qs.filter(property__agent=member)


def outgoing(member):
    qs = NetworkRequest.objects.filter(requester_agency=member.agency).select_related("property__neighborhood", "property__agent", "holder_agency", "demand__contact", "requester")
    return qs if member.is_manager else qs.filter(requester=member)


def pending_count(member):
    return incoming(member).filter(status="pending").count()


def _stand_in(req):
    """The holder's side of the deal: the colleague stands where the client
    would. Inactive, so it is matched and counted nowhere."""
    p, r = req.property, req.requester
    contact, _ = Contact.objects.get_or_create(agency=p.agency, mobile=r.mobile, defaults={
        "first": "همکار شبکه", "last": f"{r.name} · {req.requester_agency.name}"[:80], "personal_of": p.agent})
    return Demand.objects.create(agency=p.agency, contact=contact, agent=p.agent, deal=p.deal, city=p.city, status="inactive", source="network",
                                 note="متقاضی نزد مشاور همکار است و مشخصاتش در این آژانس ثبت نمی‌شود.")


@transaction.atomic
def answer(member, pk, accept, commission=""):
    req = incoming(member).select_for_update(of=("self",)).filter(pk=pk, status="pending").first()
    if not req:
        raise NetworkError("این درخواست دیگر در انتظار پاسخ نیست")
    p = req.property
    now = timezone.now()
    if accept:
        if not listings().filter(pk=p.pk).exists():
            raise NetworkError("این فایل دیگر در شبکه نیست؛ ابتدا آن را به شبکه برگردانید یا درخواست را رد کنید")
        req.case = Case.objects.create(agency=p.agency, demand=_stand_in(req), property=p, agent=p.agent)
        req.status, req.commission = "accepted", commission[:NOTE_MAX]
        p.log.create(by=member, text=f"همکاری شبکه با {req.requester.name} از {req.requester_agency.name} · پرونده {req.case.code}"[:200])
        _notify(req.requester, "green", f"{p.agent.name} از آژانس {p.agency.name} درخواست همکاری روی فایل {F.fa(p.code)} را پذیرفت", "/network/requests/")
    else:
        req.status = "declined"
        _notify(req.requester, "neutral", f"درخواست همکاری روی فایل {F.fa(p.code)} پذیرفته نشد", "/network/requests/")
    req.answered_at = now
    req.save()
    access.log(member, "network", f"{'پذیرش' if accept else 'رد'} درخواست همکاری فایل {p.code}", req.requester_agency.name)
    return req


@transaction.atomic
def cancel(member, pk):
    req = outgoing(member).select_for_update(of=("self",)).filter(pk=pk, status="pending").first()
    if not req:
        raise NetworkError("این درخواست دیگر در انتظار پاسخ نیست")
    req.status, req.answered_at = "canceled", timezone.now()
    req.save()
    return req


# ── matches across agencies ──

def _tell(p, demand, value):
    _, created = NetworkMatch.objects.get_or_create(property=p, demand=demand, defaults={"score": value})
    if created:
        _notify(demand.agent, "purple", f"یک فایل شبکه همکاران با متقاضی {demand.contact.name} {F.fa(value)}٪ تطبیق دارد", f"/network/{p.pk}/?demand={demand.pk}")
    return created


def _wants_news(demand):
    return demand.agent.active and access.level(demand.agent, "network") != "none"


def on_property_change(p):
    """Tells consultants of other agencies about a file that fits their client."""
    if not listings().filter(pk=p.pk).exists():
        return 0
    live = Q(agency__network__left_at__isnull=True, agency__network__terms_version__gte=TERMS_VERSION)
    demands = Demand.objects.filter(live, status="active", deal=p.deal, city_id=p.city_id).exclude(agency_id=p.agency_id) \
        .select_related("agent__agency", "contact")[:MATCH_SCAN]
    told = 0
    for d in demands:
        value = score(matching.DemandContext(d), p)
        if value >= MATCH_MIN and _wants_news(d):
            told += _tell(p, d, value)
    return told


def on_demand_change(demand):
    """The same from the other side, for a demand saved after the file."""
    if demand.status != "active" or not is_member(demand.agency) or not _wants_news(demand):
        return 0
    ctx = matching.DemandContext(demand)
    told = 0
    for p in listings().filter(deal=demand.deal, city_id=demand.city_id).exclude(agency_id=demand.agency_id)[:MATCH_SCAN]:
        value = score(ctx, p)
        if value >= MATCH_MIN:
            told += _tell(p, demand, value)
    return told


def safely(fn, target):
    """News about a match never stops the save it followed."""
    try:
        return fn(target)
    except Exception:
        log.exception("network match failed")
        return 0
