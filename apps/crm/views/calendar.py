import datetime as dt
import math

import jdatetime
from django.shortcuts import render
from django.utils import timezone

from apps.crm import fa as F
from apps.crm.models import Activity, ActivityType, Case
from apps.crm.services import access
from apps.crm.views.home import ATYPE

H0, H1 = 7, 22  # hours always shown in day/week views; widened for anything earlier or later
SHORT = 45  # minutes: shorter events show one line


def _layout(events):
    """Side-by-side columns for overlapping events (like the design's day view)."""
    events.sort(key=lambda e: e["start"])
    groups, cur, end = [], [], None
    for e in events:
        if cur and e["start"] >= end:
            groups.append(cur)
            cur, end = [], None
        cur.append(e)
        end = max(end or e["end"], e["end"])
    if cur:
        groups.append(cur)
    for g in groups:
        cols = []
        for e in g:
            for i, last in enumerate(cols):
                if last <= e["start"]:
                    cols[i] = e["end"]
                    e["col"] = i
                    break
            else:
                e["col"] = len(cols)
                cols.append(e["end"])
        for e in g:
            e["ncol"] = len(cols)
    return events


def _event(a, labels, now):
    t = timezone.localtime(a.at)
    start = t.hour * 60 + t.minute
    tone, icon = ATYPE.get(a.type, ("neutral", "pen"))
    who = a.case.demand.contact.name if a.case_id else ""
    late = a.status == "planned" and a.at < now
    label = labels.get(a.type, a.title)
    if a.case_id:
        ref, ref_icon = f"پرونده {F.fa(a.case.code)}", "kanban"
    elif a.property_id:
        ref, ref_icon = f"فایل {F.fa(a.property.code)}", "building"
    else:
        ref, ref_icon = "", ""
    return {"a": a, "start": start, "end": start + max(a.duration, 20), "tone": tone, "icon": icon,
            "label": label, "who": who, "time": F.hm(t), "end_time": F.hm(t + dt.timedelta(minutes=a.duration)),
            "date": F.full(t.date()), "late": late, "short": a.duration < SHORT,
            "status": "عقب‌افتاده" if late else a.get_status_display(),
            "status_tone": "red" if late else Activity.STATUS_TONES.get(a.status, "neutral"),
            "subtitle": a.title if a.title and a.title != label else "", "ref": ref, "ref_icon": ref_icon,
            "href": f"/cases/{a.case_id}/" if a.case_id else (f"/files/{a.property_id}/" if a.property_id else "")}


def _place(evs, h0, h1):
    """Position within the visible hours, as a share of the column."""
    span = (h1 - h0) * 60
    for e in evs:
        e["top"] = (e["start"] - h0 * 60) / span * 100
        e["height"] = (e["end"] - e["start"]) / span * 100


def calendar(request):
    me = request.member
    now = timezone.now()
    mode = request.GET.get("mode", request.session.get("cal_mode", "week"))
    if mode not in ("day", "week", "month", "agenda"):
        mode = "week"
    request.session["cal_mode"] = mode
    try:
        day = dt.date.fromisoformat(request.GET.get("d", ""))
    except ValueError:
        day = F.today()
    labels = dict(ActivityType.objects.filter(agency=me.agency).values_list("key", "label"))
    acts = access.activities(me).exclude(status="canceled").select_related("case__demand__contact", "property", "agent")
    ctx = {"mode": mode, "day": day, "today": F.today(), "show_agent": access.level(me, "activities") != "own",
           "labels": labels, "legend": [(k, labels.get(k, k), ATYPE[k][0]) for k in ("call", "follow", "visit", "inspection", "negotiate")]}

    if mode in ("day", "week"):
        if mode == "day":
            days = [day]
            prev, nxt = day - dt.timedelta(days=1), day + dt.timedelta(days=1)
            title = F.full(day)
        else:
            j = jdatetime.date.fromgregorian(date=day)
            start = day - dt.timedelta(days=j.weekday())  # Saturday
            days = [start + dt.timedelta(days=i) for i in range(7)]
            prev, nxt = start - dt.timedelta(days=7), start + dt.timedelta(days=7)
            title = f"{F.d_m(days[0])} تا {F.d_m_y(days[-1])}"
        lo, hi = F.start_of_day(days[0]), F.start_of_day(days[-1] + dt.timedelta(days=1))
        evs = [_event(a, labels, now) for a in acts.filter(at__gte=lo, at__lt=hi)]
        # an early or late appointment widens the grid instead of falling off it
        h0 = min([H0] + [e["start"] // 60 for e in evs])
        h1 = min(24, max([H1] + [math.ceil(e["end"] / 60) for e in evs]))
        _place(evs, h0, h1)
        cols = []
        for d in days:
            items = _layout([e for e in evs if timezone.localtime(e["a"].at).date() == d])
            cols.append({"date": d, "wd": F.weekday(d), "dm": F.d_m(d), "today": d == F.today(),
                         "fri": jdatetime.date.fromgregorian(date=d).weekday() == 6, "items": items})
        now_l = timezone.localtime(now)
        ctx.update(cols=cols, prev=prev, next=nxt, title=title, h0=h0, h1=h1, hours=list(range(h0, h1)),
                   now_top=(now_l.hour * 60 + now_l.minute - h0 * 60) / ((h1 - h0) * 60) * 100)
    elif mode == "month":
        j = jdatetime.date.fromgregorian(date=day)
        first = jdatetime.date(j.year, j.month, 1).togregorian()
        nm = jdatetime.date(j.year + (j.month == 12), j.month % 12 + 1, 1).togregorian()
        pm_j = jdatetime.date(j.year - (j.month == 1), (j.month - 2) % 12 + 1, 1)
        start = first - dt.timedelta(days=jdatetime.date.fromgregorian(date=first).weekday())
        cells = []
        lo, hi = F.start_of_day(start), F.start_of_day(start + dt.timedelta(days=42))
        evs = list(acts.filter(at__gte=lo, at__lt=hi))
        for i in range(42):
            d = start + dt.timedelta(days=i)
            if i >= 35 and d >= nm:
                break
            items = [_event(a, labels, now) for a in evs if timezone.localtime(a.at).date() == d]
            cells.append({"date": d, "n": F.fa(jdatetime.date.fromgregorian(date=d).day), "in": first <= d < nm,
                          "today": d == F.today(), "fri": i % 7 == 6, "items": items[:3], "more": max(0, len(items) - 3)})
        ctx.update(cells=cells, prev=pm_j.togregorian(), next=nm, title=F.month_year(day), wds=F.WEEKDAYS)
    else:
        lo = F.start_of_day(day)
        items = [_event(a, labels, now) for a in acts.filter(at__gte=lo - dt.timedelta(days=0), at__lt=lo + dt.timedelta(days=1))]
        late = [_event(a, labels, now) for a in acts.filter(status="planned", at__lt=lo)] if day == F.today() else []
        ctx.update(items=items, late=late, prev=day - dt.timedelta(days=1), next=day + dt.timedelta(days=1), title=F.full(day))
    ctx["cases"] = access.cases(me).exclude(stage__in=["contract", "closed"]).select_related("demand__contact", "property")[:200] \
        if access.can_see(me, "cases") else Case.objects.none()
    ctx["act_types"] = ActivityType.objects.filter(agency=me.agency).exclude(key="sms")
    return render(request, "crm/calendar.html", ctx)
