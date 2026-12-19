from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.accounts.models import Member
from apps.crm import fa as F
from apps.crm.models import FEATURES, City, Contact, Demand, District, LeadSource, Neighborhood, Property, Province
from apps.crm.services import access, matching, network, pipeline
from apps.crm.views.base import back, find_or_create_contact, roles_of, ROLE_TONE, toast, valid_mobile
from apps.crm.views.properties import location_tree


def budget_text(d):
    if d.deal == "sale":
        return f"{F.money(d.budget_min)} تا {F.money(d.budget_max)}"
    return f"ودیعه تا {F.money(d.deposit_max)} · اجاره تا {F.money(d.rent_max)}"


def demands_list(request):
    me = request.member
    qs = access.demands(me).prefetch_related("neighborhoods")
    deal = request.GET.get("deal", "all")
    status = request.GET.get("status", "active")
    q = request.GET.get("q", "").strip()
    if deal in ("sale", "rent"):
        qs = qs.filter(deal=deal)
    if status in ("active", "done"):
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(Q(contact__first__icontains=q) | Q(contact__last__icontains=q) | Q(contact__mobile__contains=F.to_en(q)))
    props = list(access.properties(me).filter(status__in=Property.MATCHABLE).select_related("neighborhood"))
    rows = []
    for d in qs:
        ms = matching.matches_for_demand(d, props)
        rows.append({"d": d, "budget": budget_text(d), "matches": sum(1 for m in ms if m.score >= 50),
                     "top": ms[0].score if ms else None, "regions": "، ".join(h.name for h in list(d.neighborhoods.all())[:3])})
    return render(request, "crm/demands_list.html", {"rows": rows, "deal": deal, "status": status, "q": q})


def demand_detail(request, pk):
    me = request.member
    d = get_object_or_404(access.demands(me).select_related("contact", "agent", "city", "province"), pk=pk)
    props = access.properties(me).filter(status__in=Property.MATCHABLE)
    src = request.GET.get("src", "all")
    if src == "own":
        props = props.filter(agent=d.agent)
    elif src == "others":
        props = props.exclude(agent=d.agent)
    ms = matching.matches_for_demand(d, props)
    from apps.crm.views.coop import hidden_matches
    hidden = hidden_matches(me, d) if src != "own" else []
    cat = request.GET.get("cat", "all")
    counts = {"all": len(ms), "high": sum(m.level == "high" for m in ms), "mid": sum(m.level == "mid" for m in ms),
              "low": sum(m.level == "low" for m in ms)}
    if cat in ("high", "mid", "low"):
        ms = [m for m in ms if m.level == cat]
    sort = request.GET.get("sort", "score")
    if sort == "cheap":
        ms.sort(key=lambda m: m.property.price or m.property.deposit or 0)
    elif sort == "new":
        ms.sort(key=lambda m: m.property.created_at, reverse=True)
    open_cases = {c.property_id: c for c in d.cases.exclude(stage="closed")}
    for m in ms:
        m.case = open_cases.get(m.property.pk)
    smap = pipeline.stage_map(me.agency)
    keys = [s.key for s in pipeline.stages(me.agency) if s.key != "closed"]
    cases = list(d.cases.select_related("property", "agent").prefetch_related("activities"))
    for c in cases:
        c.st = smap.get(c.stage)
        c.pos = keys.index(c.stage) if c.stage in keys else -1
        c.next = c.activities.filter(status="planned").order_by("at").first()
        c.overdue = bool(c.next and c.next.at < timezone.now())
        c.steps = [i <= c.pos for i in range(len(keys))]
    ctx = matching.DemandContext(d)
    src_label = LeadSource.objects.filter(agency=me.agency, key=d.source).values_list("label", flat=True).first() or "—"
    contact = d.contact
    return render(request, "crm/demand_detail.html", {
        "hidden": hidden,
        "d": d, "contact": contact, "roles": [(r, ROLE_TONE.get(r, "neutral")) for r in roles_of(contact)],
        "masked": F.mask(contact.mobile), "matches": ms, "counts": counts, "cat": cat, "src": src, "sort": sort,
        "cases": cases, "budget": budget_text(d), "regions": ctx.region_label, "src_label": src_label,
        "loc_path": " › ".join(x for x in [d.province.name if d.province else "", d.city.name if d.city else ""] if x),
        "can_case": access.can_see(me, "cases"),
    })


def _demand_initial(d=None, contact=None):
    if not d:
        tehran = City.objects.filter(name="تهران").first()
        return {"contact_mode": "pick" if not contact else "pick", "contact": contact.pk if contact else "", "cname": "", "cmob": "",
                "deal": "sale", "prov": tehran.province_id if tehran else "", "city": tehran.id if tehran else "",
                "dists": [], "hoods": [], "budget_min": "", "budget_max": "", "deposit_max": "", "rent_max": "",
                "size_min": "", "size_max": "", "rooms_min": "1", "musts": [], "note": "", "agent": "", "source": "walkin"}
    return {"contact_mode": "pick", "contact": d.contact_id, "cname": "", "cmob": "", "deal": d.deal,
            "prov": d.province_id or "", "city": d.city_id or "", "dists": list(d.districts.values_list("id", flat=True)),
            "hoods": list(d.neighborhoods.values_list("id", flat=True)), "budget_min": d.budget_min or "",
            "budget_max": d.budget_max or "", "deposit_max": d.deposit_max or "", "rent_max": d.rent_max or "",
            "size_min": d.size_min or "", "size_max": d.size_max or "", "rooms_min": d.rooms_min, "musts": d.musts,
            "note": d.note, "agent": d.agent_id, "source": d.source}


