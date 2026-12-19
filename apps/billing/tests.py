from datetime import timedelta
from unittest import mock

from django.conf import settings
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import Agency, Member
from apps.billing import payments, services
from apps.billing.models import BillingConfig, Coupon, Event, Order, Payment, Period, Plan
from apps.billing.pna import PnaGateway
from apps.crm.tests import AGENT, AGENT2, MANAGER, SECRETARY, login

BILLING_ON = {**settings.BILLING, "ENFORCE": True, "GATEWAY_MODE": "mock"}


@override_settings(DEMO_OTP="12345", BILLING=BILLING_ON,
                   VUMELK={**settings.VUMELK, "MODE": "mock", "WEBHOOK_SECRET": "s3cret"})
class BillingTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", allow_live=True, verbosity=0)
        cls.agency = Agency.objects.get(vumelk_agency_id="demo-parseh")
        Plan.objects.update(is_active=False)
        cls.monthly = Plan.objects.create(name="پایه ماهانه", code="t-month", duration_days=30, price=1_000_000,
                                          max_agents=5, max_secretaries=2)
        cls.big = Plan.objects.create(name="بزرگ ماهانه", code="t-big", duration_days=30, price=2_000_000,
                                      max_agents=20, max_secretaries=5)

    def member(self, mobile):
        return Member.objects.get(agency=self.agency, mobile=mobile)

    def paid(self, plan, days_ago=0):
        start = timezone.now() - timedelta(days=days_ago)
        o = Order.objects.create(agency=self.agency, plan=plan, kind="new", method="gateway", base=plan.price,
                                 total=plan.price, status=Order.PAID, paid_at=start)
        return Period.objects.create(agency=self.agency, kind="paid", plan=plan, order=o, starts_at=start,
                                     ends_at=start + timedelta(days=plan.duration_days),
                                     max_agents=plan.max_agents, max_secretaries=plan.max_secretaries)


