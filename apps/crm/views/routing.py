"""Referral suggestions and the secretary's quick intake.

GET /routing/suggest/ scores consultants for a request described by the
query (the fields of whichever form is open) and returns JSON for the
suggestion panel. /intake/ records a buyer/tenant or an owner in one step and
hands it to the chosen consultant.
"""
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from apps.accounts.models import Member
from apps.crm import fa as F
from apps.crm.models import City, Contact, Demand, Lead, LeadSource, Neighborhood, Notification, Property
from apps.crm.services import access, places, routing, sms
from apps.crm.views.base import find_or_create_contact, toast, valid_mobile
from apps.crm.views.properties import _neshan_map


def _ids(raw):
    return [F.parse_int(x) for x in str(raw or "").split(",") if F.parse_int(x)]


def _hoods(g):
    ids = set(_ids(g.get("hoods")) + _ids(g.get("hood")))
    if not ids and g.get("dists"):
        ids = set(Neighborhood.objects.filter(district_id__in=_ids(g.get("dists"))).values_list("id", flat=True))
    return ids


def _suggestions(me, g):
    """Suggestions for the request described by a querydict; returns (list, note)."""
    n = F.parse_int
    if g.get("lead"):
        lead = get_object_or_404(access.leads(me), pk=n(g["lead"]))
        if lead.demand_id:
            return routing.for_demand(lead.demand), ""
        if lead.property_id:
            p = lead.property
            d, hoods = routing.demand_spec(p.deal, [p.neighborhood_id] if p.neighborhood_id else [], city_id=p.city_id, budget_max=p.price and int(p.price * 1.1),
                                           deposit_max=p.deposit and int(p.deposit * 1.2), rent_max=p.rent and int(p.rent * 1.2),
                                           size_min=int(p.size * 0.8), size_max=int(p.size * 1.2), rooms_min=p.rooms)
            return routing.suggest(me.agency, p.deal, demand=d, hood_ids=hoods, exclude_property=p.pk), \
                f"بر اساس آگهی {F.fa(p.code)} که سرنخ از آن آمده"
        return [], "خواسته این سرنخ هنوز مشخص نیست؛ برای پیشنهاد دقیق، آن را از «ثبت سریع» یا فایل متقاضی ثبت کنید."
    deal = g.get("deal") if g.get("deal") in ("sale", "rent") else None
    hoods = _hoods(g)
    city = n(g.get("city")) or None
    if not city and hoods:
        city = Neighborhood.objects.filter(pk__in=hoods).values_list("city_id", flat=True).first()
    if not deal or not city:
        return [], "نوع معامله و شهر را انتخاب کنید تا پیشنهاد نمایش داده شود."
    if g.get("kind") == "property":
        p = routing.property_spec(deal, next(iter(hoods), None), price=n(g.get("price")) or None,
                                  deposit=n(g.get("deposit")) or None, rent=n(g.get("rent")) or None,
                                  size=n(g.get("size")), rooms=n(g.get("rooms")), city_id=city)
        p.agency = me.agency
        return routing.suggest(me.agency, deal, prop=p), ""
    d, hoods = routing.demand_spec(
        deal, hoods, budget_min=n(g.get("budget_min")) or None, budget_max=n(g.get("budget_max")) or None,
        deposit_max=n(g.get("deposit_max") or g.get("deposit")) or None, rent_max=n(g.get("rent_max") or g.get("rent")) or None,
        size_min=n(g.get("size_min")), size_max=n(g.get("size_max")), rooms_min=n(g.get("rooms_min") or g.get("rooms")), city_id=city)
    return routing.suggest(me.agency, deal, demand=d, hood_ids=hoods, exclude_demand=n(g.get("exclude_demand")) or None), ""


def suggest(request):
    me = request.member
    if not routing.assign_q(me):
        raise PermissionDenied("routing")
    items, note = _suggestions(me, request.GET)
    return JsonResponse({"items": [s.as_dict() for s in items[:5]], "note": note})


