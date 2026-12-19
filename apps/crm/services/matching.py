"""Live match score between a demand file and a property file.

Rules (design v3):
- the deal type must be equal, otherwise there is no match at all;
- only files in «active» or «pricing» are matched;
- weights: region 30, budget 30 (floor price and ±10% tolerance), size 20,
  rooms 10, required features 10 (pro-rata);
- any missing required feature caps the score at 60.
Each criterion gets a state: on (✓), half (~) or off (✗).
"""
from dataclasses import dataclass, field

from apps.crm import fa as F
from apps.crm.models import Neighborhood, Property

ON, HALF, OFF = "on", "half", "off"
MARK = {ON: "✓", HALF: "~", OFF: "✗"}


@dataclass
class Criterion:
    key: str
    label: str
    state: str
    want: str = ""
    have: str = ""
    icon: str = "spark"

    @property
    def mark(self):
        return MARK[self.state]


@dataclass
class Match:
    property: Property
    score: int
    criteria: list = field(default_factory=list)

    @property
    def level(self):
        return "high" if self.score >= 75 else "mid" if self.score >= 50 else "low"

    @property
    def met(self):
        return sum(1 for c in self.criteria if c.state == ON)


class DemandContext:
    """Pre-computed demand data so scoring many properties stays cheap."""

    def __init__(self, demand, region_ids=None):
        self.d = demand
        self.region_ids = set(region_ids) if region_ids is not None else demand.region_ids()
        self.city_id = demand.city_id
        self.district_ids = set(demand.districts.values_list("id", flat=True)) if demand.pk else set()
        near = set()
        if self.region_ids:
            near = set(
                Neighborhood.adjacent.through.objects.filter(from_neighborhood_id__in=self.region_ids)
                .values_list("to_neighborhood_id", flat=True)
            )
        self.near_ids = near - self.region_ids
        names = list(Neighborhood.objects.filter(id__in=self.region_ids).values_list("name", flat=True))
        self.region_label = "، ".join(names[:2]) + (f" +{F.fa(len(names) - 2)}" if len(names) > 2 else "") or \
            (demand.city.name if demand.city_id else "—")


def match(ctx, p):
    d = ctx.d if isinstance(ctx, DemandContext) else None
    if d is None:
        ctx = DemandContext(ctx)
        d = ctx.d
    if d.deal != p.deal or p.status not in Property.MATCHABLE:
        return None
    s, crit = 0, []

    same_city = bool(ctx.city_id) and p.city_id == ctx.city_id
    if p.neighborhood_id and p.neighborhood_id in ctx.region_ids:
        s += 30
        st = ON
    elif same_city and (not ctx.region_ids or (p.district_id and p.district_id in ctx.district_ids and not p.neighborhood_id)):
        # The whole city was asked for, or the file is known only down to a wanted district.
        s += 30
        st = ON
    elif p.neighborhood_id in ctx.near_ids or (same_city and not p.neighborhood_id):
        # Next door, or in the right city with no neighborhood to compare.
        s += 15
        st = HALF
    else:
        st = OFF
    crit.append(Criterion("region", "منطقه", st, ctx.region_label, p.region + (" (هم‌جوار)" if st == HALF else ""), "pin"))

    if d.deal == "sale":
        pr, fl = p.price, p.floor_price or p.price
        mx, mn = (d.budget_max or 0) * 1.1, (d.budget_min or 0) * 0.9
        if pr and mn <= pr <= mx:
            s += 30
            st = ON
        elif fl and fl <= mx:
            s += 18
            st = HALF
        else:
            st = OFF
        crit.append(Criterion("budget", "بودجه", st, f"{F.money(d.budget_min)} تا {F.money(d.budget_max)}",
                              F.money(pr) + (f" · کف {F.money(p.floor_price)}" if st == HALF else ""), "wallet"))
    else:
        ok_d = (p.deposit or 0) <= (d.deposit_max or 0) * 1.1
        ok_r = (p.rent or 0) <= (d.rent_max or 0) * 1.1
        if ok_d and ok_r:
            s += 30
            st = ON
        elif ok_d or ok_r:
            s += 15
            st = HALF
        else:
            st = OFF
        crit.append(Criterion("budget", "ودیعه و اجاره", st, f"{F.money(d.deposit_max)} / {F.money(d.rent_max)}",
                              f"{F.money(p.deposit)} / {F.money(p.rent)}", "wallet"))

    if d.size_min <= p.size <= d.size_max:
        s += 20
        st = ON
    elif d.size_min * 0.9 <= p.size <= d.size_max * 1.1:
        s += 10
        st = HALF
    else:
        st = OFF
    crit.append(Criterion("size", "متراژ", st, f"{F.fa(d.size_min)}–{F.fa(d.size_max)} متر", f"{F.fa(p.size)} متر", "ruler"))

    if p.rooms >= d.rooms_min:
        s += 10
        st = ON
    else:
        st = OFF
    crit.append(Criterion("rooms", "خواب", st, f"{F.fa(d.rooms_min)}+ خواب", f"{F.fa(p.rooms)} خواب", "bed"))

    musts = d.musts or []
    missing = False
    if not musts:
        s += 10
    else:
        ok = [f for f in musts if f in (p.features or [])]
        s += round(10 * len(ok) / len(musts))
        for f in musts:
            has = f in (p.features or [])
            missing = missing or not has
            crit.append(Criterion("must", f, ON if has else OFF, "الزامی", "دارد" if has else "ندارد", "spark"))
    if missing:
        s = min(s, 60)
    return Match(p, s, crit)


def matches_for_demand(demand, properties):
    ctx = DemandContext(demand)
    out = [m for m in (match(ctx, p) for p in properties) if m]
    out.sort(key=lambda m: -m.score)
    return out


def demands_for_property(prop, demands):
    out = []
    for d in demands:
        m = match(DemandContext(d), prop)
        if m:
            out.append((d, m))
    out.sort(key=lambda x: -x[1].score)
    return out