class StateTests(BillingTestCase):
    def test_manager_first_visit_starts_one_trial(self):
        c = login(MANAGER)
        self.assertEqual(c.get("/").status_code, 200)
        st = services.state(self.agency)
        self.assertEqual(st.code, services.TRIALING)
        self.assertEqual(st.days_left, BillingConfig.get().trial_days)
        Period.objects.all().delete()
        # the claim stays: a second trial is never given
        self.assertIsNone(services.ensure_trial(self.member(MANAGER)))

    def test_agent_before_manager_sees_notice(self):
        r = login(AGENT).get("/")
        self.assertEqual(r.status_code, 402)
        self.assertContains(r, "هنوز فعال نشده", status_code=402)

    def test_grace_then_expired_read_only(self):
        self.paid(self.monthly, days_ago=33)
        self.assertEqual(services.state(self.agency).code, services.GRACE)
        c = login(MANAGER)
        self.assertEqual(c.get("/").status_code, 200)
        Period.objects.update(ends_at=timezone.now() - timedelta(days=30))
        self.assertEqual(services.state(self.agency).code, services.EXPIRED)
        self.assertEqual(c.get("/files/").status_code, 200)  # read
        r = c.post("/leads/", {"x": 1}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(r.status_code, 402)
        self.assertEqual(login(AGENT).get("/").status_code, 402)

    def test_suspension_does_not_stop_the_clock(self):
        p = self.paid(self.monthly)
        end = p.ends_at
        self.agency.vumelk_connected = False
        self.agency.save()
        self.assertEqual(services.state(self.agency).ends_at, end)

    def test_seats_follow_join_order(self):
        cfg = BillingConfig.get()
        self.paid(Plan.objects.create(name="یک", code="t-one", duration_days=30, price=10, max_agents=1, max_secretaries=1))
        agents = list(Member.objects.filter(agency=self.agency, role="agent", active=True, pending=False).order_by("id"))
        self.assertGreater(len(agents), 1)
        st = services.state(self.agency)
        self.assertTrue(services.seat_ok(agents[0], st))
        self.assertFalse(services.seat_ok(agents[1], st))
        self.assertTrue(services.seat_ok(self.member(MANAGER), st))
        self.assertIsNotNone(cfg)


class QuoteTests(BillingTestCase):
    def test_renew_starts_after_current_period(self):
        p = self.paid(self.monthly, days_ago=10)
        q = services.quote(self.agency, self.monthly)
        self.assertEqual(q["kind"], Order.RENEW)
        self.assertEqual(q["starts_at"], p.ends_at)
        self.assertEqual(q["vat"], 100_000)
        self.assertEqual(q["total"], 1_100_000)

    def test_upgrade_credits_unused_days(self):
        self.paid(self.monthly, days_ago=15)
        q = services.quote(self.agency, self.big)
        self.assertEqual(q["kind"], Order.UPGRADE)
        self.assertAlmostEqual(q["credit"], 500_000, delta=1000)

    def test_coupon_rules(self):
        Coupon.objects.create(code="OFF20", percent=20)
        q = services.quote(self.agency, self.monthly, "off20")
        self.assertEqual(q["discount"], 200_000)
        with self.assertRaises(services.QuoteError):
            services.quote(self.agency, self.monthly, "NOPE")

    def test_apply_twice_adds_one_period(self):
        o = services.create_order(self.member(MANAGER), self.monthly, Order.GATEWAY)
        services.apply_order(o)
        services.apply_order(o)
        self.assertEqual(Period.objects.filter(order=o).count(), 1)
        o.refresh_from_db()
        self.assertEqual(o.invoice_no, 1)


class GatewayFlowTests(BillingTestCase):
    def test_mock_gateway_round_trip(self):
        c = login(MANAGER)
        r = c.post(f"/billing/checkout/{self.monthly.code}/", {"method": "gateway"})
        order = Order.objects.get()
        self.assertRedirects(r, f"/billing/orders/{order.pk}/pay/", fetch_redirect_response=False)
        r = c.post(f"/billing/orders/{order.pk}/pay/")
        pay = Payment.objects.get()
        self.assertEqual(pay.amount, order.total * 10)  # rials
        self.assertTrue(r["Location"].startswith("/billing/mock-pay/"))
        # the bank returns without our cookie
        from django.test import Client
        r = Client().get("/billing/callback/pna/", {"Token": pay.token, "OrderId": pay.ref, "status": "0"})
        self.assertEqual(r.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.PAID)
        self.assertEqual(c.get(f"/billing/invoices/{order.pk}/").status_code, 200)

    def test_wrong_token_changes_nothing(self):
        o = services.create_order(self.member(MANAGER), self.monthly, Order.GATEWAY)
        payments.start_gateway(o)
        pay = Payment.objects.get()
        from django.test import Client
        r = Client().post("/billing/callback/pna/", {"Token": "forged", "OrderId": pay.ref, "status": "0"})
        self.assertEqual(r.status_code, 404)
        o.refresh_from_db()
        self.assertEqual(o.status, Order.PENDING)

    def test_cancel_at_bank_fails_order(self):
        o = services.create_order(self.member(MANAGER), self.monthly, Order.GATEWAY)
        payments.start_gateway(o)
        pay = Payment.objects.get()
        payments.finish_pna(pay.ref, pay.token, "-1")
        o.refresh_from_db()
        self.assertEqual(o.status, Order.FAILED)

    def test_confirm_amount_mismatch_reverses(self):
        o = services.create_order(self.member(MANAGER), self.monthly, Order.GATEWAY)
        payments.start_gateway(o)
        pay = Payment.objects.get()
        fake = mock.Mock()
        fake.confirm.return_value = {"ok": True, "status": "0", "rrn": "123", "card": "", "amount": 5, "raw": {}}
        fake.reverse.return_value = True
        with mock.patch("apps.billing.payments.gateway", return_value=fake):
            payments.finish_pna(pay.ref, pay.token, "0")
        fake.reverse.assert_called_once()
        o.refresh_from_db()
        self.assertEqual(o.status, Order.FAILED)

    def test_unknown_confirm_is_retried_by_tick(self):
        o = services.create_order(self.member(MANAGER), self.monthly, Order.GATEWAY)
        payments.start_gateway(o)
        pay = Payment.objects.get()
        from apps.billing.pna import GatewayError
        fake = mock.Mock()
        fake.confirm.side_effect = GatewayError("timeout")
        with mock.patch("apps.billing.payments.gateway", return_value=fake):
            payments.finish_pna(pay.ref, pay.token, "0")
        pay.refresh_from_db()
        self.assertEqual(pay.status, Payment.UNKNOWN)
        Payment.objects.update(created_at=timezone.now() - timedelta(minutes=30))
        call_command("billing_tick", verbosity=0)
        o.refresh_from_db()
        self.assertEqual(o.status, Order.PAID)

    def test_pna_client_requests(self):
        calls = []

        def post(url, json, headers, timeout):
            calls.append((url, json))
            r = mock.Mock(ok=True, status_code=200)
            r.json.return_value = {"status": 0, "token": "abc"} if url.endswith("NormalSale") else \
                {"status": 0, "RRN": "777", "CardNumberMasked": "6037***1234", "Amount": 11000000}
            return r
        with override_settings(BILLING={**BILLING_ON, "PNA_CORPORATION_PIN": "PIN"}), mock.patch("apps.billing.pna.requests.post", post):
            g = PnaGateway()
            token, _ = g.sale(123456789012, 11000000, "https://crm.vumelk.ir/billing/callback/pna/")
            res = g.confirm(token)
        self.assertEqual(calls[0][1]["CorporationPin"], "PIN")
        self.assertEqual(calls[0][1]["Amount"], 11000000)
        self.assertTrue(calls[1][0].endswith("/mhipg/api/Payment/confirm"))
        self.assertTrue(res["ok"])
        self.assertEqual(res["amount"], 11000000)


class WalletTests(BillingTestCase):
    def test_wallet_payment(self):
        c = login(MANAGER)
        c.post(f"/billing/checkout/{self.monthly.code}/", {"method": "wallet"})
        order = Order.objects.get()
        c.post(f"/billing/orders/{order.pk}/pay/")
        order.refresh_from_db()
        self.assertEqual(order.status, Order.PAID)
        self.assertEqual(order.payments.get().provider, Payment.WALLET)

    def test_only_manager_buys(self):
        c = login(MANAGER)
        c.get("/")
        self.assertEqual(login(SECRETARY).get(f"/billing/checkout/{self.monthly.code}/").status_code, 403)


class ReminderTests(BillingTestCase):
    def test_reminders_once(self):
        self.paid(self.monthly, days_ago=27)
        call_command("billing_tick", verbosity=0)
        call_command("billing_tick", verbosity=0)
        self.assertEqual(Event.objects.filter(kind="reminder").count(), 1)


class ContractLockTests(BillingTestCase):
    def test_agent_and_secretary_never_see_contracts(self):
        from apps.crm.services import access
        access.save_role_levels(self.agency, "agent", {"contracts": "all"})
        self.assertEqual(access.role_levels(self.agency, "agent")["contracts"], "none")
        self.assertEqual(access.role_levels(self.agency, "secretary")["contracts"], "none")
        self.assertEqual(access.role_levels(self.agency, "manager")["contracts"], "all")


class PageTests(BillingTestCase):
    def test_pages_render(self):
        c = login(MANAGER)
        self.assertContains(c.get("/billing/"), self.monthly.name)
        self.assertContains(c.get(f"/billing/checkout/{self.big.code}/"), "مالیات")
        self.assertNotContains(c.get("/"), "روز از دوره آزمایشی")
        Period.objects.update(ends_at=timezone.now() + timedelta(days=3))
        self.assertContains(c.get("/"), "روز از دوره آزمایشی")


@override_settings(DEMO_OTP="12345", VUMELK={**settings.VUMELK, "MODE": "mock", "WEBHOOK_SECRET": "s3cret"})
class SyncTests(TestCase):
    """Vumelk is the source of truth for members, roles and the agency."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", allow_live=True, verbosity=0)
        cls.agency = Agency.objects.get(vumelk_agency_id="demo-parseh")

    def test_member_updated_changes_role_name_and_active(self):
        from apps.integrations import events
        m = Member.objects.get(agency=self.agency, mobile=AGENT)
        events.HANDLERS["member.updated"](self.agency, {"mobile": AGENT, "role": "secretary", "name": "نام تازه"})
        m.refresh_from_db()
        self.assertEqual((m.role, m.name), ("secretary", "نام تازه"))
        events.HANDLERS["member.updated"](self.agency, {"mobile": AGENT, "active": False})
        m.refresh_from_db()
        self.assertFalse(m.active)

    def test_member_event_never_demotes_the_manager(self):
        from apps.integrations import events
        events.HANDLERS["member.updated"](self.agency, {"mobile": MANAGER, "role": "consultant"})
        self.assertEqual(Member.objects.get(agency=self.agency, mobile=MANAGER).role, "manager")

    def test_suspended_agency_is_closed_and_reopened(self):
        from apps.integrations import events
        c = login(MANAGER)
        events.HANDLERS["agency.suspended"](self.agency, {})
        self.assertRedirects(c.get("/"), "/accounts/suspended/", fetch_redirect_response=False)
        self.agency.refresh_from_db()
        events.HANDLERS["agency.approved"](self.agency, {})
        c = login(MANAGER)
        self.assertEqual(c.get("/").status_code, 200)

    def test_agency_updated(self):
        from apps.integrations import events
        events.HANDLERS["agency.updated"](self.agency, {"name": "املاک نو", "state": 0})
        self.agency.refresh_from_db()
        self.assertEqual(self.agency.name, "املاک نو")
        self.assertTrue(self.agency.suspended)

    def test_sign_in_refreshes_role(self):
        from apps.accounts import sso
        m = Member.objects.get(agency=self.agency, mobile=AGENT)
        sso.link_profile({"mobile": AGENT, "id": "u-agent", "agency_id": "demo-parseh", "role": "secretary"})
        m.refresh_from_db()
        self.assertEqual(m.role, "secretary")

    @override_settings(VUMELK={**settings.VUMELK, "MODE": "live"})
    def test_members_are_managed_on_vumelk_in_live_mode(self):
        from django.test import Client
        from apps.accounts.models import DeviceSession
        mgr = Member.objects.get(agency=self.agency, mobile=MANAGER)
        c = Client()
        c.force_login(mgr.user)
        s = c.session
        s["member_id"], s["otp_ok"] = mgr.pk, True
        s.save()
        DeviceSession.objects.create(user=mgr.user, session_key=c.session.session_key, device="t")
        before = Member.objects.filter(agency=self.agency).count()
        c.post("/settings/members/", {"action": "invite", "name": "تست", "mobile": "09120000000", "role": "agent"})
        self.assertEqual(Member.objects.filter(agency=self.agency).count(), before)
        self.assertContains(c.get("/settings/members/"), "مدیریت اعضا در ویوملک")


@override_settings(VUMELK={**settings.VUMELK, "MODE": "live", "API_BASE": "https://vumelk.test/api", "API_TOKEN": "t"})
class LiveWalletTests(TestCase):
    """The HTTP status decides what an answer means, never the wording of an error."""

    def answer(self, status, body):
        r = mock.Mock(status_code=status)
        r.json.return_value = body
        return mock.patch("apps.billing.wallet.requests.request", return_value=r)

    def test_debit_not_found_by_key_is_none(self):
        from apps.billing.wallet import LiveWallet
        with self.answer(404, {"message": "Not Found", "code": "not_found"}):
            self.assertIsNone(LiveWallet().find("crm-pay-1"))

    def test_a_404_in_the_wording_of_another_error_is_not_taken_for_not_found(self):
        from apps.billing.wallet import LiveWallet, WalletError
        with self.answer(422, {"message": "debit 404 is invalid"}), self.assertRaises(WalletError):
            LiveWallet().find("crm-pay-1")

    def test_found_debit(self):
        from apps.billing.wallet import LiveWallet
        with self.answer(200, {"data": {"id": 77, "status": "done"}}) as req:
            self.assertEqual(LiveWallet().find("crm-pay-1"), {"id": "77", "status": "done"})
        self.assertTrue(req.call_args.args[1].endswith("/integration/wallet/debits/by-key/crm-pay-1"))

    def test_server_error_is_unknown(self):
        from apps.billing.wallet import LiveWallet, Unknown
        with self.answer(503, {}), self.assertRaises(Unknown):
            LiveWallet().find("crm-pay-1")
