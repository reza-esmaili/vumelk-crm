"""Which consultant should take a new request.

When the secretary records a buyer/tenant or an owner, every active
consultant whose deal scope covers the deal gets a score from 0 to 100:

- match (default weight 50): for a buyer or tenant, how well the
  consultant's property files fit the request; for an owner, how well the
  property fits the consultant's buyers and tenants. The best match counts
  most, the number of strong matches (75 and up) a little;
- region (20): the neighborhood is one of the consultant's specialties, or
  they have handled files there or next door before;
- load (15): fewer unanswered leads and open cases score higher;
- performance (15): contracts of the same deal type in the last six months.

Weights are set by the manager (AgencySettings.routing_weights). When two
scores are within a few points, whoever got a referral longest ago goes
first, so work is spread fairly. Personal files count here too, but only as
numbers in the reasons: nothing about them is shown.
"""
import datetime as dt
from dataclasses import dataclass, field

from django.db.models import Count, Max, Q
from django.utils import timezone

from apps.accounts.models import Member
from apps.crm import fa as F
from apps.crm.models import Case, Contract, Demand, Lead, Neighborhood, Property, RoutingLog
from apps.crm.services.matching import DemandContext, match

FACTORS = [("match", "تطبیق با فایل‌ها", 50), ("region", "تجربه محله", 20), ("load", "حجم کار", 15),
           ("perf", "عملکرد", 15)]
DEFAULT_WEIGHTS = {k: w for k, _, w in FACTORS}
STRONG = 75
TIE_POINTS = 3
PERF_DAYS = 180
PERF_FULL = 5  # contracts in PERF_DAYS that count as full performance


@dataclass
class Suggestion:
    member: Member
    score: int = 0
    parts: dict = field(default_factory=dict)
    reasons: list = field(default_factory=list)
    best: int = 0
    strong: int = 0
    load: int = 0

    def as_dict(self):
        return {"id": self.member.pk, "name": self.member.name, "score": self.score, "reasons": self.reasons,
                "scope": self.member.get_deal_scope_display(), "load": self.load}


def weights(agency):
    stored = getattr(agency, "settings", None) and agency.settings.routing_weights or {}
    w = {k: max(0, int(stored.get(k, d))) for k, d in DEFAULT_WEIGHTS.items()}
    total = sum(w.values()) or 1
    return {k: v / total for k, v in w.items()}


def eligible(agency, deal):
    return [m for m in Member.objects.filter(agency=agency, active=True, role=Member.AGENT).prefetch_related("regions")
            if m.works_on(deal)]


def demand_spec(deal, hood_ids=(), budget_min=None, budget_max=None, deposit_max=None, rent_max=None,
                size_min=0, size_max=0, rooms_min=0, city_id=None):
    """An unsaved demand describing what a buyer or tenant asked for."""
    d = Demand(deal=deal, city_id=city_id, budget_min=budget_min, budget_max=budget_max, deposit_max=deposit_max, rent_max=rent_max,
               size_min=size_min or 0, size_max=size_max or 10_000, rooms_min=rooms_min or 0, musts=[])
    return d, set(hood_ids)


def property_spec(deal, hood_id=None, price=None, deposit=None, rent=None, size=0, rooms=0, city_id=None):
    """An unsaved property file describing what an owner offers."""
    return Property(deal=deal, neighborhood_id=hood_id, city_id=city_id, price=price, floor_price=price, deposit=deposit, rent=rent,
                    size=size or 0, rooms=rooms or 0, status="active", features=[])


def _hoods_around(ids):
    ids = {i for i in ids if i}
    near = set(Neighborhood.adjacent.through.objects.filter(from_neighborhood_id__in=ids)
               .values_list("to_neighborhood_id", flat=True)) - ids
    return ids, near


def _match_scores(agency, deal, demand=None, hood_ids=None, prop=None, exclude_property=None, exclude_demand=None):
    """{member_id: [scores]} of the request against every consultant's files (or buyers and tenants)."""
    out = {}
    if demand is not None:
        ctx = DemandContext(demand, region_ids=hood_ids)
        pool = Property.objects.filter(agency=agency, deal=deal, status__in=Property.MATCHABLE)
        if demand.city_id:
            pool = pool.filter(city_id=demand.city_id)  # a file in another city is no reason to refer
        if exclude_property:
            pool = pool.exclude(pk=exclude_property)
        for p in pool.select_related("neighborhood"):
            m = match(ctx, p)
            if m:
                out.setdefault(p.agent_id, []).append(m.score)
    else:
        pool = Demand.objects.filter(agency=agency, deal=deal, status="active").prefetch_related("neighborhoods", "districts")
        if prop.city_id:
            pool = pool.filter(city_id=prop.city_id)
        if exclude_demand:
            pool = pool.exclude(pk=exclude_demand)
        for d in pool:
            m = match(DemandContext(d), prop)
            if m:
                out.setdefault(d.agent_id, []).append(m.score)
    return out


