import csv
import io
from datetime import timedelta

from django.conf import settings as djsettings
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from apps.accounts.models import DEAL_SCOPES, Member, OTPCode
from apps.crm import fa as F
from apps.crm.models import (FEATURES, AccessLog, ActivityType, Case, City, Contract, Lead, LeadSource, Neighborhood,
                             PipelineStage, Property, SmsTemplate, TONES)
from apps.crm.services import access
from apps.crm.views.base import PERIODS, RATE_TIP, back, csv_writer, find_or_create_contact, period, period_stats, toast, valid_mobile


def manager_stats(agency, days):
    since = timezone.now() - timedelta(days=days)
    agents = Member.objects.filter(agency=agency, role=Member.AGENT)
    contracts = list(Contract.objects.filter(agency=agency, date__gte=since).prefetch_related("shares"))
    rows, tot = [], 0
    for a in agents:
        st = period_stats(agency, days, a)
        comm = sum(k.commission * s.percent / 100 for k in contracts for s in k.shares.all() if s.member_id == a.id)
        tot += comm
        rows.append({"name": a.name, "leads": Lead.objects.filter(agency=agency, assignee=a, at__gte=since).count(),
                     "act": Case.objects.filter(agency=agency, agent=a).exclude(stage__in=["contract", "closed"]).count(),
                     "k": st["contracts"], "rate": st["rate"], "comm": comm})
    sources = list(LeadSource.objects.filter(agency=agency, deleted=False))
    cnt = {s.key: Lead.objects.filter(agency=agency, at__gte=since, source=s.key).exclude(status="spam").count() for s in sources}
    mx = max([1] + list(cnt.values()))
    stale = list(Property.objects.filter(agency=agency, status__in=Property.OPEN_STATUSES,
                                         updated_at__lt=timezone.now() - timedelta(days=30)).exclude(visibility="personal")
                 .order_by("updated_at").select_related("agent"))
    for p in stale:
        p.days = (timezone.now() - p.updated_at).days
    un = Lead.objects.filter(agency=agency, status="open", assignee__isnull=True).order_by("at")
    return {"rows": rows, "tot": tot, "src": [{"l": s.label, "tone": s.tone, "n": cnt[s.key], "w": round(100 * cnt[s.key] / mx)} for s in sources],
            "stale": stale, "agents": agents, "un": un.count(), "un_old": F.ago(un[0].at) if un else "", "rate_tip": RATE_TIP,
            "periods": PERIODS, "period": days}


def reports(request):
    access.require(request.member, "reports")
    return render(request, "crm/reports.html", {"rp": manager_stats(request.member.agency, period(request))})


ACTION_TONES = {"reveal": "amber", "call": "info", "export": "purple", "perms": "neutral", "network": "green",
                "settings": "neutral"}


def _flagged(logs):
    """Anomaly: more than 10 number reveals by the same member within one hour."""
    reveals = [l for l in logs if l.action == "reveal"]
    out = set()
    for l in reveals:
        n = sum(1 for x in reveals if x.member_id == l.member_id and abs((x.at - l.at).total_seconds()) <= 3600)
        if n > 10:
            out.add(l.id)
    return out


def access_log(request):
    me = request.member
    access.require(me, "access")
    af = request.GET.get("af", "all")
    logs = list(AccessLog.objects.filter(agency=me.agency).select_related("member")[:1000])
    flagged = _flagged(logs)
    if af in dict(AccessLog.ACTIONS):
        logs = [l for l in logs if l.action == af]
    elif af == "flag":
        logs = [l for l in logs if l.id in flagged]
    for l in logs:
        l.flag = l.id in flagged
        l.tone = ACTION_TONES[l.action]
    return render(request, "crm/access_log.html", {
        "logs": logs[:300], "af": af, "n_flag": len(flagged),
        "tabs": [("all", "همه"), ("reveal", "نمایش شماره"), ("call", "تماس"), ("export", "خروجی"), ("flag", "غیرعادی")],
    })


