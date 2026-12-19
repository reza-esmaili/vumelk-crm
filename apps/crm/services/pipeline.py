"""Case pipeline: stages, stage moves, closing with an outcome, alternatives
and contract registration with all its side effects."""
from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from apps.crm import fa as F
from apps.crm.models import Activity, Case, Contract, ContractShare, Notification, Property
from apps.crm.services import matching, sms

TERMINAL = [("contract", "قرارداد", "dark"), ("closed", "بسته‌شده", "neutral")]

OUTCOMES = [
    ("ناموفق", ["بودجه ناکافی", "وام بانکی مهیا نشد", "مدارک ملک ناقص"]),
    ("عدم توافق", ["اختلاف قیمت", "شرایط پرداخت", "مالک منصرف شد"]),
    ("منصرف شده", ["تغییر نیاز مشتری", "ملک مناسب نبود", "زمان‌بندی"]),
    ("عدم پاسخگویی", ["چند تماس بی‌پاسخ", "شماره خاموش"]),
    ("معامله از جای دیگر", ["از مشاور دیگر", "مستقیم از مالک"]),
]


@dataclass
class Stage:
    key: str
    label: str
    tone: str
    fixed: bool = False


def stages(agency):
    """Ordered stages: the editable pipeline followed by contract and closed."""
    out = [Stage(s.key, s.label, s.tone, s.key == "new") for s in agency.stages.all()]
    out += [Stage(k, l, t, True) for k, l, t in TERMINAL]
    return out


def stage_map(agency):
    return {s.key: s for s in stages(agency)}


def move(case, key, member):
    """Plain stage move (contract and closed go through their own forms)."""
    if case.stage == "contract":
        raise ValueError("قرارداد ثبت شده؛ مرحله قابل تغییر نیست")
    if key in ("contract", "closed"):
        raise ValueError("این مرحله فرم مخصوص خودش را دارد")
    if key not in stage_map(case.agency):
        raise ValueError("مرحله نامعتبر است")
    prev = case.stage
    case.stage, case.closed_at, case.close_reason = key, None, ""
    case.save(update_fields=["stage", "closed_at", "close_reason"])
    return prev


def advance_on_activity(case, act_type):
    """Logging a visit or negotiation pushes the case forward to that stage,
    if the agency still has such a stage and the case is behind it."""
    target = {"visit": "visit", "negotiate": "negotiate"}.get(act_type)
    keys = [s.key for s in stages(case.agency)]
    if not target or target not in keys or not case.is_open:
        return
    if keys.index(case.stage) < keys.index(target):
        case.stage = target
        case.save(update_fields=["stage"])


@transaction.atomic
def close(case, outcome, reason, note, member):
    text = " · ".join(x for x in [outcome, reason] if x) + (f" — {note.strip()}" if note and note.strip() else "")
    case.stage, case.close_reason, case.closed_at = "closed", text, timezone.now()
    case.save()
    case.activities.filter(status="planned").update(status="canceled")
    Activity.objects.create(agency=case.agency, case=case, agent=case.agent, type="note", at=timezone.now(),
                            duration=5, status="done", title=f"بستن پرونده · {outcome}", note=text)


def reopen(case):
    case.stage, case.closed_at, case.close_reason = "follow" if stage_map(case.agency).get("follow") else "new", None, ""
    case.save()


def alternatives(case, limit=5):
    """Replacement files for the demand of a closed case, from the agency's
    recommendation scope setting («own» = same agent only)."""
    d = case.demand
    scope = case.agency.settings.rec_scope
    qs = Property.objects.filter(agency=case.agency, status__in=Property.MATCHABLE).exclude(id=case.property_id)
    if scope == "own":
        qs = qs.filter(agent=case.agent)
    else:
        from django.db.models import Q
        qs = qs.filter(~Q(visibility__in=["private", "personal"]) | Q(agent=case.agent))
    taken = set(Case.objects.filter(demand=d).exclude(stage="closed").values_list("property_id", flat=True))
    qs = qs.exclude(id__in=taken).select_related("neighborhood", "agent")
    out = [m for m in matching.matches_for_demand(d, qs) if m.score >= 40]
    return out[:limit]


def commission(ctype, amount, rent, pct):
    """Returns (base, per_side, total). Rent base = monthly rent + 3% of deposit."""
    base = amount if ctype == "sale" else (rent or 0) + amount * 0.03
    side = round(base * float(pct) / 100)
    return base, side, side * 2


@transaction.atomic
def register_contract(case, member, ctype, code, amount, rent, pct, shares):
    """Registers the contract and applies every effect shown in the confirm step:
    case → contract, property → sold, ad → inactive, demand → done,
    other open cases on the property → closed."""
    _, _, total = commission(ctype, amount, rent, pct)
    now = timezone.now()
    case.stage, case.closed_at, case.close_reason = "contract", now, ""
    case.save()
    p = case.property
    p.status = "sold"
    deactivate = p.ad_status in ("published", "pending")
    if deactivate:
        p.ad_status = "inactive"
    p.touch()
    p.save()
    system = Contract.SYSTEMS[ctype]
    p.log.create(by=member, text=f"قرارداد {system} {code} · معامله‌شده")
    if deactivate and p.ad_id:
        from apps.integrations.vumelk import client
        client().deactivate_ad(p)
    d = case.demand
    d.status = "done"
    d.save(update_fields=["status"])
    others = Case.objects.filter(property=p).exclude(id=case.id).exclude(stage__in=["contract", "closed"])
    n_others = others.count()
    others.update(stage="closed", close_reason="معامله با متقاضی دیگر", closed_at=now)
    case.activities.filter(status="planned").update(status="canceled")
    k = Contract.objects.create(agency=case.agency, case=case, type=ctype, system=system, tracking_code=code.strip(),
                                date=now, amount=amount, rent=rent if ctype == "rent" else None,
                                commission_pct=pct, commission=total)
    for mem, percent in shares:
        ContractShare.objects.create(contract=k, member=mem, percent=percent)
    sms.send_template(case.agency, "contract", d.contact, prop=p, case=case, member=member, auto=True)
    Notification.objects.create(agency=case.agency, tone="green", text=f"قرارداد {F.fa(case.code)} ثبت شد", url="/contracts/")
    return k, n_others