def notify_assigned(me, agent, what, url, send_sms):
    if agent.pk == me.pk:
        return
    Notification.objects.create(agency=me.agency, member=agent, tone="info", text=f"{what} به شما ارجاع شد", url=url)
    if send_sms:
        sms.send_template(me.agency, "assign", Contact(first=what, mobile=agent.mobile), member=me)


def intake(request):
    """«ثبت سرنخ و ارجاع»: every new buyer/tenant or owner is recorded here and
    handed to a consultant in the same step. Whoever may refer picks the
    consultant with the system's suggestion; a consultant who may not refer
    records the request for themselves."""
    me = request.member
    can_route = routing.assign_q(me)
    if not can_route and not me.is_agent:
        raise PermissionDenied("intake")
    agents = Member.objects.filter(agency=me.agency, active=True, role=Member.AGENT)
    if not can_route:
        agents = agents.filter(pk=me.pk)
    sources = LeadSource.objects.filter(agency=me.agency, active=True, deleted=False, system=False)
    P = request.POST
    v = {k: P.get(k, "") for k in ("kind", "deal", "name", "mobile", "source", "city", "budget_min", "budget_max", "price",
                                   "deposit", "rent", "size_min", "size_max", "size", "rooms", "note", "agent", "notify")}
    v["hoods"] = [F.parse_int(x) for x in P.getlist("hoods") if F.parse_int(x)]
    if not can_route:
        v["agent"] = str(me.pk)
    if request.method == "POST":
        if not v["city"] and v["hoods"]:
            v["city"] = str(Neighborhood.objects.filter(pk=v["hoods"][0]).values_list("city_id", flat=True).first() or "")
        errors = _intake_errors(v, agents)
        if errors:
            toast(request, " · ".join(errors), "err")
        else:
            return _intake_save(request, v)
    else:
        v.update(kind=request.GET.get("kind", "demand"), deal=request.GET.get("deal", "sale"), notify="1",
                 source=sources[0].key if sources else "walkin", city=_home_city(me.agency))
    city = City.objects.filter(pk=F.parse_int(v["city"])).first()
    return render(request, "crm/intake.html", {"v": v, "agents": agents, "sources": sources, "can_route": can_route,
                                               "hood_groups": hood_groups(me.agency, v["hoods"]), "loc_tree": places.tree(),
                                               "prov": city.province_id if city else "", "locked_note": places.LOCKED_NOTE,
                                               "neshan": _neshan_map()})


def _home_city(agency):
    """The city an agency mostly works in, as the form's starting point."""
    return agency.settings.regions.values_list("city_id", flat=True).first() or ""


def hood_groups(agency, picked=()):
    """Open neighborhoods of every city for the picker, by district; the agency's own area first."""
    covered = set(agency.settings.regions.values_list("id", flat=True))
    out = []
    for p in places.groups():
        for c in p["cities"]:
            for d in c["dists"]:
                if not d["hoods"]:
                    continue
                hoods = [{**h, "picked": h["id"] in picked} for h in d["hoods"]]
                out.append({"city": c["id"], "dist": d["id"] or "", "label": d["name"], "hoods": hoods,
                            "covered": not covered or any(h["id"] in covered for h in d["hoods"])})
    return sorted(out, key=lambda g: not g["covered"])


def _intake_errors(v, agents):
    e = []
    if not v["name"].strip() or not valid_mobile(v["mobile"]):
        e.append("نام و موبایل ۱۱ رقمی لازم است")
    if v["kind"] not in ("demand", "property") or v["deal"] not in ("sale", "rent"):
        e.append("نوع درخواست و معامله را انتخاب کنید")
    city = City.objects.filter(pk=F.parse_int(v["city"])).first()
    if not city:
        e.append("استان و شهر را انتخاب کنید")
    elif Neighborhood.objects.filter(pk__in=v["hoods"]).exclude(city=city).exists():
        e.append("محله انتخاب‌شده به این شهر تعلق ندارد")
    agent = agents.filter(pk=F.parse_int(v["agent"])).first()
    if not agent:
        e.append("مشاور را انتخاب کنید")
    elif v["kind"] == "property" and len(v["hoods"]) > 1:
        e.append("ملک فقط یک محله دارد")
    elif v["deal"] in ("sale", "rent") and not agent.works_on(v["deal"]):
        e.append(f"حوزه کاری {agent.name} «{agent.get_deal_scope_display()}» است")
    return e


