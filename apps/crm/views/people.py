"""Contacts, contracts, global search, notifications."""
from datetime import timedelta

from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.crm import fa as F
from apps.crm.models import Contact, Lead, Notification
from apps.crm.services import access, pipeline
from apps.crm.views.base import PERIODS, ROLE_TONE, back, dial, fail, ok, period, roles_of, toast


def contacts_list(request):
    me = request.member
    q = request.GET.get("q", "").strip()
    role = request.GET.get("role", "all")
    qs = access.contacts(me).annotate(n_files=Count("owned", distinct=True), n_dem=Count("demands", distinct=True))
    if q:
        qs = qs.filter(Q(first__icontains=q) | Q(last__icontains=q) | Q(mobile__contains=F.to_en(q)))
    if role == "owner":
        qs = qs.filter(n_files__gt=0)
    elif role == "demand":
        qs = qs.filter(n_dem__gt=0)
    lead_mobiles = set(Lead.objects.filter(agency=me.agency).values_list("mobile", flat=True))
    rows = []
    for c in qs:
        roles = (["مالک"] if c.n_files else []) + (["متقاضی"] if c.n_dem else []) + (["سرنخ"] if c.mobile in lead_mobiles else [])
        if role == "lead" and "سرنخ" not in roles:
            continue
        n_cases = sum(d.cases.count() for d in c.demands.all()) if c.n_dem else 0
        rows.append({"c": c, "roles": [(r, ROLE_TONE[r]) for r in roles], "n_cases": n_cases, "masked": F.mask(c.mobile)})
    return render(request, "crm/contacts_list.html", {"rows": rows, "q": q, "role": role})


def contact_detail(request, pk):
    me = request.member
    c = get_object_or_404(access.contacts(me), pk=pk)
    props = access.properties(me).filter(owner=c)
    demands = access.demands(me).filter(contact=c)
    cases = access.cases(me).filter(demand__contact=c)
    smap = pipeline.stage_map(me.agency)
    cases = list(cases)
    for x in cases:
        x.st = smap.get(x.stage)
    leads = Lead.objects.filter(agency=me.agency, mobile=c.mobile)
    if request.method == "POST" and "note" in request.POST:
        c.note = request.POST["note"].strip()
        c.save(update_fields=["note"])
        toast(request, "یادداشت ذخیره شد")
        return redirect(f"/contacts/{c.pk}/")
    return render(request, "crm/contact_detail.html", {
        "c": c, "roles": [(r, ROLE_TONE.get(r, "neutral")) for r in roles_of(c)], "masked": F.mask(c.mobile),
        "props": props, "demands": demands, "cases": cases, "leads": leads, "can_reveal": access.can_reveal(me),
    })


@require_POST
def contact_reveal(request, pk):
    me = request.member
    c = get_object_or_404(access.contacts(me), pk=pk)
    if not access.can_reveal(me) and c.personal_of_id != me.pk:
        return fail("دسترسی ندارید", 403)
    reason = request.POST.get("reason", "").strip()
    if not reason:
        return fail("دلیل را انتخاب کنید")
    access.log(me, "reveal", c.name, reason)
    return ok(mobile=F.fmob(c.mobile))


@require_POST
def contact_call(request, pk):
    c = get_object_or_404(access.contacts(request.member), pk=pk)
    access.log(request.member, "call", c.name)
    return dial(request, c.mobile)


def contact_lookup(request):
    """Duplicate detection by mobile while typing in forms."""
    m = F.to_en(request.GET.get("mobile", "")).strip()
    c = access.contacts(request.member).filter(mobile=m).first() if len(m) == 11 else None
    if not c:
        return JsonResponse({"found": False})
    return JsonResponse({"found": True, "id": c.pk, "name": c.name, "roles": roles_of(c)})


def contracts_list(request):
    me = request.member
    access.require(me, "contracts")
    days = period(request)
    since = timezone.now() - timedelta(days=days)
    rows = list(access.contracts(me).filter(date__gte=since))
    total = sum(k.commission for k in rows)
    mine = sum(s.amount for k in rows for s in k.shares.all() if s.member_id == me.id)
    return render(request, "crm/contracts.html", {"rows": rows, "total": total, "mine": mine, "periods": PERIODS, "period": days})


