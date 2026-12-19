import datetime as dt

from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.models import Member
from apps.crm import fa as F
from apps.crm.models import Activity, ActivityType, Case, SmsTemplate
from apps.crm.services import access, matching, pipeline, sms
from apps.crm.views.base import ajax, back, dial, fail, ok, toast
from apps.crm.views.home import ATYPE


def _case(request, pk):
    access.require(request.member, "cases")
    return get_object_or_404(access.cases(request.member), pk=pk)


def board(request):
    me = request.member
    access.require(me, "cases")
    ag = me.agency
    now = timezone.now()
    qs = access.cases(me).prefetch_related("activities")
    q = request.GET.get("q", "").strip()
    quick = request.GET.get("quick", "all")
    agent = request.GET.get("agent", "all")
    hide = request.GET.get("hide", "")
    if q:
        qs = qs.filter(Q(demand__contact__first__icontains=q) | Q(demand__contact__last__icontains=q) | Q(property__title__icontains=q))
    if agent.isdigit() and access.level(me, "cases") == "all":
        qs = qs.filter(agent_id=agent)
    cards = []
    for c in qs:
        nxt = next((a for a in sorted(c.activities.all(), key=lambda a: a.at) if a.status == "planned"), None)
        c.next = nxt
        c.overdue = bool(nxt and nxt.at < now)
        c.no_next = c.is_open and nxt is None
        c.age = (now - c.created_at).days
        m = matching.match(matching.DemandContext(c.demand), c.property) if c.is_open else None
        c.score = m.score if m else None
        cards.append(c)
    counts = {"all": sum(c.is_open for c in cards), "nonext": sum(c.no_next for c in cards), "overdue": sum(c.overdue for c in cards)}
    if quick == "nonext":
        cards = [c for c in cards if c.no_next]
    elif quick == "overdue":
        cards = [c for c in cards if c.overdue]
    cols = []
    for s in pipeline.stages(ag):
        if hide and s.key in ("contract", "closed"):
            continue
        items = [c for c in cards if c.stage == s.key]
        cols.append({"s": s, "items": items, "warn": sum(c.no_next for c in items)})
    return render(request, "crm/cases_board.html", {
        "cols": cols, "counts": counts, "q": q, "quick": quick, "agent": agent, "hide": hide,
        "agents": Member.objects.filter(agency=ag, role=Member.AGENT, active=True),
        "stages": pipeline.stages(ag), "outcomes": pipeline.OUTCOMES,
    })


def case_detail(request, pk):
    me = request.member
    c = _case(request, pk)
    ag = me.agency
    stages = pipeline.stages(ag)
    smap = {s.key: s for s in stages}
    flow = [s for s in stages if s.key != "closed"]
    keys = [s.key for s in flow]
    pos = keys.index(c.stage) if c.stage in keys else len(keys)
    nxt_stage = flow[pos + 1] if c.is_open and pos + 1 < len(flow) else None
    acts = list(c.activities.select_related("agent").order_by("at"))
    labels = dict(ActivityType.objects.filter(agency=ag).values_list("key", "label"))
    now = timezone.now()
    for a in acts:
        a.tone, a.icon = ATYPE.get(a.type, ("neutral", "pen"))
        a.label = labels.get(a.type, a.title)
        a.late = a.status == "planned" and a.at < now
    upcoming = [a for a in acts if a.status == "planned"]
    history = sorted([a for a in acts if a.status != "planned"], key=lambda a: a.at, reverse=True)
    d, p, w = c.demand, c.property, c.demand.contact
    m = matching.match(matching.DemandContext(d), p)
    templates = list(SmsTemplate.objects.filter(agency=ag))
    sv = sms.variables(w, p, c.agent, upcoming[0].at if upcoming else None)
    for t in templates:
        t.preview = sms.fill(t.body, sv)
    return render(request, "crm/case_detail.html", {
        "c": c, "d": d, "p": p, "w": w, "m": m, "st": smap.get(c.stage), "flow": flow, "pos": pos,
        "nxt_stage": nxt_stage, "stages": stages, "upcoming": upcoming, "history": history,
        "masked": F.mask(w.mobile), "templates": templates, "outcomes": pipeline.OUTCOMES,
        "act_types": ActivityType.objects.filter(agency=ag).exclude(key="sms"), "contract": getattr(c, "contract", None),
        "comm_sale": ag.settings.comm_sale, "comm_rent": ag.settings.comm_rent,
        "members": Member.objects.filter(agency=ag, active=True).exclude(role=Member.SECRETARY),
        "others_open": Case.objects.filter(property=p).exclude(pk=c.pk).exclude(stage__in=["contract", "closed"]).count(),
        "budget": f"{F.money(d.budget_min)} تا {F.money(d.budget_max)}" if d.deal == "sale" else f"ودیعه تا {F.money(d.deposit_max)} · اجاره تا {F.money(d.rent_max)}",
    })