def _lead(me, v, contact, agent, role, demand=None, prop=None):
    """The intake is also a lead, already referred and turned into a file, so
    the lead inbox and the source reports count it like any other."""
    deal = ("خرید" if role == "متقاضی" else "فروش") if v["deal"] == "sale" else "رهن و اجاره"
    return Lead.objects.create(
        agency=me.agency, name=contact.name, mobile=contact.mobile, source=v["source"] or "walkin",
        channel=f"{role} · {deal}", about=v["note"].strip(), assignee=agent, status="converted",
        demand=demand, converted_property=prop)


@transaction.atomic
def _intake_save(request, v):
    me = request.member
    n = F.parse_int
    agent = Member.objects.get(agency=me.agency, pk=n(v["agent"]))
    contact, _ = find_or_create_contact(me.agency, v["name"], v["mobile"], me)
    city = City.objects.select_related("province").get(pk=n(v["city"]))
    hoods = list(Neighborhood.objects.select_related("district").filter(pk__in=v["hoods"]))
    deal = v["deal"]
    if v["kind"] == "demand":
        d = Demand.objects.create(
            agency=me.agency, contact=contact, agent=agent, deal=deal, source=v["source"] or "walkin", note=v["note"].strip(),
            budget_min=n(v["budget_min"]) or None if deal == "sale" else None,
            budget_max=n(v["budget_max"]) or None if deal == "sale" else None,
            deposit_max=n(v["deposit"]) or None if deal == "rent" else None,
            rent_max=n(v["rent"]) or None if deal == "rent" else None,
            size_min=n(v["size_min"]), size_max=n(v["size_max"]) or 10_000, rooms_min=n(v["rooms"]),
            city=city, province=city.province)
        d.neighborhoods.set(hoods)
        d.districts.set({h.district for h in hoods if h.district_id})
        _lead(me, v, contact, agent, "متقاضی", demand=d)
        if agent.pk != me.pk:
            routing.record(me.agency, "demand", d.pk, deal, routing.for_demand(d), agent, me)
        notify_assigned(me, agent, f"متقاضی {contact.name}", f"/demands/{d.pk}/", v.get("notify"))
        toast(request, f"فایل متقاضی {F.fa(d.code)} ثبت و به {agent.name} ارجاع شد")
        return redirect(f"/demands/{d.pk}/")
    h = hoods[0] if hoods else None
    p = Property(
        agency=me.agency, agent=agent, owner=contact, deal=deal, city=city, neighborhood=h, size=n(v["size"]), rooms=n(v["rooms"]),
        price=n(v["price"]) or None if deal == "sale" else None, deposit=n(v["deposit"]) or None if deal == "rent" else None,
        rent=n(v["rent"]) or None if deal == "rent" else None, status="received", visibility="agency",
        needs_completion=True, source=v["source"], note=v["note"].strip())
    p.floor_price = p.price
    p.title = p.build_title()
    p.save()
    p.log.create(by=me, text=f"ثبت سریع و ارجاع به {agent.name}")
    if p.price:
        p.price_history.create(value=p.price, by=me)
    _lead(me, v, contact, agent, "مالک", prop=p)
    if agent.pk != me.pk:
        routing.record(me.agency, "property", p.pk, deal, routing.for_property(p), agent, me)
    notify_assigned(me, agent, f"فایل ملک {contact.name}", f"/files/{p.pk}/", v.get("notify"))
    toast(request, f"فایل {F.fa(p.code)} ثبت و به {agent.name} ارجاع شد · آدرس دقیق و جزئیات را مشاور تکمیل می‌کند")
    return redirect(f"/files/{p.pk}/")