def search(request):
    """Live global search over contacts, files, demands and cases."""
    me = request.member
    q = request.GET.get("q", "").strip()
    if len(q) < 2:
        return JsonResponse({"groups": []})
    qe = F.to_en(q)
    num = "".join(ch for ch in qe if ch.isdigit())
    groups = []
    cs = access.contacts(me).filter(Q(first__icontains=q) | Q(last__icontains=q) | Q(mobile__contains=qe))[:5]
    if cs:
        groups.append({"label": "مخاطبان", "items": [{"t": c.name, "s": F.mask(c.mobile), "href": f"/contacts/{c.pk}/"} for c in cs]})
    # a code is searched as typed, in whatever format the agency gives it (services/numbering.py)
    by_code = Q(code__icontains=qe) if num else Q(pk__in=[])
    pq = Q(title__icontains=q) | by_code
    ps = access.properties(me).filter(pq)[:5]
    if ps:
        groups.append({"label": "فایل‌های ملک", "items": [{"t": p.title, "s": F.fa(p.code), "href": f"/files/{p.pk}/"} for p in ps]})
    ds = access.demands(me).filter(Q(contact__first__icontains=q) | Q(contact__last__icontains=q) | by_code)[:5]
    if ds:
        groups.append({"label": "متقاضیان", "items": [{"t": d.contact.name, "s": F.fa(d.code), "href": f"/demands/{d.pk}/"} for d in ds]})
    if access.can_see(me, "cases"):
        cq = Q(demand__contact__first__icontains=q) | Q(demand__contact__last__icontains=q) | Q(property__title__icontains=q)
        cq |= by_code
        xs = access.cases(me).filter(cq)[:5]
        if xs:
            groups.append({"label": "پرونده‌ها", "items": [{"t": f"{c.demand.contact.name} ← {c.property.title}", "s": F.fa(c.code),
                                                            "href": f"/cases/{c.pk}/"} for c in xs]})
    return JsonResponse({"groups": groups})


def _notifs(member):
    return Notification.objects.filter(agency=member.agency).filter(Q(member__isnull=True) | Q(member=member))


def notifications(request):
    me = request.member
    items = list(_notifs(me)[:50])
    if request.GET.get("format") == "json":
        return JsonResponse({"items": [{"id": n.id, "tone": n.tone, "text": n.text, "url": n.url, "read": n.read,
                                        "ago": F.ago(n.at)} for n in items[:15]]})
    return render(request, "crm/notifications.html", {"items": items})


def live(request):
    """Polled by open pages (static/js/app.js): has anything changed since v?

    Cheap on purpose: one row read when nothing changed, a few counts when it did.
    """
    from apps.crm.context_processors import MOBILE_NAV, NAV, counts
    me = request.member
    v = me.agency.live_version
    try:
        since = int(request.GET.get("v", -1))
        after = int(request.GET.get("n", 0))
    except ValueError:
        since, after = -1, 0
    if since == v:
        return JsonResponse({"v": v, "same": True})
    c = counts(me)
    shown = {x[0] for x in MOBILE_NAV}
    c["more"] = sum(c.get(key, 0) for key, *_ in NAV if key not in shown and access.can_see(me, key))
    new = [{"id": n.id, "tone": n.tone, "text": n.text, "url": n.url}
           for n in _notifs(me).filter(read=False, id__gt=after).order_by("-id")[:3]]
    last = _notifs(me).order_by("-id").values_list("id", flat=True).first() or 0
    return JsonResponse({"v": v, "counts": c, "notifs": new, "last": last})


@require_POST
def notifications_read(request):
    qs = _notifs(request.member).filter(read=False)
    if request.POST.get("id"):
        qs = qs.filter(pk=request.POST["id"])
    qs.update(read=True)
    return back(request, "/notifications/") if not request.headers.get("x-requested-with") else ok()


def panel(request):
    """«پنل ویوملک» in the header: into the Vumelk panel with a one-time ticket, no second sign-in."""
    from django.conf import settings
    from apps.integrations.vumelk import VumelkError, client
    url = settings.VUMELK["PANEL_URL"]
    if settings.VUMELK["MODE"] != "mock":
        try:
            url = client().sso_ticket(request.member, request.GET.get("next") or "/")
        except VumelkError:
            pass
    return render(request, "crm/panel.html", {"url": url})
