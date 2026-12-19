from datetime import timedelta

from django.db.models import Exists, OuterRef
from django.shortcuts import render
from django.utils import timezone

from apps.crm import fa as F
from apps.crm.models import Activity, ActivityType, Lead, LeadSource, Property
from apps.crm.services import access, pipeline
from apps.crm.views.base import PERIODS, RATE_TIP, period, period_stats
from apps.crm.views.reports import manager_stats

ATYPE = {"call": ("info", "phone"), "follow": ("amber", "repeat"), "visit": ("green", "visit"),
         "inspection": ("purple", "clip"), "negotiate": ("purple", "swap"), "note": ("neutral", "pen"), "sms": ("neutral", "msg")}


def stale_files(qs):
    cutoff = timezone.now() - timedelta(days=30)
    return qs.filter(status__in=Property.OPEN_STATUSES, updated_at__lt=cutoff).order_by("updated_at")


def home(request):
    me = request.member
    ag = me.agency
    days = period(request)
    now = timezone.now()
    tomorrow = F.start_of_day(F.today() + timedelta(days=1))
    hr = timezone.localtime().hour
    greet = ("صبح بخیر" if hr < 12 else "روز بخیر" if hr < 17 else "عصر بخیر") + "، " + me.first_name
    if me.is_manager:
        greet += " · نمای کلی آژانس"

    open_cases = access.cases(me).exclude(stage__in=["contract", "closed"])
    if me.is_secretary:
        since = now - timedelta(days=days)
        kpis = [
            {"label": "سرنخ تخصیص‌نیافته", "val": Lead.objects.filter(agency=ag, status="open", assignee__isnull=True).count(),
             "sub": "منتظر دسته‌بندی", "href": "/leads/?tab=unassigned"},
            {"label": "فایل ثبت‌شده", "val": Property.objects.filter(agency=ag, created_at__gte=since).count(),
             "sub": f"در {F.fa(days)} روز اخیر", "href": "/files/"},
            {"label": "نیازمند تکمیل", "val": Property.objects.filter(agency=ag, needs_completion=True).count(),
             "sub": "ثبت‌شده مستقیم در سایت", "href": "/files/?needs=1"},
        ]
    else:
        st = period_stats(ag, days, None if me.is_manager else me)
        kpis = [
            {"label": "پرونده فعال", "val": open_cases.count(), "sub": "همه مراحل باز", "href": "/cases/"},
            {"label": "قرارداد", "val": st["contracts"], "sub": f"در {F.fa(days)} روز اخیر", "href": "/contracts/"},
            {"label": "نرخ تبدیل", "val": F.fa(st["rate"]) + "٪", "raw": True,
             "sub": f"{F.fa(st['contracts'])} از {F.fa(st['closed'])} پرونده بسته‌شده", "href": "/cases/", "tip": RATE_TIP},
        ]

    labels = dict(ActivityType.objects.filter(agency=ag).values_list("key", "label"))
    tasks = []
    for a in access.activities(me).filter(status="planned", at__lt=tomorrow).select_related("property__neighborhood", "case__property__neighborhood"):
        c = a.case
        who = c.demand.contact if c else None
        p = c.property if c else a.property
        late = a.at < now
        tone, icon = ATYPE.get(a.type, ("neutral", "pen"))
        tasks.append({
            "a": a, "late": late, "tone": tone, "icon": icon, "who": who, "case": c, "prop": p,
            "time": F.rel(a.at) if F.day_diff(a.at) < 0 else F.hm(a.at),
            "title": labels.get(a.type, a.title) + (f" · {who.name}" if who else ""),
            "sub": ("عقب‌افتاده · " if late else "") + (f"{F.fa(p.code)} {p.region}" if p else "")
                   + (f" · {a.agent.name}" if me.is_manager else ""),
            "href": f"/cases/{c.pk}/" if c else (f"/files/{p.pk}/" if p else "/calendar/"),
        })

    if me.is_agent:
        leads = Lead.objects.filter(agency=ag, assignee=me, status="open", answered=False)
    else:
        leads = Lead.objects.filter(agency=ag, status="open", assignee__isnull=True)
    leads = list(leads.select_related("property").order_by("at"))
    src_labels = dict(LeadSource.objects.filter(agency=ag).values_list("key", "label"))
    for l in leads:
        l.src_label = src_labels.get(l.source, l.source)
        m = (now - l.at).total_seconds() / 60
        l.wait_tone = "red" if m > 60 else "amber" if m > 30 else ""

    if me.is_secretary:
        c3_title, c3_empty = "فایل‌های نیازمند تکمیل", "فایل ناقصی نیست."
        c3 = [{"title": f"{F.fa(p.code)} · {p.title}", "sub": f"ثبت مستقیم در سایت · {p.agent.name}",
               "href": f"/files/{p.pk}/", "act_label": "تکمیل", "act_href": f"/files/{p.pk}/edit/"}
              for p in access.properties(me).filter(needs_completion=True).select_related("agent")]
    else:
        c3_title, c3_empty = "پرونده بدون قدم بعدی", "همه پرونده‌های باز قدم بعدی دارند."
        planned = Activity.objects.filter(case=OuterRef("pk"), status="planned")
        smap = pipeline.stage_map(ag)
        c3 = [{"title": f"{c.demand.contact.name} ← {F.fa(c.property.code)}",
               "sub": f"{c.property.region} · مرحله: {smap[c.stage].label if c.stage in smap else c.stage}",
               "href": f"/cases/{c.pk}/", "case": c}
              for c in open_cases.annotate(has_next=Exists(planned)).filter(has_next=False)]

    props = Property.objects.filter(agency=ag).exclude(access.others_personal(me))
    if me.is_agent:
        props = props.filter(agent=me)
    stale = list(stale_files(props).select_related("agent"))
    for p in stale:
        p.days = (now - p.updated_at).days

    ctx = {
        "date": F.full(now), "greet": greet, "periods": PERIODS, "period": days, "kpis": kpis,
        "t1": "بازدیدهای کارشناسی" if me.is_secretary else "کارهای امروز", "tasks": tasks,
        "t2": "سرنخ‌های بی‌پاسخ" if me.is_agent else "سرنخ‌های تخصیص‌نیافته", "leads": leads[:4], "lead_count": len(leads),
        "c3_title": c3_title, "c3": c3, "c3_empty": c3_empty, "stale": stale,
    }
    if me.is_manager:
        ctx["rp"] = manager_stats(ag, days)
    return render(request, "crm/home.html", ctx)