def demand_form(request, pk=None):
    me = request.member
    d = get_object_or_404(access.demands(me), pk=pk) if pk else None
    pre = access.contacts(me).filter(pk=request.GET.get("contact")).first() if request.GET.get("contact", "").isdigit() else None
    v = _demand_initial(d, pre)
    errors = {}
    if request.method == "POST":
        P = request.POST
        n = F.parse_int
        v = {k: P.get(k, "").strip() for k in ("contact_mode", "contact", "cname", "cmob", "deal", "prov", "city", "budget_min",
                                               "budget_max", "deposit_max", "rent_max", "size_min", "size_max", "rooms_min",
                                               "note", "agent", "source")}
        v["dists"] = [int(x) for x in P.getlist("dists") if x.isdigit()]
        v["hoods"] = [int(x) for x in P.getlist("hoods") if x.isdigit()]
        v["musts"] = [x for x in P.getlist("musts") if x in FEATURES]
        if v["contact_mode"] == "new":
            if not v["cname"]:
                errors["cname"] = "نام متقاضی را وارد کنید"
            if not valid_mobile(v["cmob"]):
                errors["cmob"] = "موبایل ۱۱ رقمی و با ۰۹ شروع شود"
        elif not access.contacts(me).filter(pk=n(v["contact"])).exists():
            errors["contact"] = "متقاضی را انتخاب کنید"
        if not City.objects.filter(pk=n(v["city"])).exists():
            errors["city"] = "استان و شهر را انتخاب کنید"
        if v["deal"] == "sale":
            if n(v["budget_max"]) < 1e8:
                errors["budget_max"] = "سقف بودجه را وارد کنید"
            elif n(v["budget_min"]) > n(v["budget_max"]):
                errors["budget_min"] = "حداقل بودجه از سقف بیشتر است"
        else:
            if n(v["deposit_max"]) < 1e6 and n(v["rent_max"]) < 1e5:
                errors["deposit_max"] = "سقف ودیعه یا اجاره را وارد کنید"
        if n(v["size_max"]) and n(v["size_min"]) > n(v["size_max"]):
            errors["size_min"] = "حداقل متراژ از حداکثر بیشتر است"
        if not errors:
            if v["contact_mode"] == "new":
                contact, _ = find_or_create_contact(me.agency, v["cname"], v["cmob"], me)
            else:
                contact = access.contacts(me).get(pk=n(v["contact"]))
            agent = me if access.level(me, "demands") == "own" else Member.objects.filter(agency=me.agency, pk=n(v["agent"]), active=True).first() or (d.agent if d else me)
            obj = d or Demand(agency=me.agency)
            obj.contact, obj.agent, obj.deal = contact, agent, v["deal"]
            obj.city = City.objects.get(pk=n(v["city"]))
            obj.province = obj.city.province
            sale = v["deal"] == "sale"
            obj.budget_min = (n(v["budget_min"]) or None) if sale else None
            obj.budget_max = (n(v["budget_max"]) or None) if sale else None
            obj.deposit_max = None if sale else (n(v["deposit_max"]) or None)
            obj.rent_max = None if sale else (n(v["rent_max"]) or None)
            obj.size_min, obj.size_max = n(v["size_min"]), n(v["size_max"]) or 10000
            obj.rooms_min, obj.musts, obj.note = n(v["rooms_min"]), v["musts"], v["note"]
            if not d:
                obj.source = v["source"] or "walkin"
            obj.save()
            dists = District.objects.filter(city=obj.city, pk__in=v["dists"])
            obj.districts.set(dists)
            obj.neighborhoods.set(Neighborhood.objects.filter(city=obj.city, pk__in=v["hoods"]))
            if not d and obj.agent_id != me.pk:
                from apps.crm.services import routing
                from apps.crm.views.routing import notify_assigned
                routing.record(me.agency, "demand", obj.pk, obj.deal, routing.for_demand(obj), obj.agent, me)
                notify_assigned(me, obj.agent, f"متقاضی {contact.name}", f"/demands/{obj.pk}/", False)
            network.safely(network.on_demand_change, obj)
            toast(request, "خواسته‌ها ذخیره شد" if d else f"فایل متقاضی {F.fa(obj.code)} ساخته شد")
            return redirect(f"/demands/{obj.pk}/")
        toast(request, "فرم کامل نیست", "err")
    return render(request, "crm/demand_form.html", {
        "d": d, "v": v, "errors": errors, "features": FEATURES, "loc_tree": location_tree(),
        "contacts": access.contacts(me).order_by("first"),
        "agents": Member.objects.filter(agency=me.agency, active=True).exclude(role=Member.SECRETARY),
        "sources": LeadSource.objects.filter(agency=me.agency, active=True, deleted=False, system=False),
    })


@require_POST
def toggle_active(request, pk):
    d = get_object_or_404(access.demands(request.member), pk=pk)
    if d.status == "done":
        return back(request)
    d.status = "inactive" if d.status == "active" else "active"
    d.save(update_fields=["status"])
    toast(request, "متقاضی غیرفعال شد" if d.status == "inactive" else "متقاضی دوباره فعال شد")
    return back(request)
