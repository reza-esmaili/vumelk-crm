"""Subscription state, prices and applying a paid order."""
import secrets
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import F, Max
from django.utils import timezone

from apps.accounts.models import Member
from apps.billing.models import BillingConfig, Coupon, Event, Order, Payment, Period, Plan, TrialClaim, next_invoice_no

NONE, TRIALING, ACTIVE, GRACE, EXPIRED = "none", "trialing", "active", "grace", "expired"
LABELS = {NONE: "بدون اشتراک", TRIALING: "دوره آزمایشی", ACTIVE: "فعال", GRACE: "در مهلت تمدید", EXPIRED: "منقضی"}
DAY = 86400


@dataclass
class Status:
    code: str
    period: Period | None = None
    ends_at: object = None          # end of the last queued period
    grace_ends_at: object = None
    max_agents: int = 0
    max_secretaries: int = 0

    @property
    def label(self):
        return LABELS[self.code]

    @property
    def usable(self):
        """Full use of the CRM."""
        return self.code in (TRIALING, ACTIVE, GRACE)

    @property
    def days_left(self):
        if not self.ends_at:
            return 0
        return max(0, -(-int((self.ends_at - timezone.now()).total_seconds()) // DAY))

    @property
    def grace_days_left(self):
        if not self.grace_ends_at:
            return 0
        return max(0, -(-int((self.grace_ends_at - timezone.now()).total_seconds()) // DAY))

    @property
    def plan(self):
        return self.period.plan if self.period else None


def log(agency, kind, text, actor="", dedupe=None, **data):
    if dedupe and Event.objects.filter(dedupe=dedupe).exists():
        return None
    return Event.objects.create(agency=agency, kind=kind, text=text, actor=str(actor or "")[:120], dedupe=dedupe, data=data)


def state(agency, at=None):
    at = at or timezone.now()
    periods = Period.objects.filter(agency=agency)
    last_end = periods.aggregate(m=Max("ends_at"))["m"]
    current = periods.filter(starts_at__lte=at, ends_at__gt=at).order_by("-starts_at").select_related("plan").first()
    if current:
        return Status(TRIALING if current.kind == Period.TRIAL else ACTIVE, current, last_end, None,
                      current.max_agents, current.max_secretaries)
    last = periods.filter(ends_at__lte=at).order_by("-ends_at").select_related("plan").first()
    if not last:
        return Status(NONE)
    grace_end = last.ends_at + timedelta(days=BillingConfig.get().grace_days)
    if at < grace_end:
        return Status(GRACE, last, last.ends_at, grace_end, last.max_agents, last.max_secretaries)
    return Status(EXPIRED, last, last.ends_at, grace_end)


def ensure_trial(member):
    """Starts the one free trial when an agency manager first opens the CRM."""
    agency = member.agency
    if not member.is_manager or Period.objects.filter(agency=agency).exists():
        return None
    cfg = BillingConfig.get()
    if not cfg.trial_days:
        return None
    keys = [f"agency:{agency.vumelk_agency_id or agency.pk}"]
    if member.mobile:
        keys.append(f"mobile:{member.mobile}")
    with transaction.atomic():
        if TrialClaim.objects.select_for_update().filter(key__in=keys).exists():
            return None
        for k in keys:
            TrialClaim.objects.create(key=k, agency=agency)
        now = timezone.now()
        p = Period.objects.create(agency=agency, kind=Period.TRIAL, starts_at=now, ends_at=now + timedelta(days=cfg.trial_days),
                                  max_agents=cfg.trial_max_agents, max_secretaries=cfg.trial_max_secretaries)
        log(agency, "trial", f"دوره آزمایشی {cfg.trial_days} روزه شروع شد", member.name)
    return p


def seat_limit(st, role):
    return {Member.AGENT: st.max_agents, Member.SECRETARY: st.max_secretaries}.get(role)


def seat_ok(member, st):
    """Managers always have a seat; others in join order up to the plan's limit."""
    limit = seat_limit(st, member.role)
    if limit is None:
        return True
    ids = list(Member.objects.filter(agency=member.agency, role=member.role, active=True, pending=False)
               .order_by("id").values_list("id", flat=True)[:limit])
    return member.id in ids


def seats_used(agency, role):
    return Member.objects.filter(agency=agency, role=role, active=True, pending=False).count()


# ── prices ──────────────────────────────────────────────────────────────────

class QuoteError(Exception):
    pass


def _money(x):
    return int(Decimal(x).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def coupon_for(code, agency, plan, at=None):
    code = (code or "").strip()
    if not code:
        return None
    at = at or timezone.now()
    c = Coupon.objects.filter(code__iexact=code, active=True).first()
    if not c or (c.valid_from and at < c.valid_from) or (c.valid_to and at > c.valid_to):
        raise QuoteError("کد تخفیف معتبر نیست.")
    if c.max_uses and c.used >= c.max_uses:
        raise QuoteError("ظرفیت این کد تخفیف تمام شده است.")
    if c.plans.exists() and not c.plans.filter(pk=plan.pk).exists():
        raise QuoteError("این کد تخفیف برای این طرح نیست.")
    paid = Order.objects.filter(agency=agency, status=Order.PAID)
    if c.once_per_agency and paid.filter(coupon=c).exists():
        raise QuoteError("این کد تخفیف قبلاً برای آژانس شما استفاده شده است.")
    if c.first_purchase_only and paid.exists():
        raise QuoteError("این کد تخفیف فقط برای خرید اول است.")
    return c


def _credit(current, at):
    """Unused part of the current paid period, in toman (before VAT)."""
    if not current or current.kind != Period.PAID or not current.order:
        return 0
    total = (current.ends_at - current.starts_at).total_seconds()
    left = max(0.0, (current.ends_at - at).total_seconds())
    return _money(Decimal(current.order.subtotal) * Decimal(left) / Decimal(total)) if total > 0 else 0


def quote(agency, plan, coupon_code="", at=None):
    at = at or timezone.now()
    if not plan.is_active:
        raise QuoteError("این طرح قابل خرید نیست.")
    st = state(agency, at)
    credit, kind, starts = 0, Order.NEW, at
    if st.code in (TRIALING, ACTIVE):
        queued = Period.objects.filter(agency=agency, starts_at__gt=at).exists()
        bigger = plan.max_agents > st.max_agents or plan.max_secretaries > st.max_secretaries
        if st.code == ACTIVE and bigger and not queued:
            kind, credit = Order.UPGRADE, min(_credit(st.period, at), plan.price)
        else:
            kind, starts = Order.RENEW, st.ends_at
    coupon = coupon_for(coupon_code, agency, plan, at)
    rest = plan.price - credit
    discount = 0
    if coupon:
        discount = min(rest, _money(Decimal(rest) * coupon.percent / 100) + coupon.amount)
    subtotal = rest - discount
    cfg = BillingConfig.get()
    vat = _money(Decimal(subtotal) * cfg.vat_percent / 100)
    return {"plan": plan, "kind": kind, "base": plan.price, "credit": credit, "discount": discount, "coupon": coupon,
            "subtotal": subtotal, "vat_percent": cfg.vat_percent, "vat": vat, "total": subtotal + vat,
            "starts_at": starts, "ends_at": starts + timedelta(days=plan.duration_days), "status": st}


def create_order(member, plan, method, coupon_code=""):
    q = quote(member.agency, plan, coupon_code)
    if q["total"] == 0:
        method = Order.FREE
    return Order.objects.create(
        agency=member.agency, buyer=member, plan=plan, kind=q["kind"], method=method, base=q["base"], credit=q["credit"],
        discount=q["discount"], coupon=q["coupon"], vat_percent=q["vat_percent"], vat=q["vat"], total=q["total"],
        buyer_name=member.name, buyer_mobile=member.mobile or "", agency_name=member.agency.name)


def new_ref():
    """A 12-digit OrderId for the gateway, never reused."""
    while True:
        ref = 10**11 + secrets.randbelow(9 * 10**11)
        if not Payment.objects.filter(ref=ref).exists():
            return ref


@transaction.atomic
def apply_order(order, actor=""):
    """Marks a paid order and adds its period. Safe to call twice."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status == Order.PAID:
        return order
    now = timezone.now()
    agency, plan = order.agency, order.plan
    st = state(agency, now)
    if order.kind == Order.UPGRADE and st.code == ACTIVE and st.period:
        cur = Period.objects.select_for_update().get(pk=st.period.pk)
        cur.ends_at, cur.note = now, (cur.note + " · پایان با ارتقا").strip(" ·")
        cur.save(update_fields=["ends_at", "note"])
        starts = now
    elif st.code in (TRIALING, ACTIVE):
        starts = st.ends_at
    else:
        starts = now
    Period.objects.create(agency=agency, kind=Period.PAID, plan=plan, order=order, starts_at=starts,
                          ends_at=starts + timedelta(days=plan.duration_days),
                          max_agents=plan.max_agents, max_secretaries=plan.max_secretaries)
    order.status, order.paid_at, order.invoice_no = Order.PAID, now, next_invoice_no()
    order.save(update_fields=["status", "paid_at", "invoice_no", "updated_at"])
    if order.coupon_id:
        Coupon.objects.filter(pk=order.coupon_id).update(used=F("used") + 1)
    log(agency, "paid", f"{order.get_kind_display()} «{plan.name}» · فاکتور {order.invoice_no}", actor or order.buyer_name,
        order=order.pk, total=order.total, method=order.method)
    return order


@transaction.atomic
def refund(order, actor=""):
    """Records a refund and ends the order's period now (money goes back by hand, or to the Vumelk wallet)."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.status != Order.PAID:
        return order
    now = timezone.now()
    period = Period.objects.filter(order=order).first()
    if period:
        if period.starts_at >= now:
            period.delete()
        elif period.ends_at > now:
            period.ends_at = now
            period.save(update_fields=["ends_at"])
    order.status = Order.REFUNDED
    order.save(update_fields=["status", "updated_at"])
    log(order.agency, "refund", f"بازگشت وجه سفارش {order.pk}", actor, order=order.pk)
    return order


def managers(agency):
    return Member.objects.filter(agency=agency, role=Member.MANAGER, active=True)


def plans():
    return Plan.objects.filter(is_active=True, is_public=True)
