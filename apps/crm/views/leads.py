from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.models import Member
from apps.crm import fa as F
from apps.crm.models import Case, Demand, Lead, LeadSource, Notification
from apps.crm.services import access, sms
from apps.crm.views.base import back, dial, find_or_create_contact, roles_of, toast

TABS = [("open", "همه باز"), ("unassigned", "تخصیص‌نیافته"), ("unanswered", "بی‌پاسخ"),
        ("converted", "تبدیل‌شده"), ("spam", "اسپم")]


def _tab_filter(qs, tab):
    return {
        "open": qs.filter(status="open"),
        "unassigned": qs.filter(status="open", assignee__isnull=True),
        "unanswered": qs.filter(status="open", answered=False),
        "converted": qs.filter(status="converted"),
        "spam": qs.filter(status="spam"),
    }[tab]


def inbox(request):
    me = request.member
    if request.GET.get("new"):
        return redirect("/intake/")
    base = access.leads(me)
    tab = request.GET.get("tab", "open")
    if tab not in dict(TABS) or (tab == "unassigned" and not access.can_assign_leads(me)):
        tab = "open"
    q = request.GET.get("q", "").strip()
    src = request.GET.get("src", "all")
    agent = request.GET.get("agent", "all")
    qs = _tab_filter(base, tab)
    if q:
        qe = F.to_en(q)
        qs = qs.filter(Q(name__icontains=q) | Q(mobile__contains=qe) | Q(about__icontains=q))
    if src != "all":
        qs = qs.filter(source=src)
    if agent != "all" and access.level(me, "leads") == "all":
        qs = qs.filter(assignee__isnull=True) if agent == "none" else qs.filter(assignee_id=agent)
    qs = qs.select_related("property", "assignee", "demand").order_by("at")
    sources = {s.key: s for s in LeadSource.objects.filter(agency=me.agency)}
    now = timezone.now()
    items = []
    for l in qs:
        mins = (now - l.at).total_seconds() / 60
        waiting = l.status == "open" and not l.answered
        l.wait_tone = ("red" if mins > 60 else "amber" if mins > 30 else "") if waiting else ""
        l.src = sources.get(l.source)
        contact = find_contact(me.agency, l.mobile)
        l.role = (roles_of(contact) or ["جدید"])[0] if contact else "جدید"
        items.append(l)
    open_qs = base.filter(status="open")
    waits = [(now - l.at).total_seconds() / 60 for l in open_qs.filter(answered=False)]
    avg = round(sum(waits) / len(waits)) if waits else 0
    kpis = [{"key": "open", "label": "سرنخ‌های باز", "value": open_qs.count(), "icon": "inbox", "tone": "green"}]
    if access.can_assign_leads(me):
        kpis.append({"key": "unassigned", "label": "تخصیص‌نیافته", "value": open_qs.filter(assignee__isnull=True).count(),
                     "icon": "alert", "tone": "red"})
    kpis.append({"key": "unanswered", "label": "بی‌پاسخ", "value": open_qs.filter(answered=False).count(), "icon": "phone", "tone": "amber"})
    kpis.append({"key": None, "label": "میانگین انتظار", "value": F.ago(now - timezone.timedelta(minutes=avg)) if avg else "—",
                 "icon": "clock", "tone": "info"})
    tabs = [(k, l, _tab_filter(base, k).count()) for k, l in TABS if k != "unassigned" or access.can_assign_leads(me)]
    src_opts = [s for s in sources.values() if (s.active and not s.deleted) or base.filter(source=s.key).exists()]
    return render(request, "crm/leads.html", {
        "items": items, "tab": tab, "tabs": tabs, "kpis": kpis, "q": q, "src": src, "agent": agent,
        "src_opts": src_opts, "agents": Member.objects.filter(agency=me.agency, role=Member.AGENT, active=True),
    })


def find_contact(agency, mobile):
    from apps.crm.models import Contact
    return Contact.objects.filter(agency=agency, mobile=mobile).first()


def _lead(request, pk):
    return get_object_or_404(access.leads(request.member), pk=pk)


def create(request):
    """Leads are recorded through «ثبت سرنخ و ارجاع» only, so each one reaches a consultant right away."""
    return redirect("/intake/")