def suggest(agency, deal, demand=None, hood_ids=None, prop=None, exclude_property=None, exclude_demand=None):
    """Ranked suggestions for a request: pass demand (+ hood_ids) for a buyer or tenant, prop for an owner."""
    agents = eligible(agency, deal)
    if not agents:
        return []
    ids = [a.pk for a in agents]
    target = set(hood_ids or ()) if demand is not None else {prop.neighborhood_id}
    exact, near = _hoods_around(target)
    names = dict(Neighborhood.objects.filter(id__in=exact).values_list("id", "name"))
    scores = _match_scores(agency, deal, demand, exact, prop, exclude_property, exclude_demand)

    # Files each consultant had in these neighborhoods, any status; personal files count but stay anonymous.
    exp = {i: [0, 0] for i in ids}
    city_id = (demand if demand is not None else prop).city_id
    area = Q(neighborhood_id__in=exact | near) if exact else Q(city_id=city_id)
    for agent_id, nb in Property.objects.filter(area, agency=agency, agent_id__in=ids).values_list("agent_id", "neighborhood_id"):
        exp[agent_id][0 if nb in exact else 1] += 1

    load = {i: 0 for i in ids}
    for row in Lead.objects.filter(agency=agency, status="open", answered=False, assignee_id__in=ids) \
            .values("assignee_id").annotate(n=Count("id")):
        load[row["assignee_id"]] += row["n"]
    for row in Case.objects.filter(agency=agency, agent_id__in=ids).exclude(stage__in=["contract", "closed"]) \
            .values("agent_id").annotate(n=Count("id")):
        load[row["agent_id"]] += row["n"]

    since = timezone.now() - dt.timedelta(days=PERF_DAYS)
    perf = {i: 0 for i in ids}
    for k in Contract.objects.filter(agency=agency, type=deal, date__gte=since).select_related("case").prefetch_related("shares"):
        people = {k.case.agent_id} | {s.member_id for s in k.shares.all()}
        for i in people & set(ids):
            perf[i] += 1

    w = weights(agency)
    max_load, max_perf = max(load.values()) or 1, max(perf.values())
    out = []
    for a in agents:
        s = Suggestion(a, load=load[a.pk])
        mine = sorted(scores.get(a.pk, []), reverse=True)
        s.best, s.strong = (mine[0] if mine else 0), sum(1 for x in mine if x >= STRONG)
        s.parts["match"] = 0.85 * s.best / 100 + 0.15 * min(s.strong, 3) / 3
        special = {r.pk for r in a.regions.all()} & exact
        n_exact, n_near = exp[a.pk]
        s.parts["region"] = 1.0 if special else min(n_exact + 0.5 * n_near, 5) / 5 * 0.8
        s.parts["load"] = 1 - load[a.pk] / max_load
        s.parts["perf"] = min(perf[a.pk], PERF_FULL) / PERF_FULL if max_perf else 0.5
        s.score = round(100 * sum(w[k] * v for k, v in s.parts.items()))

        what = "فایل" if demand is not None else ("خریدار" if deal == "sale" else "مستأجر")
        if s.strong:
            s.reasons.append(f"{F.fa(s.strong)} {what} منطبق بالای {F.fa(STRONG)}٪ (بهترین {F.fa(s.best)}٪)")
        elif s.best:
            s.reasons.append(f"نزدیک‌ترین {what}: {F.fa(s.best)}٪")
        if special:
            s.reasons.append("محله تخصصی: " + "، ".join(names.get(i, "") for i in sorted(special))[:60])
        elif n_exact or n_near:
            s.reasons.append(f"{F.fa(n_exact + n_near)} فایل قبلی در این محدوده")
        if perf[a.pk]:
            s.reasons.append(f"{F.fa(perf[a.pk])} قرارداد {'فروش' if deal == 'sale' else 'اجاره'} در ۶ ماه اخیر")
        s.reasons.append(f"{F.fa(load[a.pk])} کار باز" if load[a.pk] else "بدون کار باز")
        out.append(s)

    last = dict(RoutingLog.objects.filter(agency=agency, chosen_id__in=ids).values("chosen_id")
                .annotate(t=Max("at")).values_list("chosen_id", "t"))
    epoch = timezone.make_aware(dt.datetime(2000, 1, 1))
    out.sort(key=lambda s: (-s.score, last.get(s.member.pk) or epoch))
    # Near-equal scores: whoever was referred to longest ago goes first.
    top = [s for s in out if out[0].score - s.score <= TIE_POINTS]
    if len(top) > 1:
        first = min(top, key=lambda s: last.get(s.member.pk) or epoch)
        out.remove(first)
        out.insert(0, first)
    return out


def for_demand(d, exclude_property=None):
    return suggest(d.agency, d.deal, demand=d, hood_ids=d.region_ids(), exclude_property=exclude_property)


def for_property(p):
    return suggest(p.agency, p.deal, prop=p)


def record(agency, kind, target_id, deal, suggestions, chosen, by):
    """Keeps what was suggested and who was chosen, to see how well suggestions are followed."""
    return RoutingLog.objects.create(
        agency=agency, kind=kind, target_id=target_id, deal=deal, chosen=chosen, by=by,
        suggested=[{"member": s.member.pk, "score": s.score} for s in suggestions[:5]])


def followed_share(agency, days=90):
    qs = RoutingLog.objects.filter(agency=agency, at__gte=timezone.now() - dt.timedelta(days=days)).exclude(suggested=[])
    logs = list(qs)
    return (sum(1 for x in logs if x.followed), len(logs))


def assign_q(member):
    """Who may hand requests to consultants and see suggestions."""
    from apps.crm.services import access
    return (access.can_assign_leads(member) or access.level(member, "files_edit") == "all"
            or access.level(member, "demands") == "all")

