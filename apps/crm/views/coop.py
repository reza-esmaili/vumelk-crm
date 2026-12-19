"""Co-brokering on personal files.

A personal file is invisible to everyone but its consultant. When it fits
someone else's buyer or tenant, that consultant only sees «a colleague has a
matching file» and can ask to work on it together. If the holder accepts, a
case is opened with the holder in charge, so the owner's details still never
leave them; the commission can be split in the contract as usual.
"""
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.crm import fa as F
from apps.crm.models import Case, CoopRequest, Notification, Property
from apps.crm.services import access, matching
from apps.crm.views.base import toast


def hidden_matches(member, demand, threshold=50):
    """Other consultants' personal files that fit this demand, without anything that identifies them."""
    pool = Property.objects.filter(agency=member.agency, visibility="personal", status__in=Property.MATCHABLE) \
        .exclude(agent=member).select_related("agent", "neighborhood")
    sent = {c.property_id: c for c in CoopRequest.objects.filter(demand=demand, requester=member)}
    out = []
    for m in matching.matches_for_demand(demand, pool):
        if m.score >= threshold:
            out.append({"pid": m.property.pk, "score": m.score, "agent": m.property.agent.name, "region": m.property.region,
                        "size": m.property.size, "rooms": m.property.rooms, "request": sent.get(m.property.pk)})
    return out


@require_POST
@transaction.atomic
def ask(request):
    me = request.member
    d = get_object_or_404(access.demands(me), pk=request.POST.get("demand"))
    p = get_object_or_404(Property, agency=me.agency, visibility="personal", pk=request.POST.get("property"))
    if p.agent_id == me.pk:
        return redirect(f"/files/{p.pk}/")
    m = matching.match(matching.DemandContext(d), p)
    req, created = CoopRequest.objects.get_or_create(
        agency=me.agency, property=p, demand=d, requester=me, defaults={"score": m.score if m else 0})
    if created:
        Notification.objects.create(
            agency=me.agency, member=p.agent, tone="purple", url="/coop/",
            text=f"{me.name} برای متقاضی‌اش درخواست همکاری روی یکی از فایل‌های شخصی شما دارد ({F.fa(req.score)}٪ تطبیق)")
        toast(request, f"درخواست همکاری برای {p.agent.name} فرستاده شد")
    else:
        toast(request, f"درخواست قبلاً فرستاده شده است · {req.get_status_display()}")
    return redirect(f"/demands/{d.pk}/")


def inbox(request):
    me = request.member
    incoming = CoopRequest.objects.filter(agency=me.agency, property__agent=me).select_related(
        "property__neighborhood", "demand__contact", "requester", "case")
    outgoing = CoopRequest.objects.filter(agency=me.agency, requester=me).select_related(
        "property__agent", "property__neighborhood", "demand__contact", "case")
    return render(request, "crm/coop.html", {"incoming": incoming, "outgoing": outgoing})


@require_POST
@transaction.atomic
def answer(request, pk):
    me = request.member
    req = get_object_or_404(CoopRequest, agency=me.agency, property__agent=me, pk=pk, status="pending")
    if request.POST.get("accept"):
        case = Case.objects.filter(demand=req.demand, property=req.property).exclude(stage="closed").first() or \
            Case.objects.create(agency=me.agency, demand=req.demand, property=req.property, agent=me)
        req.status, req.case = "accepted", case
        Notification.objects.create(agency=me.agency, member=req.requester, tone="green", url=f"/cases/{case.pk}/",
                                    text=f"{me.name} درخواست همکاری را پذیرفت · پرونده {case.code} برای متقاضی {req.demand.contact.name}")
        toast(request, f"همکاری پذیرفته شد · پرونده {F.fa(case.code)} با مسئولیت شما باز شد")
    else:
        req.status = "declined"
        Notification.objects.create(agency=me.agency, member=req.requester, tone="neutral", url="/coop/",
                                    text=f"{me.name} درخواست همکاری برای متقاضی {req.demand.contact.name} را نپذیرفت")
        toast(request, "درخواست رد شد")
    req.answered_at = timezone.now()
    req.save()
    return redirect("/coop/")