@require_POST
def assign(request, pk):
    me = request.member
    if not access.can_assign_leads(me):
        toast(request, "اجازه تخصیص سرنخ به شما داده نشده است", "err")
        return back(request, "/leads/")
    lead = _lead(request, pk)
    agent = get_object_or_404(Member, agency=me.agency, pk=request.POST.get("agent"), active=True)
    lead.assignee = agent
    lead.save(update_fields=["assignee"])
    from apps.crm.services import routing
    from apps.crm.views.routing import _suggestions
    suggestions, _ = _suggestions(me, {"lead": str(lead.pk)})
    routing.record(me.agency, "lead", lead.pk, (lead.demand or lead.property).deal if (lead.demand or lead.property) else "sale",
                   suggestions, agent, me)
    Notification.objects.create(agency=me.agency, member=agent, tone="blue", text=f"سرنخ جدید به شما تخصیص یافت · {lead.name}", url="/leads/")
    if request.POST.get("notify"):
        from apps.crm.models import Contact
        sms.send_template(me.agency, "assign", Contact(first=lead.name, mobile=agent.mobile), member=me)
    toast(request, f"{lead.name} به {agent.name} تخصیص یافت")
    return back(request, "/leads/")


def lead_to_demand(lead, member):
    """Creates (or reuses) the contact and a demand file pre-filled from the ad the lead came from."""
    contact, _ = find_or_create_contact(lead.agency, lead.name, lead.mobile, member)
    p = lead.property
    agent = lead.assignee or (p.agent if p else None) or member
    d = Demand.objects.create(
        agency=lead.agency, contact=contact, agent=agent, deal=p.deal if p else "sale", source=lead.source,
        budget_min=round(p.price * 0.85 / 1e8) * int(1e8) if p and p.deal == "sale" and p.price else None,
        budget_max=round(p.price * 1.05 / 1e8) * int(1e8) if p and p.deal == "sale" and p.price else None,
        deposit_max=p.deposit if p and p.deal == "rent" else None, rent_max=p.rent if p and p.deal == "rent" else None,
        size_min=round(p.size * 0.85) if p else 60, size_max=round(p.size * 1.15) if p else 150,
        rooms_min=max(1, p.rooms - 1) if p else 1,
    )
    if p and p.city_id:
        if p.neighborhood_id:
            d.neighborhoods.add(p.neighborhood)
        if p.district_id:
            d.districts.add(p.district)
        d.city = p.city
        d.province = d.city.province
        d.save(update_fields=["city", "province"])
    lead.status, lead.demand = "converted", d
    lead.assignee = lead.assignee or agent
    lead.save()
    return d


@require_POST
def convert(request, pk):
    lead = _lead(request, pk)
    d = lead_to_demand(lead, request.member)
    toast(request, f"فایل متقاضی {F.fa(d.code)} ساخته شد · خواسته‌ها را تکمیل کنید", act_url=f"/demands/{d.pk}/edit/",
          act_label="تکمیل خواسته‌ها")
    return back(request, "/leads/")


@require_POST
def make_case(request, pk):
    lead = _lead(request, pk)
    d = lead_to_demand(lead, request.member)
    if not lead.property:
        toast(request, f"متقاضی {F.fa(d.code)} ساخته شد · آگهی مرتبط ندارد", act_url=f"/demands/{d.pk}/", act_label="مشاهده")
        return back(request, "/leads/")
    c = Case.objects.create(agency=lead.agency, demand=d, property=lead.property, agent=d.agent)
    toast(request, f"پرونده {F.fa(c.code)} ساخته شد", act_url=f"/cases/{c.pk}/", act_label="مشاهده")
    return back(request, "/leads/")


@require_POST
def spam(request, pk):
    lead = _lead(request, pk)
    lead.status = "open" if lead.status == "spam" else "spam"
    lead.save(update_fields=["status"])
    toast(request, "به صندوق برگشت" if lead.status == "open" else f"{lead.name} اسپم شد",
          act_url="/leads/?tab=spam" if lead.status == "spam" else "", act_label="مشاهده اسپم‌ها")
    return back(request, "/leads/")


@require_POST
def call(request, pk):
    """One-click call: logs the access and hands the dialer a tel: link."""
    lead = _lead(request, pk)
    lead.answered = True
    lead.save(update_fields=["answered"])
    access.log(request.member, "call", f"{lead.name} · سرنخ")
    return dial(request, lead.mobile)
