import datetime as dt
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import Agency
from apps.crm.models import Notification, Property
from apps.crm.services import ads
from apps.crm.tests import AGENT, MANAGER, login
from apps.integrations import outbox
from apps.integrations.models import OutboundJob
from apps.integrations.vumelk import Conflict, MockClient, VumelkError


class Flaky(MockClient):
    """Vumelk that fails the first `down` calls, then answers."""

    def __init__(self, down=1, error=None):
        self.down, self.error, self.calls = down, error, 0

    def _maybe(self):
        self.calls += 1
        if self.calls <= self.down:
            raise self.error or VumelkError("timeout")

    def update_ad(self, prop):
        self._maybe()
        return super().update_ad(prop)

    def deactivate_ad(self, prop):
        self._maybe()

    def delete_ad(self, prop):
        self._maybe()


class OutboxTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", allow_live=True, verbosity=0)
        cls.agency = Agency.objects.get(vumelk_agency_id="demo-parseh")

    def setUp(self):
        self.p = Property.objects.filter(agency=self.agency, ad_status="published").exclude(ad_id=None).first()

    def use(self, api):
        a = mock.patch("apps.crm.services.ads.client", return_value=api)
        b = mock.patch("apps.integrations.outbox.client", return_value=api)
        a.start(); b.start()
        self.addCleanup(a.stop); self.addCleanup(b.stop)

    def due(self):
        OutboundJob.objects.update(next_at=timezone.now())
        return outbox.run_due()

    def test_failed_push_is_queued_and_sent_by_the_worker(self):
        api = Flaky(down=1)
        self.use(api)
        ads.push_update(self.p, self.p.agent)
        self.p.refresh_from_db()
        self.assertTrue(self.p.sync_error)
        job = OutboundJob.objects.get(property=self.p)
        self.assertEqual(job.kind, "push_ad")
        self.assertGreater(job.next_at, timezone.now())
        self.assertEqual(outbox.run_due(), 0)   # not due yet
        self.assertEqual(self.due(), 1)
        self.p.refresh_from_db()
        self.assertFalse(self.p.sync_error)
        self.assertTrue(OutboundJob.objects.get(pk=job.pk).done)

    def test_one_open_job_per_file(self):
        self.use(Flaky(down=5))
        ads.push_update(self.p, self.p.agent)
        ads.push_update(self.p, self.p.agent)
        self.assertEqual(OutboundJob.objects.filter(property=self.p, done=False).count(), 1)

    def test_backoff_grows_then_gives_up_after_a_day(self):
        self.use(Flaky(down=100))
        job = outbox.enqueue("push_ad", self.p, "timeout")
        self.due()
        job.refresh_from_db()
        self.assertEqual(job.attempts, 1)
        self.assertGreater(job.next_at, timezone.now() + dt.timedelta(seconds=10))
        OutboundJob.objects.filter(pk=job.pk).update(created_at=timezone.now() - dt.timedelta(hours=25))
        self.due()
        job.refresh_from_db()
        self.assertTrue(job.done and job.failed)
        self.assertTrue(Notification.objects.filter(member=self.p.agent, text__contains="به ویوملک نرسید").exists())

    def test_conflict_is_not_retried(self):
        self.use(Flaky(down=1, error=Conflict({"version": 9})))
        outbox.enqueue("push_ad", self.p)
        self.due()
        job = OutboundJob.objects.get(property=self.p)
        self.assertTrue(job.failed)
        self.p.refresh_from_db()
        self.assertTrue(self.p.sync_error)

    def test_delete_is_queued_then_archives(self):
        self.use(Flaky(down=1))
        self.assertEqual(ads.delete(self.p, self.p.agent), "queued")
        self.p.refresh_from_db()
        self.assertNotEqual(self.p.status, "archived")
        self.due()
        self.p.refresh_from_db()
        self.assertEqual((self.p.status, self.p.ad_id), ("archived", None))

    def test_closing_status_queues_deactivate(self):
        self.use(Flaky(down=1))
        ads.set_status(self.p, "sold", self.p.agent)
        self.assertTrue(OutboundJob.objects.filter(property=self.p, kind="deactivate_ad").exists())
        self.due()
        self.p.refresh_from_db()
        self.assertFalse(self.p.sync_error)

    def test_worker_once(self):
        self.use(Flaky(down=0))
        outbox.enqueue("push_ad", self.p)
        OutboundJob.objects.update(next_at=timezone.now())
        call_command("vumelk_worker", "--once", stdout=mock.MagicMock())
        self.assertFalse(OutboundJob.objects.filter(done=False).exists())


class LiveTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", allow_live=True, verbosity=0)
        cls.agency = Agency.objects.get(vumelk_agency_id="demo-parseh")

    def test_unchanged_answer_is_tiny(self):
        c = login(MANAGER)
        v = Agency.objects.get(pk=self.agency.pk).live_version
        self.assertEqual(c.get(f"/live/?v={v}").json(), {"v": v, "same": True})

    def test_change_bumps_version_and_sends_counts_and_notifications(self):
        c = login(AGENT)
        page = c.get("/")
        v = Agency.objects.get(pk=self.agency.pk).live_version
        self.assertContains(page, f'data-live="{v}"')
        last = Notification.objects.order_by("-id").values_list("id", flat=True).first() or 0
        Notification.objects.create(agency=self.agency, text="سرنخ تازه از ویوملک", url="/leads/")
        js = c.get(f"/live/?v={v}&n={last}").json()
        self.assertGreater(js["v"], v)
        self.assertIn("unread", js["counts"])
        self.assertEqual(js["notifs"][0]["text"], "سرنخ تازه از ویوملک")

    def test_poll_does_not_touch_the_vumelk_session(self):
        c = login(MANAGER)
        s = c.session
        s["vm_sid"], s["vm_checked"] = "sid-1", 0
        s.save()
        with self.settings(VUMELK={**__import__("django.conf").conf.settings.VUMELK, "MODE": "live"}), \
                mock.patch("apps.accounts.sso.still_open") as still_open:
            r = c.get("/live/?v=0")
        self.assertEqual(r.status_code, 200)
        still_open.assert_not_called()