@require_POST
def access_export(request):
    me = request.member
    access.require(me, "access")
    if not access.can_export(me):
        raise PermissionDenied("export")
    ok_, err = OTPCode.verify(request.user, F.to_en(request.POST.get("code", "")).strip(), purpose="export")
    if not ok_:
        toast(request, err, "err")
        return redirect("/access/")
    logs = AccessLog.objects.filter(agency=me.agency).select_related("member")
    resp = HttpResponse(content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = 'attachment; filename="vumelk-access-log.csv"'
    resp.write("﻿")
    w = csv_writer(resp)
    w.writerow(["زمان", "کاربر", "اقدام", "هدف", "دلیل"])
    for l in logs:
        w.writerow([F.d_m_y(l.at) + " " + F.hm(l.at), l.member.name if l.member else "", l.get_action_display(), l.target, l.reason])
    access.log(me, "export", f"سوابق دسترسی · {F.fa(logs.count())} ردیف")
    return resp


# ── settings ─────────────────────────────────────────────────────────────
SECTIONS = [("members", "اعضا و نقش‌ها", "users"), ("access", "جدول دسترسی", "shield"), ("routing", "ارجاع هوشمند", "spark"),
            ("pipeline", "مراحل پرونده", "kanban"),
            ("types", "انواع فعالیت", "clip"), ("sources", "منابع سرنخ", "inbox"), ("sms", "قالب‌های پیامک", "msg"),
            ("regions", "منطقه‌های تحت پوشش", "pin"), ("commission", "کمیسیون", "wallet"), ("recs", "پیشنهاد جایگزین", "repeat"),
            ("numbering", "کدگذاری اسناد", "file")]


def _members_on_vumelk():
    """With the live Vumelk link, the panel decides who is in the agency; otherwise (demo, or
    the CRM's own sign-in) the manager does it here."""
    return djsettings.VUMELK["MODE"] != "mock" and djsettings.VUMELK_LINKED


def settings_view(request, section="members"):
    me = request.member
    ag = me.agency
    if section not in dict((k, l) for k, l, _ in SECTIONS):
        section = "members"
    if request.method == "POST":
        access.require_manager(me)
        return _settings_post(request, section)
    ctx = {"section": section, "sections": SECTIONS, "can_edit": me.is_manager, "s": ag.settings, "tones": TONES}
    if section == "members":
        ctx["members"] = Member.objects.filter(agency=ag).prefetch_related("regions")
        ctx["roles"] = Member.ROLES
        # Vumelk is the source of truth for who is in the agency and in what role;
        # only the mock (demo) mode manages members here.
        ctx["members_here"] = not _members_on_vumelk()
        ctx["local_sign_in"] = djsettings.LOCAL_SIGN_IN
        ctx["team_url"] = "/settings/members/vumelk/"
    elif section == "access":
        levels = {r: access.role_levels(ag, r) for r in access.EDITABLE_ROLES}
        defaults = access.DEFAULTS
        ctx["roles"] = [(r, dict(Member.ROLES)[r]) for r in access.EDITABLE_ROLES]
        ctx["rows"] = [{"key": key, "label": label, "opts": opts, "full": opts[-1][1],
                        "cells": [(r, levels[r][key], levels[r][key] != defaults[r][key]) for r in access.EDITABLE_ROLES]}
                       for key, label, opts in access.PERMISSIONS if key not in access.LOCKED]
        ctx["customized"] = any(c[2] for row in ctx["rows"] for c in row["cells"])
    elif section == "routing":
        from apps.crm.services import routing
        stored = ag.settings.routing_weights or {}
        ctx["factors"] = [(k, label, stored.get(k, d)) for k, label, d in routing.FACTORS]
        ctx["followed"], ctx["routed"] = routing.followed_share(ag)
        ctx["unscoped"] = Member.objects.filter(agency=ag, active=True, role=Member.AGENT, regions__isnull=True).count()
    elif section == "pipeline":
        ctx["stages"] = list(ag.stages.all())
        for s in ctx["stages"]:
            s.n = Case.objects.filter(agency=ag, stage=s.key).count()
    elif section == "types":
        ctx["types"] = ag.activity_types.all()
    elif section == "sources":
        ctx["sources"] = [s for s in ag.lead_sources.all() if not s.deleted]
        for s in ctx["sources"]:
            s.n = Lead.objects.filter(agency=ag, source=s.key).count()
        ctx["icons"] = ["home", "building", "users", "repeat", "phone", "msg", "spark", "pin"]
    elif section == "sms":
        ctx["templates"] = ag.sms_templates.all()
        ctx["vars"] = SmsTemplate.VARS
        from apps.crm.services import sms
        sample = sms.variables(None, None, me, timezone.now() + timedelta(days=1))
        sample.update({"نام": "علی", "فایل": "آپارتمان ۱۲۰ متری سعادت‌آباد", "لینک": "vumelk.ir/a/۱۲۵۸"})
        for t in ctx["templates"]:
            t.preview = sms.fill(t.body, sample)
    elif section == "regions":
        ctx.update(_regions(ag, request.GET.get("city")))
    elif section == "numbering":
        from apps.crm.services import numbering
        rules = numbering.rules(ag)
        ctx["code_rows"] = [{"kind": k, "label": label, "r": rules[k], "preview": numbering.preview(rules[k])}
                            for k, label in numbering.KINDS]
        ctx["code_opts"] = {"seps": numbering.SEPS, "years": numbering.YEARS, "digits": numbering.DIGITS}
        year = numbering.year_part({"year": "yyyy"})
        ctx["jyear"] = {"yy": year[-2:], "yyyy": year}
    return render(request, "crm/settings.html", ctx)


def _regions(ag, city_id):
    """One city at a time: the cities already covered, the one being edited
    with its districts and neighborhoods, and the list for adding a city."""
    from django.db.models import Count
    from apps.crm.services import places
    picked = set(ag.settings.regions.values_list("id", flat=True))
    cities = {}
    for p in places.groups():
        for c in p["cities"]:
            ids = [h["id"] for d in c["dists"] for h in d["hoods"]]
            cities[c["id"]] = {**c, "province": p["name"], "province_id": p["id"], "total": len(ids),
                               "n": sum(1 for i in ids if i in picked)}
    covered = sorted((c for c in cities.values() if c["n"]), key=lambda c: (-c["n"], c["name"]))
    cur = cities.get(F.parse_int(city_id))
    if not cur and covered:
        cur = covered[0]
    if not cur:
        # an agency that has not chosen yet starts with the city most of its files are in
        top = (Property.objects.filter(agency=ag, city__isnull=False).values("city").annotate(n=Count("pk"))
               .order_by("-n").first())
        cur = cities.get(top["city"]) if top else None
    if cur:
        for d in cur["dists"]:
            d["n"] = sum(1 for h in d["hoods"] if h["id"] in picked)
        if len(cur["dists"]) == 1 and cur["dists"][0]["id"] is None:
            cur["dists"][0]["name"] = "محله‌ها"
        cur["agents"] = (Member.objects.filter(agency=ag, active=True, role=Member.AGENT, regions__city_id=cur["id"])
                         .distinct().count())
    picker = {}
    for c in sorted(cities.values(), key=lambda c: c["name"]):
        picker.setdefault(c["province_id"], {"name": c["province"], "cities": []})["cities"].append([c["id"], c["name"], c["total"]])
    return {"covered": covered, "cur": cur, "picked": picked, "picked_n": len(picked),
            "picker": sorted(picker.items(), key=lambda kv: kv[1]["name"]),
            "picker_js": {k: v["cities"] for k, v in picker.items()}}


def member_scope(request, pk):
    """Deal scope and specialty neighborhoods of a consultant; used by referral suggestions."""
    me = request.member
    access.require_manager(me)
    m = get_object_or_404(Member, agency=me.agency, pk=pk, role=Member.AGENT)
    if request.method == "POST":
        if request.POST.get("deal_scope") in dict(DEAL_SCOPES):
            m.deal_scope = request.POST["deal_scope"]
            m.save(update_fields=["deal_scope"])
        m.regions.set(Neighborhood.objects.filter(pk__in=[F.parse_int(x) for x in request.POST.getlist("hoods")]))
        toast(request, f"حوزه کاری {m.name}: {m.get_deal_scope_display()} · {F.fa(m.regions.count())} محله تخصصی")
        return redirect("/settings/members/")
    from apps.crm.services import places
    covered = set(me.agency.settings.regions.values_list("id", flat=True))
    tree = places.groups()
    if covered:
        for p in tree:
            for c in p["cities"]:
                for d in c["dists"]:
                    d["hoods"] = [h for h in d["hoods"] if h["id"] in covered]
                c["dists"] = [d for d in c["dists"] if d["hoods"]]
            p["cities"] = [c for c in p["cities"] if c["dists"]]
        tree = [p for p in tree if p["cities"]]
    return render(request, "crm/member_scope.html", {"m": m, "scopes": DEAL_SCOPES, "tree": tree,
                                                     "picked": set(m.regions.values_list("id", flat=True))})


def _key(label, existing):
    base = slugify(label, allow_unicode=False) or "c"
    k, i = base[:24], 1
    while k in existing:
        i += 1
        k = f"{base[:20]}{i}"
    return k


def _settings_post(request, section):
    me = request.member
    ag = me.agency
    P = request.POST
    act = P.get("action", "")
    url = f"/settings/{section}/"
    if section == "routing":
        from apps.crm.services import routing
        if act == "reset":
            ag.settings.routing_weights = {}
        else:
            ag.settings.routing_weights = {k: max(0, min(100, F.parse_int(P.get(k)))) for k, _, _ in routing.FACTORS}
        ag.settings.save(update_fields=["routing_weights"])
        toast(request, "وزن‌های پیشنهاد ارجاع ذخیره شد")
        return redirect(url)
    if section == "access":
        roles = dict(Member.ROLES)
        if act == "reset":
            access.reset_role_levels(ag)
            access.log(me, "perms", "بازگشت جدول دسترسی به پیش‌فرض")
            toast(request, "جدول دسترسی به پیش‌فرض برگشت")
        elif act == "save":
            notes = []
            for r in access.EDITABLE_ROLES:
                changed = access.save_role_levels(ag, r, {key: P.get(f"{r}__{key}", "") for key in access.LEVELS})
                if changed:
                    notes.append(f"{roles[r]}: {'، '.join(changed)}")
            if notes:
                access.log(me, "perms", " · ".join(notes)[:200])
                toast(request, "دسترسی‌ها ذخیره شد · از همین حالا برای همه اعضای این نقش‌ها اعمال می‌شود")
            else:
                toast(request, "تغییری در دسترسی‌ها نبود")
        return redirect(url)
    if section == "members" and act in ("invite", "role", "toggle", "password") and _members_on_vumelk():
        toast(request, "اعضا و نقش‌ها در پنل ویوملک مدیریت می‌شوند.", "err")
        return redirect(url)
    if section == "members":
        if act == "invite":
            name, mob, role = P.get("name", "").strip(), F.to_en(P.get("mobile", "")).strip(), P.get("role", "agent")
            if not name or not valid_mobile(mob):
                toast(request, "نام و موبایل معتبر لازم است", "err")
            elif Member.objects.filter(agency=ag, mobile=mob).exists():
                toast(request, "این شماره عضو آژانس است", "err")
            else:
                Member.objects.create(agency=ag, name=name, mobile=mob, role=role if role in dict(Member.ROLES) else "agent", pending=True)
                from apps.integrations.sms import gateway
                gateway().send(mob, f"{name} عزیز، به CRM آژانس {ag.name} در ویوملک دعوت شدید: crm.vumelk.ir")
                toast(request, f"دعوت‌نامه برای {name} پیامک شد")
        elif act == "password" and djsettings.LOCAL_SIGN_IN:
            m = get_object_or_404(Member, agency=ag, pk=P.get("id"))
            if m.pk == me.pk:
                toast(request, "رمز خودتان را از منوی حساب عوض کنید", "err")
            else:
                from apps.accounts import local_auth
                temp = local_auth.issue_temporary(m)
                AccessLog.objects.create(agency=ag, member=me, action="settings", target=f"رمز موقت برای {m.name}")
                toast(request, f"رمز موقت {m.name}: {temp} · فقط همین یک بار نشان داده می‌شود؛ با اولین ورود باید عوضش کند.")
        elif act in ("role", "toggle"):
            m = get_object_or_404(Member, agency=ag, pk=P.get("id"))
            if m.pk == me.pk:
                toast(request, "نقش یا وضعیت خودتان را نمی‌توانید تغییر دهید", "err")
            elif act == "role" and P.get("role") in dict(Member.ROLES):
                m.role = P["role"]
                m.save(update_fields=["role"])
                toast(request, f"نقش {m.name}: {m.get_role_display()}")
            elif act == "toggle":
                m.active = not m.active
                m.save(update_fields=["active"])
                toast(request, f"{m.name} {'فعال' if m.active else 'غیرفعال (جدا از آژانس)'} شد")
    elif section == "pipeline":
        stages = list(ag.stages.all())
        if act == "add":
            label = P.get("label", "").strip()
            if label:
                PipelineStage.objects.create(agency=ag, key=_key(label, {s.key for s in stages} | {"contract", "closed"}),
                                             label=label, tone=P.get("tone", "info"), order=len(stages))
                toast(request, f"مرحله «{label}» اضافه شد")
        elif act == "save":
            for s in stages:
                lbl = P.get(f"label_{s.pk}", "").strip()
                tone = P.get(f"tone_{s.pk}", s.tone)
                if lbl:
                    s.label = lbl
                s.tone = tone if tone in dict(TONES) else s.tone
                s.save()
            toast(request, "مراحل ذخیره شد")
        elif act in ("up", "down"):
            idx = next((i for i, s in enumerate(stages) if str(s.pk) == P.get("id")), None)
            j = idx + (-1 if act == "up" else 1) if idx is not None else None
            if idx is not None and 1 <= j < len(stages) and idx >= 1:
                stages[idx], stages[j] = stages[j], stages[idx]
                for i, s in enumerate(stages):
                    s.order = i
                    s.save(update_fields=["order"])
        elif act == "delete":
            idx = next((i for i, s in enumerate(stages) if str(s.pk) == P.get("id")), None)
            if idx and stages[idx].key != "new":
                s = stages[idx]
                prev = stages[idx - 1]
                n = Case.objects.filter(agency=ag, stage=s.key).update(stage=prev.key)
                s.delete()
                toast(request, f"مرحله «{s.label}» حذف شد" + (f" · {F.fa(n)} پرونده به «{prev.label}» منتقل شد" if n else ""))
        elif act == "reset":
            from apps.crm.services.defaults import DEFAULT_STAGES
            keys = [k for k, _, _ in DEFAULT_STAGES]
            Case.objects.filter(agency=ag).exclude(stage__in=keys + ["contract", "closed"]).update(stage="new")
            ag.stages.all().delete()
            PipelineStage.objects.bulk_create(PipelineStage(agency=ag, key=k, label=l, tone=t, order=i) for i, (k, l, t) in enumerate(DEFAULT_STAGES))
            toast(request, "مراحل به حالت پیش‌فرض برگشت")
    elif section == "types":
        if act == "add":
            label = P.get("label", "").strip()
            if label and not ag.activity_types.filter(label=label).exists():
                ActivityType.objects.create(agency=ag, key=_key(label, set(ag.activity_types.values_list("key", flat=True))), label=label)
                toast(request, f"نوع فعالیت «{label}» اضافه شد · در فرم فعالیت ظاهر می‌شود")
        elif act == "delete":
            ag.activity_types.filter(pk=P.get("id"), system=False).delete()
            toast(request, "نوع فعالیت حذف شد")
    elif section == "sources":
        if act == "add":
            label = P.get("label", "").strip()
            if not label or ag.lead_sources.filter(label=label, deleted=False).exists():
                toast(request, "نام منبع خالی یا تکراری است", "err")
            else:
                LeadSource.objects.create(agency=ag, key=_key(label, set(ag.lead_sources.values_list("key", flat=True))), label=label,
                                          tone=P.get("tone", "neutral"), icon=P.get("icon", "spark"))
                toast(request, f"منبع «{label}» اضافه شد")
        else:
            s = get_object_or_404(LeadSource, agency=ag, pk=P.get("id"))
            if act == "save":
                s.label = P.get("label", s.label).strip() or s.label
                s.tone = P.get("tone", s.tone) if P.get("tone") in dict(TONES) else s.tone
                s.save()
                toast(request, "منبع ذخیره شد")
            elif act == "toggle":
                s.active = not s.active
                s.save(update_fields=["active"])
            elif act == "delete" and not s.system:
                s.deleted, s.active = True, False
                s.save(update_fields=["deleted", "active"])
                toast(request, f"منبع «{s.label}» حذف شد · برچسب سرنخ‌های قبلی حفظ می‌شود")
    elif section == "sms":
        t = get_object_or_404(SmsTemplate, agency=ag, pk=P.get("id"))
        if act == "toggle":
            t.on = not t.on
            t.save(update_fields=["on"])
        elif act == "save":
            t.body = P.get("body", t.body).strip() or t.body
            t.save(update_fields=["body"])
            toast(request, f"قالب «{t.label}» ذخیره شد")
    elif section == "regions":
        ids = [int(x) for x in P.getlist("hoods") if x.isdigit()]
        regions = ag.settings.regions
        city = City.objects.filter(pk=F.parse_int(P.get("city"))).first()
        if not city:
            regions.set(Neighborhood.objects.filter(pk__in=ids))
            toast(request, f"{F.fa(len(ids))} محله تحت پوشش ذخیره شد")
        elif act == "remove":
            # only this city changes; the other cities keep what was chosen for them
            regions.remove(*regions.filter(city=city))
            toast(request, f"{city.name} از منطقه‌های تحت پوشش حذف شد")
        else:
            chosen = list(Neighborhood.objects.filter(city=city, pk__in=ids))
            regions.remove(*regions.filter(city=city).exclude(pk__in=[h.pk for h in chosen]))
            regions.add(*chosen)
            toast(request, f"{city.name}: {F.fa(len(chosen))} محله تحت پوشش ذخیره شد")
            url += f"?city={city.pk}"
    elif section == "numbering":
        from apps.crm.services import numbering
        rules, errors = numbering.clean(P)
        if errors:
            toast(request, next(iter(errors.values())), "err")
            return redirect(url)
        before = numbering.rules(ag)
        ag.settings.numbering = rules
        ag.settings.save(update_fields=["numbering"])
        changed = [label for k, label in numbering.KINDS if rules[k] != before[k]]
        if changed:
            access.log(me, "settings", ("کدگذاری: " + "، ".join(changed))[:200])
            toast(request, f"کدگذاری {'، '.join(changed)} ذخیره شد · از سند بعدی اعمال می‌شود و کدهای قبلی تغییر نمی‌کنند")
        else:
            toast(request, "تغییری در کدگذاری نبود")
    elif section == "commission":
        try:
            cs, cr = float(F.to_en(P.get("comm_sale", "")).replace("٫", ".")), float(F.to_en(P.get("comm_rent", "")).replace("٫", "."))
        except ValueError:
            toast(request, "درصد معتبر وارد کنید", "err")
            return redirect(url)
        st = ag.settings
        st.comm_sale, st.comm_rent = cs, cr
        st.save()
        toast(request, "درصد کمیسیون ذخیره شد")
    elif section == "recs":
        st = ag.settings
        if P.get("rec_scope") in ("agency", "own"):
            st.rec_scope = P["rec_scope"]
            st.save(update_fields=["rec_scope"])
            toast(request, f"منبع پیشنهاد: {st.get_rec_scope_display()}")
    return redirect(url)


# ── onboarding wizard ────────────────────────────────────────────────────
def wizard(request):
    me = request.member
    access.require_manager(me)
    ag = me.agency
    result = request.session.pop("wz_import", "")
    if request.method == "POST" and request.POST.get("action") == "import":
        f = request.FILES.get("csv")
        if not f:
            toast(request, "فایل CSV را انتخاب کنید", "err")
            return redirect("/wizard/")
        if f.size > 5 * 1024 * 1024:
            toast(request, "فایل CSV بزرگ‌تر از ۵ مگابایت است", "err")
            return redirect("/wizard/")
        result = import_csv(ag, me, f.read().decode("utf-8-sig", errors="replace"))
        request.session["wz_import"] = result
        toast(request, "وارد شد: " + result, act_url="/files/", act_label="فایل‌ها")
        return redirect("/wizard/")
    if request.method == "POST" and request.POST.get("action") == "connect" and not djsettings.VUMELK_LINKED:
        toast(request, "اتصال به ویوملک هنوز فعال نشده است", "err")
        return redirect("/wizard/")
    if request.method == "POST" and request.POST.get("action") == "connect":
        ag.vumelk_connected = True
        ag.save(update_fields=["vumelk_connected"])
        from apps.crm.services import ads
        from apps.integrations.vumelk import VumelkError, client
        n = 0
        try:
            page, last = 1, 1
            while page <= last and page <= 20:
                items, last = client().list_ads(page=page, agency_id=ag.vumelk_agency_id or "")
                for ad in items:
                    _, created = ads.import_ad(ag, ad)
                    n += created
                page += 1
            toast(request, "پروفایل ویوملک متصل شد" + (f" · {F.fa(n)} آگهی وارد شد" if n else ""))
        except VumelkError:
            toast(request, "اتصال برقرار شد ولی دریافت آگهی‌ها ناموفق بود؛ بعداً همگام‌سازی می‌شود", "err")
        st = ag.settings
        st.onboarded = True
        st.save(update_fields=["onboarded"])
        return redirect("/wizard/")
    return render(request, "crm/wizard.html", {"result": result, "agency": ag,
                                                "invited": Member.objects.filter(agency=ag).exclude(pk=me.pk).count()})


def import_csv(agency, member, text):
    """CSV columns: name, mobile, region, deal, size, rooms, price. Contacts with a
    known mobile are merged instead of duplicated."""
    rows = list(csv.reader(io.StringIO(text)))
    if len(rows) < 2:
        return "فایل خالی است"
    nf = nc = nm = bad = 0
    agent = member if member.is_agent else Member.objects.filter(agency=agency, role=Member.AGENT, active=True).first() or member
    for r in rows[1:]:
        r = (r + [""] * 7)[:7]
        name, mob, region, deal, size, rooms, price = [x.strip() for x in r]
        m = "".join(ch for ch in F.to_en(mob) if ch.isdigit())
        if not valid_mobile(m):
            bad += 1
            continue
        c, created = find_or_create_contact(agency, name, m)
        nc += created
        nm += not created
        rent = "اجاره" in deal or "rent" in deal.lower()
        nb = Neighborhood.objects.filter(name=region).first()
        pr = F.parse_int(price)
        p = Property.objects.create(agency=agency, deal="rent" if rent else "sale", neighborhood=nb, size=F.parse_int(size),
                                    rooms=F.parse_int(rooms), price=None if rent else (pr or None), floor_price=None if rent else (pr or None),
                                    deposit=pr if rent else None, rent=0 if rent else None, owner=c, agent=agent, status="received",
                                    visibility="agency", needs_completion=True)
        p.title = p.build_title()
        p.save(update_fields=["title"])
        p.log.create(by=member, text="وارد شده از اکسل")
        if pr and not rent:
            p.price_history.create(value=pr, by=member)
        nf += 1
    msg = f"{F.fa(nf)} فایل · {F.fa(nc)} مخاطب جدید · {F.fa(nm)} ادغام با مخاطب موجود"
    return msg + (f" · {F.fa(bad)} ردیف نامعتبر" if bad else "")


def sample_csv(request):
    resp = HttpResponse("﻿name,mobile,region,deal,size,rooms,price\nعلی رضایی,09121234567,سعادت‌آباد,فروش,120,3,14200000000\n"
                        "مریم صالحی,09125550041,ونک,اجاره,90,2,2400000000\n", content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = 'attachment; filename="vumelk-import-sample.csv"'
    return resp


def members_on_vumelk(request):
    """Opens the agency's team page in the Vumelk panel, signed in."""
    from apps.integrations.vumelk import VumelkError, client
    me = request.member
    access.require_manager(me)
    try:
        return redirect(client().sso_ticket(me, djsettings.VUMELK["PANEL_TEAM_PATH"]))
    except VumelkError as e:
        toast(request, f"ورود به پنل ویوملک ممکن نشد: {e}", "err")
        return redirect("/settings/members/")