@require_POST
def move(request, pk):
    c = _case(request, pk)
    key = request.POST.get("stage", "")
    try:
        prev = pipeline.move(c, key, request.member)
    except ValueError as e:
        if ajax(request):
            return fail(str(e))
        toast(request, str(e), "err")
        return back(request)
    label = pipeline.stage_map(c.agency)[key].label
    if ajax(request):
        return ok(prev=prev, label=label, msg=f"{F.fa(c.code)} ← «{label}»")
    toast(request, f"{F.fa(c.code)} ← «{label}»")
    return back(request)


@require_POST
def close(request, pk):
    c = _case(request, pk)
    outcome = request.POST.get("outcome", "")
    if outcome not in dict(pipeline.OUTCOMES) or c.stage == "contract":
        toast(request, "نتیجه را انتخاب کنید", "err")
        return back(request)
    pipeline.close(c, outcome, request.POST.get("reason", ""), request.POST.get("note", ""), request.member)
    if pipeline.alternatives(c):
        return redirect(f"/cases/{c.pk}/alternatives/")
    toast(request, "پرونده بسته شد · فایل جایگزین مناسبی پیدا نشد")
    return back(request)


def alternatives(request, pk):
    c = _case(request, pk)
    alts = pipeline.alternatives(c)
    return render(request, "crm/case_alternatives.html", {
        "c": c, "alts": alts, "scope": c.agency.settings.get_rec_scope_display(),
        "offer": SmsTemplate.objects.filter(agency=c.agency, key="offer").first(),
    })


@require_POST
def alt_case(request, pk):
    c = _case(request, pk)
    from apps.crm.models import Property
    p = get_object_or_404(Property, agency=c.agency, pk=request.POST.get("property"))
    new = Case.objects.create(agency=c.agency, demand=c.demand, property=p, agent=c.agent)
    if c.demand.status != "done":
        c.demand.status = "active"
        c.demand.save(update_fields=["status"])
    toast(request, f"پرونده {F.fa(new.code)} ساخته شد", act_url=f"/cases/{new.pk}/", act_label="مشاهده")
    return redirect(f"/cases/{c.pk}/alternatives/")


@require_POST
def reopen(request, pk):
    c = _case(request, pk)
    if c.stage == "closed":
        pipeline.reopen(c)
        toast(request, "پرونده دوباره باز شد")
    return back(request)


@require_POST
def contract(request, pk):
    me = request.member
    c = _case(request, pk)
    if not c.is_open:
        toast(request, "این پرونده باز نیست", "err")
        return back(request)
    P = request.POST
    ctype = P.get("type") if P.get("type") in ("sale", "rent") else "sale"
    code = P.get("code", "").strip()
    amount, rent = F.parse_int(P.get("amount")), F.parse_int(P.get("rent"))
    try:
        pct = float(F.to_en(P.get("pct", "")).replace("٫", "."))
    except ValueError:
        pct = 0
    members = P.getlist("share_member")
    percents = P.getlist("share_pct")
    shares = []
    for mid, pc in zip(members, percents):
        mem = Member.objects.filter(agency=me.agency, pk=mid).first()
        if mem:
            shares.append((mem, F.parse_int(pc)))
    errs = []
    if len(code) < 6:
        errs.append("کد رهگیری معتبر (حداقل ۶ نویسه) وارد کنید")
    if not amount:
        errs.append("مبلغ را وارد کنید")
    if not pct:
        errs.append("درصد کمیسیون را وارد کنید")
    if sum(s[1] for s in shares) != 100:
        errs.append("جمع سهم مشاوران باید ۱۰۰٪ باشد")
    if errs:
        toast(request, " · ".join(errs), "err")
        return redirect(f"/cases/{c.pk}/?contract=1")
    k, n_others = pipeline.register_contract(c, me, ctype, code, amount, rent, pct, shares)
    toast(request, "قرارداد ثبت شد · فایل معامله‌شده · آگهی غیرفعال · متقاضی معامله‌کرده"
          + (f" · {F.fa(n_others)} پرونده دیگر بسته شد" if n_others else ""), act_url="/contracts/", act_label="قراردادها")
    return redirect(f"/cases/{c.pk}/")


# ── activities ───────────────────────────────────────────────────────────
def _parse_at(P):
    """Date comes from the Jalali picker as gregorian ISO (YYYY-MM-DD)."""
    try:
        day = dt.date.fromisoformat(P.get("date", ""))
    except ValueError:
        day = F.today()
    hh, mm = F.parse_int(P.get("hour") or 10), F.parse_int(P.get("minute") or 0)
    return timezone.make_aware(dt.datetime.combine(day, dt.time(min(hh, 23), min(mm, 59))))


