"""Taking the money: the PNA bank gateway and the Vumelk wallet."""
import hmac
import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.billing import services
from apps.billing.models import Order, Payment
from apps.billing.pna import GatewayError, gateway
from apps.billing.wallet import Insufficient, Unknown, WalletError, wallet

log = logging.getLogger("apps.billing")


def callback_url():
    return settings.VUMELK["CRM_BASE_URL"].rstrip("/") + "/billing/callback/pna/"


def start_gateway(order):
    """Asks PNA for a token; returns the bank page URL. Raises GatewayError."""
    pay = Payment.objects.create(order=order, provider=Payment.PNA, ref=services.new_ref(),
                                 amount=order.total * settings.BILLING["RIAL_FACTOR"])
    try:
        token, raw = gateway().sale(pay.ref, pay.amount, callback_url(), order.buyer_mobile)
    except GatewayError as e:
        pay.status, pay.error = Payment.FAILED, str(e)[:300]
        pay.save(update_fields=["status", "error", "updated_at"])
        raise
    pay.token, pay.status = token, Payment.REDIRECTED
    pay.note("sale", raw)
    pay.save(update_fields=["token", "status", "raw", "updated_at"])
    return gateway().pay_url(token)


def finish_pna(ref, token, bank_status):
    """Handles the bank's return. Returns the payment, or None if it is not ours."""
    pay = Payment.objects.filter(provider=Payment.PNA, ref=ref).select_related("order").first() if str(ref).isdigit() else None
    if not pay or not pay.token or not hmac.compare_digest(pay.token, str(token or "")):
        return None
    if str(bank_status) != "0":
        with transaction.atomic():
            p = Payment.objects.select_for_update().get(pk=pay.pk)
            if p.status == Payment.REDIRECTED:
                p.status, p.error = Payment.FAILED, f"لغو یا خطا در درگاه (status={bank_status})"
                p.save(update_fields=["status", "error", "updated_at"])
                _fail_order(p.order)
        return pay
    confirm(pay)
    pay.refresh_from_db()
    return pay


def confirm(pay):
    """Confirms with the bank and applies the order. One payment is confirmed once, however often it is called."""
    with transaction.atomic():
        p = Payment.objects.select_for_update().select_related("order").get(pk=pay.pk)
        if p.status in (Payment.CONFIRMED, Payment.FAILED):
            return p
        p.tries += 1
        try:
            res = gateway().confirm(p.token)
        except GatewayError as e:
            # the bank could not be asked: keep it open for billing_tick to try again
            p.status, p.error = Payment.UNKNOWN, str(e)[:300]
            p.save(update_fields=["status", "error", "tries", "updated_at"])
            return p
        p.note("confirm", res["raw"])
        if not res["ok"]:
            p.status, p.error = Payment.FAILED, f"تأیید نشد (status={res['status']})"
            p.save(update_fields=["status", "error", "tries", "raw", "updated_at"])
            _fail_order(p.order)
            return p
        if res["amount"] is not None and res["amount"] != p.amount:
            ok = gateway().reverse(p.token)
            p.status, p.error = Payment.FAILED, f"مبلغ تأییدشده ({res['amount']}) با سفارش ({p.amount}) یکی نیست؛ برگشت: {'بله' if ok else 'ناموفق'}"
            p.save(update_fields=["status", "error", "tries", "raw", "updated_at"])
            _fail_order(p.order)
            services.log(p.order.agency, "payment_mismatch", p.error, order=p.order_id)
            return p
        p.status, p.rrn, p.card, p.error = Payment.CONFIRMED, res["rrn"], res["card"], ""
        p.save(update_fields=["status", "rrn", "card", "error", "tries", "raw", "updated_at"])
        services.apply_order(p.order)
        return p


def _fail_order(order):
    if order.status == Order.PENDING and not order.payments.exclude(status=Payment.FAILED).exists():
        order.status = Order.FAILED
        order.save(update_fields=["status", "updated_at"])


def pay_with_wallet(order, member, sid):
    """Debits the manager's Vumelk wallet. Returns (ok, message)."""
    if not settings.VUMELK_LINKED:
        return False, "اتصال به ویوملک هنوز فعال نشده است."
    if not member.user or not member.user.vumelk_user_id:
        return False, "حساب ویوملک شما شناخته نشد."
    pay = Payment.objects.create(order=order, provider=Payment.WALLET, ref=services.new_ref(), amount=order.total)
    key = f"crm-pay-{pay.ref}"
    try:
        res = wallet().debit(member.user.vumelk_user_id, sid, order.total, key,
                             f"اشتراک CRM · {order.plan.name}", f"crm-order-{order.pk}")
    except Insufficient as e:
        pay.status, pay.error = Payment.FAILED, str(e)
        pay.save(update_fields=["status", "error", "updated_at"])
        _fail_order(order)
        return False, str(e)
    except Unknown as e:
        pay.status, pay.error = Payment.UNKNOWN, str(e)
        pay.save(update_fields=["status", "error", "updated_at"])
        return False, "نتیجه پرداخت هنوز معلوم نیست. چند دقیقه دیگر وضعیت اشتراک را ببینید؛ اگر مبلغ کم شده باشد، اشتراک خودکار فعال می‌شود."
    except WalletError as e:
        pay.status, pay.error = Payment.FAILED, str(e)[:300]
        pay.save(update_fields=["status", "error", "updated_at"])
        _fail_order(order)
        return False, str(e)
    with transaction.atomic():
        pay.status, pay.wallet_debit_id = Payment.CONFIRMED, res["id"]
        pay.note("debit", res)
        pay.save(update_fields=["status", "wallet_debit_id", "raw", "updated_at"])
        services.apply_order(order, member.name)
    return True, "پرداخت از کیف پول ویوملک انجام شد."


def reconcile(now=None):
    """Settles payments whose result we never learned. Returns how many changed."""
    now = now or timezone.now()
    changed = 0
    # bank: the user left the bank page, or the callback was lost
    for p in Payment.objects.filter(provider=Payment.PNA, status__in=[Payment.REDIRECTED, Payment.UNKNOWN],
                                    created_at__lt=now - timedelta(minutes=20)):
        before = p.status
        if p.created_at < now - timedelta(days=1):
            p.status, p.error = Payment.FAILED, (p.error + " · پس از ۲۴ ساعت بسته شد").strip(" ·")
            p.save(update_fields=["status", "error", "updated_at"])
            _fail_order(p.order)
        else:
            p = confirm(p)
        changed += p.status != before
    # wallet: the answer was lost; ask Vumelk by the same key
    for p in Payment.objects.filter(provider=Payment.WALLET, status=Payment.UNKNOWN):
        try:
            found = wallet().find(f"crm-pay-{p.ref}")
        except WalletError:
            continue
        if found and found.get("status", "done") in ("done", "paid", "success", None):
            with transaction.atomic():
                p.status, p.wallet_debit_id = Payment.CONFIRMED, found["id"]
                p.save(update_fields=["status", "wallet_debit_id", "updated_at"])
                services.apply_order(p.order)
            changed += 1
        elif found is None and p.created_at < now - timedelta(hours=1):
            p.status, p.error = Payment.FAILED, "برداشتی در ویوملک ثبت نشده بود"
            p.save(update_fields=["status", "error", "updated_at"])
            _fail_order(p.order)
            changed += 1
    return changed
