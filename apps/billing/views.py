from django.conf import settings
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt

from apps.billing import payments, services
from apps.billing.models import BillingConfig, Event, Order, Payment, Plan
from apps.billing.pna import GatewayError
from apps.billing.wallet import WalletError, wallet
from apps.crm.services.access import require_manager
from apps.crm.views.base import toast


def _manager(request):
    require_manager(request.member)
    return request.member


def index(request):
    me = request.member
    ag = me.agency
    st = request.billing or services.state(ag)
    ctx = {"st": st, "cfg": BillingConfig.get(), "plans": services.plans() if me.is_manager else [],
           "agents_used": services.seats_used(ag, "agent"), "secretaries_used": services.seats_used(ag, "secretary")}
    if me.is_manager:
        ctx["orders"] = Order.objects.filter(agency=ag).exclude(status=Order.PENDING).select_related("plan")[:30]
        ctx["periods"] = ag.billing_periods.select_related("plan").order_by("-starts_at")[:10]
        ctx["events"] = Event.objects.filter(agency=ag)[:15]
    return render(request, "billing/index.html", ctx)


def checkout(request, code):
    me = _manager(request)
    plan = get_object_or_404(Plan, code=code, is_active=True)
    cfg = BillingConfig.get()
    coupon = (request.POST.get("coupon") or request.GET.get("coupon") or "").strip()
    try:
        q = services.quote(me.agency, plan, coupon)
        err = ""
    except services.QuoteError as e:
        q, err = services.quote(me.agency, plan), str(e)
        coupon = ""
    if request.method == "POST" and request.POST.get("method") and not err:
        method = request.POST["method"]
        if method not in (Order.GATEWAY, Order.WALLET) or (method == Order.GATEWAY and not cfg.gateway_enabled) \
                or (method == Order.WALLET and not (cfg.wallet_enabled and settings.VUMELK_LINKED)):
            err = "روش پرداخت در دسترس نیست."
        else:
            order = services.create_order(me, plan, method, coupon)
            return redirect(f"/billing/orders/{order.pk}/pay/")
    balance = None
    if cfg.wallet_enabled and me.user and me.user.vumelk_user_id:
        try:
            balance = wallet().balance(me.user.vumelk_user_id, request.session.get("vm_sid", ""))
        except WalletError:
            balance = None
    return render(request, "billing/checkout.html", {"plan": plan, "q": q, "err": err, "coupon": coupon, "cfg": cfg,
                                                     "balance": balance,
                                                     "wallet_ok": cfg.wallet_enabled and settings.VUMELK_LINKED})


def pay(request, pk):
    me = _manager(request)
    order = get_object_or_404(Order, pk=pk, agency=me.agency)
    if order.status != Order.PENDING:
        return redirect(f"/billing/orders/{order.pk}/")
    if order.method == Order.FREE:
        if request.method == "POST":
            services.apply_order(order, me.name)
            return redirect(f"/billing/orders/{order.pk}/")
        return render(request, "billing/pay.html", {"order": order})
    if order.method == Order.WALLET:
        if request.method == "POST":
            ok, msg = payments.pay_with_wallet(order, me, request.session.get("vm_sid", ""))
            toast(request, msg, "ok" if ok else "err")
            return redirect(f"/billing/orders/{order.pk}/")
        return render(request, "billing/pay.html", {"order": order})
    if request.method != "POST":
        return render(request, "billing/pay.html", {"order": order})
    try:
        url = payments.start_gateway(order)
    except GatewayError as e:
        toast(request, f"درگاه پرداخت در دسترس نیست: {e}", "err")
        return redirect(f"/billing/orders/{order.pk}/")
    return redirect(url)


def result(request, pk):
    me = _manager(request)
    order = get_object_or_404(Order, pk=pk, agency=me.agency)
    return render(request, "billing/result.html", {"order": order, "last": order.payments.first(),
                                                   "st": services.state(me.agency)})


def invoice(request, pk):
    me = _manager(request)
    order = get_object_or_404(Order, pk=pk, agency=me.agency, invoice_no__isnull=False)
    return render(request, "billing/invoice.html", {"order": order, "cfg": BillingConfig.get(),
                                                    "pay": order.payments.filter(status=Payment.CONFIRMED).first()})


def _param(request, name):
    for src in (request.POST, request.GET):
        for k, v in src.items():
            if k.lower() == name.lower():
                return v
    return ""


@csrf_exempt
def pna_callback(request):
    """The bank sends the browser here (GET or POST, from pna.shaparak.ir, without our session cookie)."""
    pay_ = payments.finish_pna(_param(request, "OrderId"), _param(request, "Token"), _param(request, "status"))
    if not pay_:
        raise Http404
    return redirect(f"/billing/orders/{pay_.order_id}/")


def mock_pay(request, token):
    if settings.BILLING["GATEWAY_MODE"] != "mock":
        raise Http404
    p = get_object_or_404(Payment, token=token, provider=Payment.PNA)
    if request.method == "POST":
        status = "0" if request.POST.get("ok") else "-1"
        return redirect(f"/billing/callback/pna/?Token={token}&OrderId={p.ref}&status={status}")
    return render(request, "billing/mock_pay.html", {"p": p})