@require_POST
def add_activity(request):
    me = request.member
    P = request.POST
    c = None
    if P.get("case"):
        c = get_object_or_404(access.cases(me), pk=P.get("case"))
    from apps.crm.models import Property
    prop = access.properties(me).filter(pk=P.get("property")).first() if P.get("property", "").isdigit() else None
    types = dict(ActivityType.objects.filter(agency=me.agency).values_list("key", "label"))
    t = P.get("type") if P.get("type") in types else "call"
    if not c and not prop and t != "inspection" and not me.is_manager and not me.is_agent:
        raise PermissionDenied("activity")
    at = _parse_at(P)
    status = "done" if P.get("status") == "done" else "planned"
    dur = {"visit": 60, "negotiate": 60, "inspection": 45, "follow": 30}.get(t, 15)
    a = Activity.objects.create(agency=me.agency, case=c, property=prop if not c else None, agent=c.agent if c else me,
                                type=t, at=at, duration=dur, status=status, title=P.get("title", "").strip() or types[t],
                                note=P.get("note", "").strip())
    if c:
        pipeline.advance_on_activity(c, t)
        if t == "visit" and status == "planned" and P.get("sms_confirm"):
            sms.send_template(me.agency, "vconfirm", c.demand.contact, prop=c.property, case=c, member=me, at=at)
    toast(request, f"{types[t]} · {F.rel(at)} ساعت {F.hm(at)}" + (" · به تقویم اضافه شد" if status == "planned" else " ثبت شد"),
          act_url="/calendar/?d=" + at.date().isoformat() if status == "planned" else "", act_label="تقویم")
    return back(request, f"/cases/{c.pk}/" if c else "/calendar/")


def _act(request, pk):
    return get_object_or_404(access.activities(request.member), pk=pk)


@require_POST
def activity_status(request, pk):
    a = _act(request, pk)
    st = request.POST.get("status", "done")
    if st not in dict(Activity.STATUSES):
        return back(request)
    a.status = st
    a.save(update_fields=["status"])
    label = dict(ActivityType.objects.filter(agency=a.agency).values_list("key", "label")).get(a.type, a.title)
    if st == "done" and a.case_id:
        toast(request, f"{label} انجام شد", act_url=f"/cases/{a.case_id}/follow/", act_label="پیگیری فردا ۱۰:۰۰", post=True)
    else:
        toast(request, f"{label} · {a.get_status_display()}")
    return back(request)


@require_POST
def activity_move(request, pk):
    """Calendar drag & drop: new start time (ISO) with 30-minute snapping."""
    a = _act(request, pk)
    try:
        nt = dt.datetime.fromisoformat(request.POST.get("at", ""))
    except ValueError:
        return fail("زمان نامعتبر است")
    if timezone.is_naive(nt):
        nt = timezone.make_aware(nt)
    old = a.at
    a.at, a.reminded = nt, False
    a.save(update_fields=["at", "reminded"])
    sent = False
    if a.type == "visit" and a.case_id and request.POST.get("undo") != "1":
        sent = bool(sms.send_template(a.agency, "vchange", a.case.demand.contact, prop=a.case.property, case=a.case,
                                      member=request.member, at=nt, auto=True))
    return ok(prev=old.isoformat(), msg=f"{F.rel(nt)} {F.hm(nt)}" + (" · پیامک تغییر زمان ارسال شد" if sent else ""))


@require_POST
def follow_tomorrow(request, pk):
    c = _case(request, pk)
    at = F.start_of_day(F.today() + dt.timedelta(days=1)) + dt.timedelta(hours=10)
    Activity.objects.create(agency=c.agency, case=c, agent=c.agent, type="follow", at=at, duration=30, title="پیگیری")
    toast(request, f"پیگیری {F.rel(at)} ساعت {F.hm(at)} ثبت و به تقویم اضافه شد")
    return back(request)


@require_POST
def quick_note(request, pk):
    c = _case(request, pk)
    text = request.POST.get("note", "").strip()
    if text:
        Activity.objects.create(agency=c.agency, case=c, agent=c.agent, type="note", at=timezone.now(), duration=5,
                                status="done", title="یادداشت", note=text)
        toast(request, "یادداشت ثبت شد")
    return back(request)


@require_POST
def send_sms(request, pk):
    c = _case(request, pk)
    body = request.POST.get("body", "").strip()
    if not body:
        toast(request, "متن پیامک خالی است", "err")
        return back(request)
    msg = sms.send(c.agency, c.demand.contact.mobile, body, member=request.member, case=c, template=request.POST.get("tpl", ""))
    toast(request, "پیامک ارسال شد" if msg.status == "sent" else "ارسال پیامک ناموفق بود", "ok" if msg.status == "sent" else "err")
    return back(request)


@require_POST
def send_offer(request, pk):
    """«Introduce this file» SMS from matches/alternatives, to the case's contact."""
    from apps.crm.models import Property
    c = _case(request, pk)
    p = get_object_or_404(Property, agency=c.agency, pk=request.POST.get("property"))
    msg = sms.send_template(c.agency, "offer", c.demand.contact, prop=p, case=c, member=request.member)
    toast(request, "پیامک معرفی ارسال شد" if msg else "قالب پیامک معرفی تعریف نشده است", "ok" if msg else "err")
    return back(request)


@require_POST
def call(request, pk):
    c = _case(request, pk)
    access.log(request.member, "call", f"{c.demand.contact.name} · {F.fa(c.code)}")
    return dial(request, c.demand.contact.mobile)
