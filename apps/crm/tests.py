import base64
import hashlib
import hmac
import io
import json
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import Agency, DeviceSession, Member, OTPCode
from apps.crm.models import (AccessLog, Activity, Ad, Boundary, BoundaryMiss, County, Village, Case, NetworkMatch, NetworkMembership, NetworkRequest, City, Contact, Contract, CoopRequest, Demand, District, Lead,
                             Neighborhood, Notification, PipelineStage, Property, PropertyPhoto, Prospect, Province, RoutingLog, VisitRequest)
from apps.crm.services import access, adimport, ads, boundaries, matching, network, photos, pipeline, places, routing
from apps.crm import fa as F
from apps.crm.management.commands.build_boundaries import classify
from apps.crm.services import defaults, numbering
from apps.crm.views import properties as views_properties
from apps.integrations import neshan, vumelk
from apps.integrations.models import NeshanConfig, WebhookEvent
from apps.integrations.vault import VaultError
from apps.integrations.vumelk import NotReady


def login(mobile):
    c = Client()
    c.get("/accounts/sso/start/")
    c.post("/accounts/sso/mock/", {"mobile": mobile})
    r = c.post("/accounts/otp/", {"code": "12345"})
    assert r.status_code == 302, r.status_code
    return c


MANAGER, AGENT, AGENT2, SECRETARY = "09121001120", "09123334455", "09125556677", "09129990011"


@override_settings(DEMO_OTP="12345", VUMELK={**__import__("django.conf").conf.settings.VUMELK, "MODE": "mock", "WEBHOOK_SECRET": "s3cret"})
class CRMTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", allow_live=True, verbosity=0)
        cls.agency = Agency.objects.get(vumelk_agency_id="demo-parseh")

    def member(self, mobile):
        return Member.objects.get(agency=self.agency, mobile=mobile)


class MatchingTests(CRMTestCase):
    def test_deal_type_is_required(self):
        d = Demand.objects.filter(agency=self.agency, deal="sale").first()
        rent = Property.objects.filter(agency=self.agency, deal="rent", status="active").first()
        self.assertIsNone(matching.match(matching.DemandContext(d), rent))

    def test_only_active_or_pricing_files_match(self):
        d = Demand.objects.filter(agency=self.agency, deal="sale").first()
        sold = Property.objects.filter(agency=self.agency, deal="sale", status="sold").first()
        self.assertIsNone(matching.match(matching.DemandContext(d), sold))

    def test_full_match_and_missing_required_cap(self):
        hood = Neighborhood.objects.get(name="سعادت‌آباد")
        agent = self.member(AGENT)
        owner = Contact.objects.first()
        p = Property.objects.create(agency=self.agency, agent=agent, owner=owner, deal="sale", neighborhood=hood, size=120,
                                    rooms=3, price=14_000_000_000, floor_price=13_500_000_000, status="active",
                                    features=["آسانسور"], title="t")
        d = Demand.objects.create(agency=self.agency, contact=owner, agent=agent, deal="sale", budget_min=12_000_000_000,
                                  budget_max=15_000_000_000, size_min=100, size_max=140, rooms_min=2, musts=["آسانسور"])
        d.neighborhoods.add(hood)
        self.assertEqual(matching.match(matching.DemandContext(d), p).score, 100)
        d.musts = ["آسانسور", "پارکینگ"]
        d.save()
        m = matching.match(matching.DemandContext(d), p)
        self.assertEqual(m.score, 60)  # capped: a required feature is missing
        self.assertEqual([c.state for c in m.criteria if c.key == "must"], ["on", "off"])

    def test_adjacent_region_is_half(self):
        agent, owner = self.member(AGENT), Contact.objects.first()
        p = Property.objects.create(agency=self.agency, agent=agent, owner=owner, deal="sale",
                                    neighborhood=Neighborhood.objects.get(name="پونک"), size=120, rooms=3,
                                    price=14_000_000_000, status="active", title="t")
        d = Demand.objects.create(agency=self.agency, contact=owner, agent=agent, deal="sale", budget_min=12_000_000_000,
                                  budget_max=15_000_000_000, size_min=100, size_max=140, rooms_min=2)
        d.neighborhoods.add(Neighborhood.objects.get(name="سعادت‌آباد"))
        m = matching.match(matching.DemandContext(d), p)
        self.assertEqual(m.criteria[0].state, "half")
        self.assertEqual(m.score, 85)


class AccessTests(CRMTestCase):
    def test_login_requires_otp_and_tracks_device(self):
        c = Client()
        c.post("/accounts/sso/mock/", {"mobile": AGENT})
        self.assertEqual(c.post("/accounts/otp/", {"code": "00000"}).status_code, 200)
        self.assertEqual(c.get("/").status_code, 302)
        c.post("/accounts/otp/", {"code": "12345"})
        self.assertEqual(c.get("/").status_code, 200)
        self.assertTrue(DeviceSession.objects.filter(user__mobile=AGENT).exists())

    def test_remote_logout_expires_session(self):
        a, b = login(AGENT), login(AGENT)
        b.post("/devices/", {})  # sign out every other device
        r = a.get("/")
        self.assertRedirects(r, "/accounts/expired/", fetch_redirect_response=False)

    def test_detached_member(self):
        c = login(AGENT2)
        Member.objects.filter(mobile=AGENT2).update(active=False)
        self.assertRedirects(c.get("/"), "/accounts/detached/", fetch_redirect_response=False)

    def test_role_sections(self):
        self.assertEqual(login(AGENT).get("/reports/").status_code, 403)
        sec = login(SECRETARY)
        for u in ("/cases/", "/contracts/", "/reports/", "/access/"):
            self.assertEqual(sec.get(u).status_code, 403, u)
        self.assertEqual(login(MANAGER).get("/access/").status_code, 200)

    def test_agent_sees_own_and_non_private_files(self):
        me = self.member(AGENT)
        other_private = Property.objects.filter(agency=self.agency, visibility="private").exclude(agent=me).first()
        self.assertEqual(login(AGENT).get(f"/files/{other_private.pk}/").status_code, 403)

    def test_secretary_cannot_reveal(self):
        p = Property.objects.filter(agency=self.agency).first()
        r = login(SECRETARY).post(f"/files/{p.pk}/reveal/", {"reason": "x"})
        self.assertEqual(r.status_code, 403)

    def test_reveal_is_logged(self):
        p = Property.objects.filter(agency=self.agency, agent=self.member(AGENT)).first()
        n = AccessLog.objects.filter(action="reveal").count()
        r = login(AGENT).post(f"/files/{p.pk}/reveal/", {"reason": "هماهنگی بازدید"})
        self.assertTrue(r.json()["ok"])
        self.assertEqual(AccessLog.objects.filter(action="reveal").count(), n + 1)

    def test_export_requires_manager_and_otp(self):
        self.assertEqual(login(AGENT).post("/files/export/", {"code": "12345"}).status_code, 403)
        m = login(MANAGER)
        m.post("/otp/export/")
        r = m.post("/files/export/", {"code": "12345"})
        self.assertEqual(r["Content-Type"], "text/csv; charset=utf-8")
        body = r.content.decode("utf-8-sig")
        self.assertIn("***", body)
        for c in Contact.objects.filter(agency=self.agency)[:5]:
            self.assertNotIn(c.mobile, body)


class PermissionTableTests(CRMTestCase):
    def save(self, client, **levels):
        data = {"action": "save"}
        for role in ("agent", "secretary"):
            for key, value in access.role_levels(self.agency, role).items():
                data[f"{role}__{key}"] = levels.get(f"{role}__{key}", value)
        return client.post("/settings/access/", data)

    def test_only_the_manager_edits_the_table(self):
        page = login(MANAGER).get("/settings/access/").content.decode()
        self.assertIn('name="agent__reports"', page)
        self.assertNotIn('name="agent__reports"', login(AGENT).get("/settings/access/").content.decode())
        self.assertEqual(self.save(login(AGENT), agent__reports="yes").status_code, 403)
        self.assertEqual(access.role_levels(self.agency, "agent")["reports"], "no")

    def test_granted_permissions_apply_at_once_and_are_logged(self):
        self.save(login(MANAGER), agent__reports="yes", agent__export="yes", secretary__owner_phone="reason")
        agent = login(AGENT)
        self.assertEqual(agent.get("/reports/").status_code, 200)
        agent.post("/otp/export/")
        self.assertEqual(agent.post("/files/export/", {"code": "12345"})["Content-Type"], "text/csv; charset=utf-8")
        self.assertTrue(access.can_reveal(self.member(SECRETARY)))
        entry = AccessLog.objects.filter(agency=self.agency, action="perms").latest("at")
        self.assertIn("گزارش‌ها", entry.target)

    def test_revoked_permissions_close_pages(self):
        self.save(login(MANAGER), agent__files_edit="none", agent__contracts="none", agent__files="own")
        agent = login(AGENT)
        self.assertEqual(agent.get("/files/new/").status_code, 403)
        self.assertEqual(agent.get("/contracts/").status_code, 403)
        me = self.member(AGENT)
        self.assertFalse(access.properties(me).exclude(agent=me).exists())

    def test_secretary_can_get_cases(self):
        self.save(login(MANAGER), secretary__cases="all")
        self.assertEqual(login(SECRETARY).get("/cases/").status_code, 200)

    def test_manager_always_has_everything_and_bad_levels_are_ignored(self):
        self.save(login(MANAGER), agent__reports="maybe")
        self.assertEqual(access.role_levels(self.agency, "agent")["reports"], "no")
        self.assertEqual(access.role_levels(self.agency, "manager"), access.FULL)

    def test_reset(self):
        m = login(MANAGER)
        self.save(m, agent__reports="yes")
        m.post("/settings/access/", {"action": "reset"})
        self.assertEqual(access.role_levels(self.agency, "agent"), access.DEFAULTS["agent"])


class RoutingTests(CRMTestCase):
    def hood(self, name):
        return Neighborhood.objects.get(name=name)

    def test_only_consultants_of_the_deal_scope_are_suggested(self):
        sale = {s.member.mobile for s in routing.suggest(self.agency, "sale", demand=routing.demand_spec("sale")[0],
                                                         hood_ids={self.hood("ونک").pk})}
        rent = {s.member.mobile for s in routing.suggest(self.agency, "rent", demand=routing.demand_spec("rent")[0],
                                                         hood_ids={self.hood("ونک").pk})}
        self.assertIn(AGENT, sale)          # sale only
        self.assertNotIn(AGENT2, sale)      # rent only
        self.assertIn(AGENT2, rent)
        self.assertNotIn(AGENT, rent)
        self.assertIn("09127778899", sale & rent)  # both
        self.assertNotIn(SECRETARY, sale | rent)

    def test_consultant_with_the_matching_file_comes_first(self):
        holder = self.member("09127778899")
        nb = self.hood("یوسف‌آباد")
        Property.objects.create(agency=self.agency, agent=holder, deal="sale", neighborhood=nb, size=95, rooms=2,
                                price=9_000_000_000, floor_price=9_000_000_000, status="active", title="تست")
        d, hoods = routing.demand_spec("sale", [nb.pk], budget_min=8_000_000_000, budget_max=9_500_000_000,
                                       size_min=80, size_max=110, rooms_min=2)
        top = routing.suggest(self.agency, "sale", demand=d, hood_ids=hoods)[0]
        self.assertEqual(top.member, holder)
        self.assertTrue(any("۱۰۰٪" in r or "منطبق" in r for r in top.reasons), top.reasons)

    def test_a_much_better_match_beats_contracts_and_workload(self):
        nb = self.hood("ونک")
        d, hoods = routing.demand_spec("sale", [nb.pk], budget_max=10_000_000_000, rooms_min=2)
        ranked = routing.suggest(self.agency, "sale", demand=d, hood_ids=hoods)
        top = ranked[0]
        self.assertFalse([s.member.name for s in ranked if s.best >= top.best + 15], [(s.member.name, s.best, s.score) for s in ranked])

    def test_asset_urls_carry_a_version(self):
        page = login(MANAGER).get("/").content.decode()
        self.assertRegex(page, r"/static/js/app\.js\?v=[0-9a-f]+")

    def test_owner_goes_to_the_consultant_with_matching_tenants(self):
        agent2 = self.member(AGENT2)
        nb = self.hood("ونک")
        c = Contact.objects.create(agency=self.agency, first="مستأجر", mobile="09120005555")
        dm = Demand.objects.create(agency=self.agency, contact=c, agent=agent2, deal="rent", deposit_max=2_000_000_000,
                                   rent_max=40_000_000, size_min=60, size_max=90, rooms_min=1, city=nb.district.city)
        dm.neighborhoods.set([nb])
        dm.districts.set([nb.district])
        p = routing.property_spec("rent", nb.pk, deposit=1_500_000_000, rent=30_000_000, size=75, rooms=2)
        top = routing.suggest(self.agency, "rent", prop=p)[0]
        self.assertEqual(top.member, agent2)

    def test_suggest_endpoint_is_for_people_who_refer(self):
        q = f"/routing/suggest/?kind=demand&deal=sale&hoods={self.hood('ونک').pk}"
        self.assertEqual(login(AGENT).get(q).status_code, 403)
        js = login(SECRETARY).get(q).json()
        self.assertTrue(js["items"])
        self.assertTrue({"id", "name", "score", "reasons"} <= set(js["items"][0]))

    def test_intake_records_and_refers(self):
        sec = login(SECRETARY)
        nb = self.hood("سعادت‌آباد")
        agent = self.member(AGENT)
        r = sec.post("/intake/", {"kind": "demand", "deal": "sale", "name": "خریدار تازه", "mobile": "09120001234",
                                  "source": "walkin", "hoods": [nb.pk], "budget_max": "12000000000", "size_min": "80",
                                  "size_max": "130", "rooms": "2", "agent": agent.pk})
        d = Demand.objects.get(contact__mobile="09120001234")
        self.assertEqual((r["Location"], d.agent, d.deal), (f"/demands/{d.pk}/", agent, "sale"))
        self.assertTrue(RoutingLog.objects.filter(kind="demand", target_id=d.pk, chosen=agent).exists())
        # A rent-only consultant cannot take a sale request.
        sec.post("/intake/", {"kind": "property", "deal": "sale", "name": "مالک", "mobile": "09120004321", "hoods": [nb.pk],
                              "price": "9000000000", "size": "90", "rooms": "2", "agent": self.member(AGENT2).pk})
        self.assertFalse(Property.objects.filter(owner__mobile="09120004321").exists())
        sec.post("/intake/", {"kind": "property", "deal": "sale", "name": "مالک", "mobile": "09120004321", "hoods": [nb.pk],
                              "price": "9000000000", "size": "90", "rooms": "2", "agent": agent.pk})
        p = Property.objects.get(owner__mobile="09120004321")
        self.assertEqual((p.agent, p.needs_completion, p.status), (agent, True, "received"))

    def test_every_lead_goes_through_intake(self):
        sec = login(SECRETARY)
        self.assertEqual(sec.get("/leads/?new=1")["Location"], "/intake/")
        self.assertEqual(sec.post("/leads/new/", {"name": "x", "mobile": "09120000000"})["Location"], "/intake/")
        self.assertFalse(Lead.objects.filter(mobile="09120000000").exists())
        page = sec.get("/leads/").content.decode()
        self.assertIn('href="/intake/"', page)
        self.assertNotIn("dlg-lead", page)
        agent = self.member(AGENT)
        sec.post("/intake/", {"kind": "demand", "deal": "sale", "name": "خریدار سرنخ", "mobile": "09120002468",
                              "source": "phone", "hoods": [self.hood("ونک").pk], "agent": agent.pk})
        lead = Lead.objects.get(mobile="09120002468")
        self.assertEqual((lead.assignee, lead.status, lead.source, lead.demand.agent), (agent, "converted", "phone", agent))

    def test_consultant_records_for_themselves(self):
        a = login(AGENT)
        page = a.get("/intake/").content.decode()
        self.assertNotIn('name="agent"', page)
        a.post("/intake/", {"kind": "property", "deal": "sale", "name": "مالک خودم", "mobile": "09120001357",
                            "hoods": [self.hood("ونک").pk], "price": "9000000000", "agent": self.member(AGENT2).pk})
        p = Property.objects.get(owner__mobile="09120001357")
        self.assertEqual(p.agent, self.member(AGENT))
        self.assertFalse(RoutingLog.objects.filter(kind="property", target_id=p.pk).exists())

    def test_owner_has_a_single_neighborhood(self):
        login(SECRETARY).post("/intake/", {"kind": "property", "deal": "sale", "name": "مالک", "mobile": "09120009753",
                                           "hoods": [self.hood("ونک").pk, self.hood("سعادت‌آباد").pk], "agent": self.member(AGENT).pk})
        self.assertFalse(Property.objects.filter(owner__mobile="09120009753").exists())

    def test_hood_picker_lists_coverage_first(self):
        page = login(SECRETARY).get("/intake/").content.decode()
        self.assertIn("data-hood-picker", page)
        self.assertIn('name="hoods"', page)
        self.assertIn("hp-out", page)  # neighborhoods outside the agency's area exist but start hidden

    def test_secretary_picks_the_consultant_of_a_new_file(self):
        agent = self.member("09127778899")
        nb = self.hood("الهیه")
        form = {"owner_mode": "new", "oname": "مالک فرم", "omob": "09120006789", "deal": "sale", "etype": "1", "utype": "1",
                "size": "100", "rooms": "2", "prov": nb.district.city.province_id, "city": nb.district.city_id,
                "dist": nb.district_id, "hood": nb.pk, "x": "40", "y": "40", "address": "الهیه، خیابان یک، پلاک ۲",
                "price": "15000000000", "vis": "agency", "src": "phone", "agent": agent.pk, "version": "0", "step": "5"}
        login(SECRETARY).post("/files/new/", form)
        p = Property.objects.get(owner__mobile="09120006789")
        self.assertEqual((p.agent, p.source), (agent, "phone"))

    def test_member_scope_page(self):
        agent = self.member(AGENT)
        m = login(MANAGER)
        self.assertEqual(m.get(f"/settings/members/{agent.pk}/").status_code, 200)
        m.post(f"/settings/members/{agent.pk}/", {"deal_scope": "both", "hoods": [self.hood("ونک").pk]})
        agent.refresh_from_db()
        self.assertEqual((agent.deal_scope, list(agent.regions.values_list("name", flat=True))), ("both", ["ونک"]))
        self.assertEqual(login(AGENT).get(f"/settings/members/{agent.pk}/").status_code, 403)


class PersonalFileTests(CRMTestCase):
    def setUp(self):
        self.p = Property.objects.get(agency=self.agency, visibility="personal")
        self.owner = self.p.owner

    def test_nobody_else_sees_the_file_or_its_owner(self):
        self.assertEqual(login(AGENT).get(f"/files/{self.p.pk}/").status_code, 200)
        for mobile in (MANAGER, SECRETARY, AGENT2):
            c = login(mobile)
            self.assertEqual(c.get(f"/files/{self.p.pk}/").status_code, 403, mobile)
            self.assertEqual(c.get(f"/contacts/{self.owner.pk}/").status_code, 404, mobile)
            self.assertFalse(c.get(f"/contacts/lookup/?mobile={self.owner.mobile}").json()["found"])
            self.assertNotIn(self.owner.name, c.get("/contacts/").content.decode())
            self.assertEqual(c.post(f"/contacts/{self.owner.pk}/reveal/", {"reason": "x"}).status_code, 404)
        self.assertIn("فایل شخصی همکاران", login(MANAGER).get("/files/").content.decode())

    def test_matching_file_is_shown_anonymously_and_shared_through_coop(self):
        other = self.member("09127778899")
        c = Contact.objects.create(agency=self.agency, first="خریدار", mobile="09120007777")
        d = Demand.objects.create(agency=self.agency, contact=c, agent=other, deal=self.p.deal, city=self.p.neighborhood.district.city,
                                  budget_min=1, budget_max=(self.p.price or 0) * 2 or None, deposit_max=(self.p.deposit or 0) * 2 or None,
                                  rent_max=(self.p.rent or 0) * 2 or None, size_min=0, size_max=10_000, rooms_min=0)
        d.neighborhoods.set([self.p.neighborhood])
        d.districts.set([self.p.neighborhood.district])
        page = login("09127778899").get(f"/demands/{d.pk}/").content.decode()
        self.assertIn("فایل شخصی سینا مرادی", page)
        self.assertNotIn(self.p.code, page)
        self.assertNotIn(self.owner.mobile, page)
        login("09127778899").post("/coop/new/", {"demand": d.pk, "property": self.p.pk})
        req = CoopRequest.objects.get(demand=d, property=self.p)
        login(AGENT).post(f"/coop/{req.pk}/answer/", {"accept": "1"})
        req.refresh_from_db()
        self.assertEqual((req.status, req.case.agent, req.case.property), ("accepted", self.p.agent, self.p))
        self.assertEqual(login(MANAGER).get(f"/files/{self.p.pk}/").status_code, 403)

    def test_owner_becomes_shared_when_known_through_another_channel(self):
        login(SECRETARY).post("/intake/", {"kind": "demand", "deal": "rent", "name": "همان شخص", "mobile": self.owner.mobile,
                                           "hoods": [self.p.neighborhood_id], "agent": self.member(AGENT2).pk})
        self.owner.refresh_from_db()
        self.assertIsNone(self.owner.personal_of)
        self.assertTrue(Notification.objects.filter(member=self.p.agent, text__contains="دیگر شخصی نیست").exists())

    def test_only_the_files_consultant_can_make_it_personal(self):
        f = Property.objects.filter(agency=self.agency, visibility="agency").exclude(agent__mobile=MANAGER).first()
        r = login(MANAGER).get(f"/files/{f.pk}/edit/")
        self.assertEqual(r.status_code, 200)


class ProspectTests(CRMTestCase):
    def add(self, client, **kw):
        data = {"url": "", "mobile": "", "deal": "sale", "title": "آگهی تست", "hood": "", "price": "", "note": ""}
        data.update(kw)
        return client.post("/prospects/new/", data)

    def test_queue_blocks_duplicates_across_the_agency(self):
        self.add(login(AGENT), url="https://divar.ir/v/NEW123?utm=x", mobile="09350001111")
        self.assertEqual(Prospect.objects.filter(url_key="divar.ir/v/new123").count(), 1)
        self.add(login("09127778899"), url="https://www.divar.ir/v/NEW123/")
        self.add(login("09127778899"), mobile="09350001111")
        self.assertEqual(Prospect.objects.filter(agency=self.agency, title="آگهی تست").count(), 1)
        # An owner who said no is not queued again for a while.
        self.add(login(AGENT), url="https://divar.ir/v/QqR21mNs")
        self.assertEqual(Prospect.objects.filter(url_key="divar.ir/v/qqr21mns").count(), 1)

    def test_call_outcomes_and_conversion(self):
        a = login(AGENT)
        self.add(a, url="https://divar.ir/v/CONV1", mobile="09350002222")
        pr = Prospect.objects.get(url_key="divar.ir/v/conv1")
        a.post(f"/prospects/{pr.pk}/call/", {"status": "callback", "date": "2026-11-20", "hour": "11", "minute": "00"})
        pr.refresh_from_db()
        self.assertEqual((pr.status, pr.attempts), ("callback", 1))
        self.assertTrue(Activity.objects.filter(agent=pr.agent, type="call", at=pr.callback_at).exists())
        a.post(f"/prospects/{pr.pk}/call/", {"status": "interested"})
        page = a.get(f"/files/new/?prospect={pr.pk}").content.decode()
        self.assertIn("09350002222", page)
        self.assertIn("divar.ir/v/CONV1", page)
        nb = Neighborhood.objects.get(name="سعادت‌آباد")
        a.post("/files/new/", {"owner_mode": "new", "oname": "مالک دیوار", "omob": "09350002222", "deal": "sale", "etype": "1",
                               "utype": "1", "size": "90", "rooms": "2", "prov": nb.district.city.province_id,
                               "city": nb.district.city_id, "dist": nb.district_id, "hood": nb.pk, "x": "30", "y": "30",
                               "address": "سعادت‌آباد، خیابان ۱، پلاک ۳", "price": "10000000000", "vis": "agency", "src": "divar",
                               "src_url": "https://divar.ir/v/CONV1", "prospect": pr.pk, "version": "0", "step": "5"})
        pr.refresh_from_db()
        self.assertEqual(pr.status, "converted")
        self.assertEqual((pr.property.source, pr.property.source_url), ("divar", "https://divar.ir/v/CONV1"))

    def test_add_then_call_result_in_the_same_dialog(self):
        a = login(AGENT)
        js = a.post("/prospects/new/", {"url": "https://divar.ir/v/x/Dlg123", "title": "آگهی دیالوگ", "deal": "sale"},
                    HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()
        pr = Prospect.objects.get(url_key="divar.ir/v/dlg123")
        self.assertEqual((js["ok"], js["id"], js["call_url"]), (True, pr.pk, f"/prospects/{pr.pk}/call/"))
        # the same link again is refused in the dialog, not by a redirect
        r = a.post("/prospects/new/", {"url": "https://divar.ir/v/x/Dlg123", "deal": "sale"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(r.status_code, 400)
        self.assertIn("در صف", r.json()["error"])
        js = a.post(js["call_url"], {"status": "interested", "mobile": "09350004444", "note": "قیمت قابل مذاکره"},
                    HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()
        pr.refresh_from_db()
        self.assertEqual((pr.status, pr.mobile, pr.attempts), ("interested", "09350004444", 1))
        self.assertIn("قیمت قابل مذاکره", pr.note)
        self.assertEqual(js["file_url"], f"/files/new/?prospect={pr.pk}")

    def test_page_tabs_have_counts_and_load_in_place(self):
        a = login(MANAGER)
        page = a.get("/prospects/").content.decode()
        self.assertIn("<h1>آگهی دیوار و شیپور</h1>", page)
        self.assertIn('id="prospects-main" data-swap data-swap-part', page)
        self.assertIn('data-pane="call"', page)
        r = a.get("/prospects/?f=all")
        n = Prospect.objects.filter(agency=self.agency).count()
        self.assertEqual(dict((k, c) for k, _, c in r.context["filters"])["all"], n)

    def test_consultants_see_only_their_own_queue(self):
        self.assertNotIn("رهن و اجاره ۷۵ متر ونک", login(AGENT).get("/prospects/?f=all").content.decode())
        self.assertIn("رهن و اجاره ۷۵ متر ونک", login(MANAGER).get("/prospects/?f=all").content.decode())


def divar_page(rows, features=(), category="فروش آپارتمان", district="ونک"):
    """A minimal Divar post page with the same structure as the real one."""
    state = {"currentPost": {"post": {"sections": {
        "TITLE": [{"dto": {"data": {"title": "دوخوابه نوساز ونک"}}}],
        "DESCRIPTION": [{"dto": {"data": {"@type": "x.TitleRowData", "text": "توضیحات"}}},
                        {"dto": {"data": {"@type": "x.DescriptionRowData", "text": "نورگیر، بازسازی شده"}}}],
        "LIST_DATA": [
            {"dto": {"data": {"@type": "x.GroupInfoRow", "items": [{"title": t, "value": v} for t, v in rows[:3]]}}},
            *[{"dto": {"data": {"@type": "x.UnexpandableRowData", "title": t, "value": v}}} for t, v in rows[3:]],
            {"dto": {"data": {"@type": "x.GroupFeatureRow", "items": [{"title": f} for f in features]}}},
        ]}}}}
    ld = [{"@type": "Apartment", "description": "نورگیر", "image": "https://s100.divarcdn.com/p/1.webp",
           "web_info": {"city_persian": "تهران", "district_persian": district, "category_slug_persian": category}}]
    return ('<html><head><title>x</title><meta property="og:title" content="دوخوابه"/>'
            f'<script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script></head><body>'
            f'<script>window.__PRELOADED_STATE__ = {json.dumps(state, ensure_ascii=False)};</script></body></html>')


SHEYPOOR_PAGE = (
    '<html><head><meta property="og:title" content="آپارتمان"/>'
    '<script type="application/ld+json">' + json.dumps({
        "@type": "ItemPage", "isPartOf": {"breadcrumb": {"itemListElement": [
            {"item": {"name": "همه آگهی‌ها"}}, {"item": {"name": "استان تهران"}}, {"item": {"name": "تهران"}},
            {"item": {"name": "املاک"}}, {"item": {"name": "رهن و اجاره خانه و آپارتمان"}}, {"item": {"name": "سعادت آباد"}}]}},
        "mainEntity": {"name": "اجاره ۸۰ متری سعادت آباد", "category": "رهن و اجاره خانه و آپارتمان",
                       "floorSize": {"value": 80}, "numberOfRooms": "2", "geo": {"address": "تهران تهران سعادت آباد"},
                       "image": [{"contentUrl": "https://cdn.sheypoor.com/1.webp"}]}}, ensure_ascii=False) +
    '</script></head><body><script>window.__DEHYDRATED__STATE__ = {\\"attributeList\\":['
    '{\\"key\\":\\"ودیعه\\",\\"value\\":\\"1,500,000,000 تومان\\"},'
    '{\\"key\\":\\"اجاره\\",\\"value\\":\\"30,000,000 تومان\\"},'
    '{\\"key\\":\\"سال ساخت\\",\\"value\\":\\"1398\\"}]}</script></body></html>')


class AdImportTests(CRMTestCase):
    def test_divar_sale(self):
        html = divar_page([("متراژ", "۷۵"), ("ساخت", "۱۳۸۶"), ("اتاق", "۲"), ("قیمت کل", "‏۴,۳۵۰,۰۰۰,۰۰۰ تومان"),
                           ("طبقه", "همکف از ۴")], features=["آسانسور ندارد", "پارکینگ", "انباری"])
        ad = adimport.parse(html, "https://divar.ir/v/slug/gam7RaRF")
        self.assertEqual((ad.deal, ad.size, ad.rooms, ad.year, ad.price, ad.floor),
                         ("sale", 75, 2, 1386, 4_350_000_000, "همکف از ۴"))
        self.assertEqual((ad.title, ad.description, ad.region), ("دوخوابه نوساز ونک", "نورگیر، بازسازی شده", "ونک"))
        self.assertEqual(ad.features, ["پارکینگ", "انباری"])
        self.assertEqual(ad.hood_id, Neighborhood.objects.get(name="ونک").pk)

    def test_divar_rent(self):
        html = divar_page([("متراژ", "۸۰"), ("ساخت", "۱۴۰۰"), ("اتاق", "۲"), ("ودیعه", "۲ میلیارد تومان"),
                           ("اجارهٔ ماهانه", "۲۵,۰۰۰,۰۰۰ تومان")], category="اجاره آپارتمان")
        ad = adimport.parse(html, "https://divar.ir/v/x/AbCd1234")
        self.assertEqual((ad.deal, ad.deposit, ad.rent), ("rent", 2_000_000_000, 25_000_000))

    def test_divar_row_about_converting_rent_does_not_wipe_the_deposit(self):
        html = divar_page([("متراژ", "۵۰"), ("ساخت", "۱۳۸۸"), ("اتاق", "۱"), ("ودیعه", "‏۱۰۰,۰۰۰,۰۰۰ تومان"),
                           ("اجارهٔ ماهانه", "‏۱۸,۰۰۰,۰۰۰ تومان"), ("ودیعه و اجاره", "غیر قابل تبدیل")], category="اجاره آپارتمان")
        ad = adimport.parse(html, "https://divar.ir/v/x/gahndGML")
        self.assertEqual((ad.deposit, ad.rent), (100_000_000, 18_000_000))
        self.assertEqual(ad.price_text, "ودیعه ۱۰۰,۰۰۰,۰۰۰ تومان · اجارهٔ ماهانه ۱۸,۰۰۰,۰۰۰ تومان")

    def real_divar(self, kind="Store", info=None, location=None, line=""):
        """The parts of a real post page the location and price come from."""
        state = {"currentPost": {"post": {"webengage": info or {}, "sections": {
            "TITLE": [{"dto": {"data": {"title": "۶۵ متر تجاری"}}}, {"dto": {"data": {"title": line}}}],
            "MAP": [{"dto": {"data": {"location": location or {}}}}]}}}}
        ld = [{"@type": kind, "geo": {"latitude": "35.67", "longitude": "51.41"}, "name": "۶۵ متر تجاری",
               "web_info": {"city_persian": "تهران", "district_persian": "سنگلج (شاپور)", "category_slug_persian": "فروش مغازه"}}]
        return (f'<html><script type="application/ld+json">{json.dumps(ld, ensure_ascii=False)}</script>'
                f'<script>window.__PRELOADED_STATE__ = {json.dumps(state, ensure_ascii=False)};</script></html>')

    def test_divar_commercial_ad_keeps_its_place_and_price(self):
        html = self.real_divar(info={"cat_2": "commercial-sell", "price": 9_000_000_000, "credit": 0, "rent": 0})
        ad = adimport.parse(html, "https://divar.ir/v/x/AbCd1234")
        self.assertEqual((ad.city, ad.region, ad.deal, ad.price), ("تهران", "سنگلج (شاپور)", "sale", 9_000_000_000))
        self.assertEqual(ad.price_text, "9,000,000,000 تومان")
        self.assertEqual((ad.lat, ad.lng, ad.exact_point), (35.67, 51.41, False))

    def test_divar_map_row_gives_the_exact_point_and_the_street(self):
        point = {"type": "EXACT", "exact_data": {"point": {"latitude": 35.6700119, "longitude": 51.4105005}}}
        ad = adimport.parse(self.real_divar(location=point, line="هفته پیش در تهران، سنگلج (شاپور)، خ علیخانی"), "https://divar.ir/v/x/AbCd1234")
        self.assertEqual((ad.lat, ad.exact_point, ad.street), (35.6700119, True, "خ علیخانی"))

    def neshan_fetch(self, reply):
        point = {"type": "EXACT", "exact_data": {"point": {"latitude": 35.67, "longitude": 51.41}}}
        page = mock.Mock(status_code=200, encoding="utf-8", url="https://divar.ir/v/x/AbCd1234",
                         iter_content=lambda n: [self.real_divar(location=point).encode()])
        with mock.patch("apps.crm.services.adimport.requests.get", return_value=page), \
                mock.patch("apps.crm.services.places.lookup", **reply):
            return adimport.fetch("https://divar.ir/v/x/AbCd1234")

    def test_neshan_names_the_place_of_an_ad(self):
        hood = Neighborhood.objects.get(name="ونک")
        ad = self.neshan_fetch({"return_value": {**address("ونک", "3"), "formatted_address": "تهران، ونک، ملاصدرا"}})
        self.assertEqual((ad.hood_id, ad.region, ad.city_id, ad.dist_id), (hood.pk, "ونک", hood.city_id, hood.district_id))
        self.assertEqual((ad.province, ad.address), ("تهران", "تهران، ونک، ملاصدرا"))

    def test_neighborhood_new_to_the_crm_is_only_noted(self):
        count = Neighborhood.objects.count()
        ad = self.neshan_fetch({"return_value": address("محله تازه", "")})
        self.assertEqual((ad.hood_id, ad.region), (None, "محله تازه"))
        self.assertEqual(Neighborhood.objects.count(), count)
        self.assertTrue(any("محله تازه" in n for n in ad.notes))

    def test_ad_is_still_read_when_neshan_fails(self):
        ad = self.neshan_fetch({"side_effect": neshan.NeshanError("x")})
        self.assertEqual((ad.title, ad.region), ("۶۵ متر تجاری", "سنگلج (شاپور)"))
        self.assertTrue(any("سنگلج" in n for n in ad.notes))

    def test_file_form_takes_the_point_of_the_queued_ad(self):
        hood = Neighborhood.objects.get(name="ونک")
        c = login(MANAGER)
        data = {"lat": 35.67, "lng": 51.41, "address": "تهران، ونک، ملاصدرا", "city_id": hood.city_id, "dist_id": hood.district_id}
        c.post("/prospects/new/", {"url": "https://divar.ir/v/x/Qq123456", "title": "آگهی", "deal": "rent", "hood": hood.pk,
                                   "data": json.dumps(data)})
        pr = Prospect.objects.get(url__endswith="Qq123456")
        d = c.get(f"/files/new/?prospect={pr.pk}").context["d"]
        self.assertEqual((d["lat"], d["lng"], d["address"], d["hood"]), (35.67, 51.41, "تهران، ونک، ملاصدرا", hood.pk))

    def test_empty_shell_of_a_page_says_to_try_again(self):
        shell = '<html><script>window.env = {"SERVING_MODE":"desktop"}</script><script>window.__PRELOADED_STATE__ = {"currentPost":{}};</script></html>'
        with self.assertRaises(adimport.ImportFailed) as e:
            adimport.parse(shell, "https://divar.ir/v/x/AbCd1234")
        self.assertIn("چند دقیقه دیگر", str(e.exception))

    def gallery_page(self):
        items = [{"image": {"url": "https://s100.divarcdn.com/thumb.jpg"}, "video_url": "https://video1.divarcdn.com/v.mp4"},
                 {"image": {"url": "https://s100.divarcdn.com/1.webp"}}, {"image": {"url": "https://s100.divarcdn.com/2.webp"}}]
        html = self.real_divar()
        return html.replace('"MAP":', json.dumps("IMAGE", ensure_ascii=False) + ': ' + json.dumps([{"dto": {"data": {"items": items}}}]) + ', "MAP":')

    def test_divar_gallery_skips_the_video_frame(self):
        ad = adimport.parse(self.gallery_page(), "https://divar.ir/v/x/AbCd1234")
        self.assertEqual(ad.images, ["https://s100.divarcdn.com/1.webp", "https://s100.divarcdn.com/2.webp"])

    def jpeg(self):
        from io import BytesIO
        from PIL import Image
        out = BytesIO()
        Image.new("RGB", (40, 30), (200, 180, 160)).save(out, "WEBP")
        return mock.Mock(status_code=200, iter_content=lambda n: [out.getvalue()])

    def test_photo_comes_home_as_a_jpeg(self):
        with mock.patch("apps.crm.services.adimport.requests.get", return_value=self.jpeg()):
            body = adimport.download_images(["https://s100.divarcdn.com/1.webp"])[0]
        self.assertEqual(body[:3], b"\xff\xd8\xff")

    def test_photo_is_fetched_from_the_ad_sites_only(self):
        with mock.patch("apps.crm.services.adimport.requests.get") as get:
            got = adimport.download_images(["https://evil.test/1.jpg", "http://s100.divarcdn.com/1.jpg", "https://divarcdn.com.evil.test/1.jpg"])
        self.assertEqual(got, [None, None, None])
        get.assert_not_called()

    def test_what_is_not_an_image_is_dropped(self):
        reply = mock.Mock(status_code=200, iter_content=lambda n: [b"<html>not a photo</html>"])
        with mock.patch("apps.crm.services.adimport.requests.get", return_value=reply):
            self.assertEqual(adimport.download_images(["https://s100.divarcdn.com/1.webp"]), [None])

    def queued(self, c):
        data = {"images": ["https://s100.divarcdn.com/1.webp", "https://s100.divarcdn.com/2.webp", "https://s100.divarcdn.com/3.webp"]}
        c.post("/prospects/new/", {"url": "https://divar.ir/v/x/Ph123456", "title": "آگهی", "deal": "sale", "data": json.dumps(data)})
        return Prospect.objects.get(url__endswith="Ph123456")

    def test_form_offers_the_photos_of_the_ad(self):
        c = login(MANAGER)
        pr = self.queued(c)
        r = c.get(f"/files/new/?prospect={pr.pk}")
        self.assertEqual([x["on"] for x in r.context["ad_photos"]], [True, True, True])
        self.assertIn("https://s100.divarcdn.com/2.webp", r.content.decode())

    def test_only_ticked_photos_of_the_ad_are_saved_in_their_order(self):
        from apps.crm.views import properties as views
        c = login(MANAGER)
        pr = self.queued(c)
        p = Property.objects.first()
        request = mock.Mock()
        request.POST.getlist.return_value = ["https://s100.divarcdn.com/3.webp", "https://evil.test/x.jpg", "https://s100.divarcdn.com/1.webp"]
        with mock.patch("apps.crm.services.adimport.download_images", return_value=[b"a", b"b"]) as dl, \
                mock.patch("apps.crm.views.properties.PropertyPhoto.objects.create") as made:
            views._take_ad_photos(request, p, pr.data["images"])
        dl.assert_called_once_with(["https://s100.divarcdn.com/3.webp", "https://s100.divarcdn.com/1.webp"])
        self.assertEqual([x.kwargs["order"] for x in made.call_args_list], [0, 1])

    def ad(self, **kw):
        ad = adimport.AdData(source="divar", url="https://divar.ir/v/x/Fm123456", title="فروش آپارتمان ۹۰ متری",
                             description="نورگیر و دنج", deal="sale", category="فروش آپارتمان", size=90, rooms=2, year=1398,
                             floor="۳", price=12_000_000_000, features=["آسانسور", "پارکینگ"],
                             images=["https://s100.divarcdn.com/1.webp", "https://s100.divarcdn.com/2.webp"])
        for k, v in kw.items():
            setattr(ad, k, v)
        return ad

    def test_source_link_fills_the_new_file_form(self):
        c = login(MANAGER)
        nb = Neighborhood.objects.get(name="سعادت‌آباد")
        ad = self.ad(hood_id=nb.pk, city_id=nb.district.city_id, dist_id=nb.district_id, lat=35.78, lng=51.37,
                     notes=["نقطه این آگهی تقریبی است؛ محله را بررسی کنید"])
        with mock.patch("apps.crm.services.adimport.fetch", return_value=ad):
            r = c.post("/files/new/", {"owner_mode": "new", "oname": "مالک", "omob": "09350007777", "etype": "1", "utype": "1",
                                       "deal": "rent", "size": "50", "src_url": "divar.ir/v/x/Fm123456", "fetch_ad": "1",
                                       "feats": ["انباری"], "step": "0", "version": "0"})
        d = r.context["d"]
        self.assertEqual((d["oname"], d["omob"]), ("مالک", "09350007777"))  # what the ad has nothing about stays
        self.assertEqual((d["size"], d["rooms"], d["deal"], d["price"], d["year"]), ("90", "2", "sale", "12000000000", "1398"))
        self.assertEqual((d["hood"], d["dist"], d["src"], d["desc"]), (str(nb.pk), str(nb.district_id), "divar", "نورگیر و دنج"))
        self.assertEqual(d["feats"], ["انباری", "آسانسور", "پارکینگ"])
        self.assertEqual([x["url"] for x in r.context["ad_photos"]], ad.images)
        self.assertIn("نقطه این آگهی تقریبی است", r.content.decode())
        self.assertFalse(Property.objects.filter(owner__mobile="09350007777").exists())  # nothing saved yet
        # saving takes the ad's photos left ticked, and only those the server signed
        data = {**{k: v for k, v in d.items() if isinstance(v, str)}, "feats": d["feats"], "vis": "agency", "step": "5",
                "address": "سعادت‌آباد، خیابان ۱، پلاک ۳", "ad_photo": [ad.images[1], "https://evil.test/x.jpg"]}
        data.pop("ad_dup", None)
        with mock.patch("apps.crm.services.adimport.download_images", return_value=[b"a"]) as dl,                 mock.patch("apps.crm.views.properties.PropertyPhoto.objects.create") as made:
            c.post("/files/new/", data)
        dl.assert_called_once_with([ad.images[1]])
        p = Property.objects.get(owner__mobile="09350007777")
        self.assertEqual((p.source, p.source_url, p.size), ("divar", "https://divar.ir/v/x/Fm123456", 90))
        self.assertEqual(made.call_count, 1)

    def test_photo_links_on_the_form_must_be_signed(self):
        from apps.crm.views import properties as views
        me = Member.objects.get(mobile=MANAGER)
        self.assertEqual(views._ad_urls(me, {"ad_images": '["https://evil.test/x.jpg"]'}), [])
        good = views.signing.dumps(["https://s100.divarcdn.com/1.webp"], salt=views.AD_SALT)
        self.assertEqual(views._ad_urls(me, {"ad_images": good}), ["https://s100.divarcdn.com/1.webp"])

    def test_source_link_must_be_an_ad_of_divar_or_sheypoor(self):
        with mock.patch("apps.crm.services.adimport.fetch") as fetch:
            r = login(MANAGER).post("/files/new/", {"src_url": "https://example.com/ad/1", "fetch_ad": "1", "step": "0"})
        fetch.assert_not_called()
        self.assertIn("دیوار یا شیپور", r.context["errors"]["src_url"])
        with mock.patch("apps.crm.services.adimport.fetch", side_effect=adimport.ImportFailed("آگهی پیدا نشد")):
            r = login(MANAGER).post("/files/new/", {"src_url": "https://divar.ir/v/x/Gone1234", "fetch_ad": "1", "step": "0"})
        self.assertEqual(r.context["errors"]["src_url"], "آگهی پیدا نشد")

    def test_kind_of_property_is_read_from_the_ad(self):
        self.assertEqual(adimport.estate_type("فروش آپارتمان"), (1, 1))
        self.assertEqual(adimport.estate_type("فروش خانه و ویلا"), (2, 1))
        self.assertEqual(adimport.estate_type("اجاره دفتر کار، اتاق اداری و مطب"), (3, 3))
        self.assertEqual(adimport.estate_type("مغازه و غرفه"), (4, 2))
        self.assertEqual(adimport.estate_type("زمین و کلنگی"), (5, 1))
        self.assertEqual(adimport.estate_type("", "فروش آپارتمان نوساز"), (1, 1))
        self.assertEqual(adimport.estate_type("املاک"), (None, None))

    def test_sheypoor_rent(self):
        ad = adimport.parse(SHEYPOOR_PAGE, "https://www.sheypoor.com/v/x-468803722.html")
        self.assertEqual((ad.title, ad.deal, ad.size, ad.rooms, ad.year), ("اجاره ۸۰ متری سعادت آباد", "rent", 80, 2, 1398))
        self.assertEqual((ad.deposit, ad.rent, ad.city, ad.region), (1_500_000_000, 30_000_000, "تهران", "سعادت آباد"))
        self.assertEqual(ad.hood_id, Neighborhood.objects.get(name="سعادت‌آباد").pk)

    def test_only_divar_and_sheypoor_links_are_read(self):
        for url in ("https://example.com/v/1", "http://divar.ir/v/x/1", "https://divar.ir.evil.com/v/1", "file:///etc/passwd"):
            with self.assertRaises(adimport.ImportFailed, msg=url):
                adimport.fetch(url)

    def test_same_ad_gets_one_key(self):
        from apps.crm.views.prospects import url_key
        self.assertEqual(url_key("https://divar.ir/v/%D8%AF%D9%88/gam7RaRF?x=1"), url_key("https://www.divar.ir/v/other-slug/gam7RaRF/"))
        self.assertEqual(url_key("https://www.sheypoor.com/v/a-b-468803722.html"), "sheypoor.com/v/468803722")

    def test_paste_fetch_save_and_build_the_file(self):
        a = login(AGENT)
        page = divar_page([("متراژ", "۹۰"), ("ساخت", "۱۳۹۹"), ("اتاق", "۲"), ("قیمت کل", "۱۰ میلیارد تومان")],
                          features=["پارکینگ"])
        reply = mock.Mock(status_code=200, url="https://divar.ir/v/x/ZZtop999", encoding="utf-8",
                          iter_content=lambda n: [page.encode("utf-8")])
        with mock.patch("apps.crm.services.adimport.requests.get", return_value=reply) as get:
            js = a.get("/prospects/fetch/?url=https://divar.ir/v/x/ZZtop999").json()
        self.assertEqual(get.call_count, 1)
        self.assertTrue(js["ok"])
        self.assertEqual((js["ad"]["size"], js["ad"]["price"]), (90, 10_000_000_000))
        a.post("/prospects/new/", {"url": "https://divar.ir/v/x/ZZtop999", "title": js["ad"]["title"], "deal": "sale",
                                   "hood": js["ad"]["hood_id"], "price": js["ad"]["price_text"],
                                   "data": json.dumps(js["ad"], ensure_ascii=False)})
        pr = Prospect.objects.get(url_key="divar.ir/v/zztop999")
        self.assertEqual((pr.data["size"], pr.neighborhood.name), (90, "ونک"))
        pr.status, pr.mobile = "interested", "09350009999"
        pr.save()
        form = a.get(f"/files/new/?prospect={pr.pk}").content.decode()
        for value in ('value="90"', 'value="1399"', 'value="10000000000"', "نورگیر، بازسازی شده"):
            self.assertIn(value, form)
        # Fetching it again warns that it is already queued.
        with mock.patch("apps.crm.services.adimport.requests.get", return_value=reply):
            self.assertIn("در صف", login("09127778899").get("/prospects/fetch/?url=https://divar.ir/v/y/ZZtop999").json()["duplicate"])


SERVICE_KEY, MAP_KEY = "service-key-secret-1234", "web.map-key-secret-5678"
REVERSE_REPLY = {"status": "OK", "formatted_address": "تهران، ونک، خیابان ملاصدرا", "route_name": "ملاصدرا", "route_type": "secondary",
                 "neighbourhood": "ونك", "city": "تهران", "state": "استان تهران", "place": None, "municipality_zone": "3",
                 "in_traffic_zone": False, "in_odd_even_zone": True, "village": None, "county": "شهرستان تهران", "district": "بخش مرکزی"}


@override_settings(SECRETS_KEY="test-secrets-key")
class NeshanTests(CRMTestCase):
    def setUp(self):
        cache.clear()

    def configure(self, service=SERVICE_KEY, map_key=MAP_KEY):
        cfg = NeshanConfig(pk=1)
        cfg.service_key, cfg.map_key = service, map_key
        cfg.save()
        return cfg

    def neshan(self, status=200, js=None):
        return mock.patch("apps.integrations.neshan.requests.get",
                          return_value=mock.Mock(status_code=status, json=lambda: REVERSE_REPLY if js is None else js))

    def test_keys_are_encrypted_at_rest(self):
        self.configure()
        row = NeshanConfig.objects.values("service_key_enc", "map_key_enc").get(pk=1)
        self.assertNotIn(SERVICE_KEY, row["service_key_enc"])
        self.assertNotIn(MAP_KEY, row["map_key_enc"])
        self.assertEqual(NeshanConfig.load().service_key, SERVICE_KEY)
        with override_settings(SECRETS_KEY="another-key"):
            with self.assertRaises(VaultError):
                NeshanConfig.load().service_key
        with override_settings(SECRETS_KEY="another-key,test-secrets-key"):
            self.assertEqual(NeshanConfig.load().service_key, SERVICE_KEY)  # rotation

    def test_reverse_fills_the_location_and_hides_the_key(self):
        self.configure()
        nb = Neighborhood.objects.get(name="ونک")
        with self.neshan() as get:
            r = login(MANAGER).get("/geo/reverse/?lat=35.7570&lng=51.4100")
        self.assertEqual(get.call_args.kwargs["headers"]["Api-Key"], SERVICE_KEY)
        self.assertNotIn(SERVICE_KEY, get.call_args.args[0])
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertNotIn(SERVICE_KEY, r.content.decode())
        js = r.json()
        self.assertEqual((js["address"], js["hood"], js["dist"]), ("تهران، ونک، خیابان ملاصدرا", nb.pk, nb.district_id))
        self.assertEqual((js["city"], js["prov"], js["missing"]), (nb.district.city_id, nb.district.city.province_id, []))
        self.assertNotIn("in_traffic_zone", js)

    def test_a_click_on_the_map_stores_nothing(self):
        self.configure()
        n = Neighborhood.objects.count()
        with self.neshan(js={**REVERSE_REPLY, "neighbourhood": "محله ناشناخته"}):
            js = login(MANAGER).get("/geo/reverse/?lat=35.7&lng=51.4").json()
        self.assertIsNone(js["hood"])
        self.assertEqual(js["hood_name"], "محله ناشناخته")
        self.assertEqual(Neighborhood.objects.count(), n)  # a click stores nothing; saving the file does

    def test_bad_input_never_reaches_neshan(self):
        self.configure()
        c = login(MANAGER)
        with self.neshan() as get:
            for q in ("lat=abc&lng=51", "lat=48.8&lng=2.3", "lat=&lng=", "lat=nan&lng=nan", "lat=35.7"):
                self.assertEqual(c.get("/geo/reverse/?" + q).status_code, 400, q)
        get.assert_not_called()
        self.assertEqual(c.post("/geo/reverse/?lat=35.7&lng=51.4").status_code, 405)

    def test_endpoints_need_a_signed_in_member_with_file_rights(self):
        self.configure()
        with self.neshan() as get:
            self.assertEqual(Client().get("/geo/reverse/?lat=35.7&lng=51.4").status_code, 302)
            st = self.agency.settings
            st.permissions = {"agent": {"files_edit": "none"}}
            st.save()
            self.assertEqual(login(AGENT).get("/geo/reverse/?lat=35.7&lng=51.4").status_code, 403)
        get.assert_not_called()

    def test_requests_are_limited_per_member_and_cached(self):
        self.configure()
        c = login(MANAGER)
        with self.neshan() as get:
            c.get("/geo/reverse/?lat=35.7&lng=51.4")
            c.get("/geo/reverse/?lat=35.7&lng=51.4")
            self.assertEqual(get.call_count, 1)
            with mock.patch("apps.crm.views.geo.PER_MINUTE", 2):
                self.assertEqual(c.get("/geo/reverse/?lat=35.71&lng=51.4").status_code, 429)
            self.assertEqual(get.call_count, 1)

    def test_neshan_errors_become_plain_messages(self):
        self.configure()
        with self.neshan(status=480, js={"status": "ERROR"}):
            r = login(MANAGER).get("/geo/reverse/?lat=35.7&lng=51.4")
        self.assertEqual(r.status_code, 502)
        self.assertIn("کلید سرویس نشان", r.json()["error"])
        self.assertNotIn(SERVICE_KEY, r.content.decode())
        NeshanConfig.objects.all().delete()
        with self.neshan() as get:
            self.assertIn("تنظیم نشده", login(MANAGER).get("/geo/reverse/?lat=35.8&lng=51.4").json()["error"])
        get.assert_not_called()

    def test_locate_zooms_to_the_most_specific_place(self):
        self.configure()
        nb = Neighborhood.objects.select_related("district__city__province").get(name="ونک")
        city = nb.district.city
        reply = {"items": [{"location": {"latitude": 35.76, "longitude": 51.41}, "province": "تهران", "city": "تهران"}]}
        c = login(MANAGER)
        with self.neshan(js=reply) as get:
            js = c.get(f"/geo/locate/?prov={city.province_id}").json()
            self.assertEqual((js["lat"], js["zoom"]), (35.76, 8))
            self.assertEqual(c.get(f"/geo/locate/?prov={city.province_id}&city={city.pk}").json()["zoom"], 11)
            self.assertEqual(c.get(f"/geo/locate/?hood={nb.pk}").json()["zoom"], 15)
        query = json.loads(get.call_args.kwargs["params"]["json"])
        self.assertEqual((query["province"], query["city"]), (city.province.name, city.name))
        self.assertEqual(c.get("/geo/locate/").status_code, 400)

    def form(self, **kw):
        nb = Neighborhood.objects.get(name="ونک")
        data = {"owner_mode": "new", "oname": "مالک نقشه", "omob": "09120003579", "deal": "sale", "etype": "1", "utype": "1",
                "size": "90", "rooms": "2", "prov": nb.district.city.province_id, "city": nb.district.city_id, "dist": nb.district_id,
                "hood": nb.pk, "x": "", "y": "", "lat": "35.757", "lng": "51.41", "address": "تهران، ونک، خیابان ملاصدرا، پلاک ۴",
                "price": "9000000000", "vis": "agency", "src": "phone", "version": "0", "step": "5"}
        data.update(kw)
        return data

    def test_form_loads_the_map_only_when_configured_and_never_the_service_key(self):
        c = login(MANAGER)
        self.assertNotIn("static.neshan.org", c.get("/files/new/").content.decode())
        self.configure()
        page = c.get("/files/new/").content.decode()
        self.assertIn("integrity=\"sha384-", page)
        self.assertIn(MAP_KEY, page)
        self.assertNotIn(SERVICE_KEY, page)
        self.assertNotIn(MAP_KEY, Client().get("/accounts/login/").content.decode())

    def test_picked_point_is_saved_and_goes_to_the_ad(self):
        login(MANAGER).post("/files/new/", self.form())
        p = Property.objects.get(owner__mobile="09120003579")
        self.assertEqual((p.lat, p.lng), (35.757, 51.41))
        self.assertEqual((p.x, p.y), (None, None))  # the schematic position is only what the user marks
        self.assertEqual(vumelk.public_payload(p)["latLong"], "35.757000,51.410000")

    def test_file_without_a_point_sends_none(self):
        login(MANAGER).post("/files/new/", self.form(lat="", lng="", x="40", y="40"))
        p = Property.objects.get(owner__mobile="09120003579")
        self.assertIsNone(vumelk.public_payload(p)["latLong"])

    def test_point_outside_iran_is_rejected(self):
        login(MANAGER).post("/files/new/", self.form(lat="48.85", lng="2.35"))
        self.assertFalse(Property.objects.filter(owner__mobile="09120003579").exists())

    def test_form_still_works_without_the_map(self):
        login(MANAGER).post("/files/new/", self.form(lat="", lng="", x="40", y="40"))
        p = Property.objects.get(owner__mobile="09120003579")
        self.assertEqual((p.lat, p.x), (None, 40.0))

    def test_admin_keys_are_write_only_and_for_superusers(self):
        from apps.accounts.models import User
        root = User.objects.create_superuser("root", password="x", mobile="09000000001")
        staff = User.objects.create_user("staff", password="x", mobile="09000000002", is_staff=True)
        c = Client()
        c.force_login(root)
        with self.neshan():
            r = c.post("/admin/integrations/neshanconfig/add/", {"enabled": "on", "service_key": SERVICE_KEY, "map_key": MAP_KEY})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(NeshanConfig.load().map_key, MAP_KEY)
        page = c.get("/admin/integrations/neshanconfig/1/change/").content.decode()
        self.assertNotIn(SERVICE_KEY, page)
        self.assertNotIn(MAP_KEY, page)
        self.assertNotIn(NeshanConfig.load().service_key_enc, page)
        self.assertIn("…1234", page)
        # An empty input keeps the key; the delete box clears it.
        with self.neshan():
            c.post("/admin/integrations/neshanconfig/1/change/", {"enabled": "on", "service_key": "", "map_key": ""})
        self.assertEqual(NeshanConfig.load().service_key, SERVICE_KEY)
        c.post("/admin/integrations/neshanconfig/1/change/", {"enabled": "on", "clear_map_key": "on"})
        self.assertEqual(NeshanConfig.load().map_key, "")
        c2 = Client()
        c2.force_login(staff)
        self.assertEqual(c2.get("/admin/integrations/neshanconfig/1/change/").status_code, 403)


def county_of(prov, name):
    return County.objects.get_or_create(province=prov, name=name)[0]


def place_reply(city="تبریز", zone="", hood="", state="استان آذربایجان شرقی", county="شهرستان تبریز"):
    return {"status": "OK", "formatted_address": f"{city}، خیابان امام", "state": state, "county": county, "city": city,
            "municipality_zone": zone, "neighbourhood": hood, "village": None}


@override_settings(SECRETS_KEY="test-secrets-key")
class PlacesTests(CRMTestCase):
    def setUp(self):
        cache.clear()
        cfg = NeshanConfig(pk=1)
        cfg.service_key = SERVICE_KEY
        cfg.save()
        self.prov = Province.objects.create(name="آذربایجان شرقی")
        self.city = City.objects.create(province=self.prov, name="تبریز", county=county_of(self.prov, "تبریز"))

    def neshan(self, **kw):
        js = place_reply(**kw)
        return mock.patch("apps.integrations.neshan.requests.get", return_value=mock.Mock(status_code=200, json=lambda: js))

    def form(self, **kw):
        data = {"owner_mode": "new", "oname": "مالک", "omob": "09120004242", "deal": "sale", "etype": "1", "utype": "1", "size": "90",
                "rooms": "2", "prov": self.prov.pk, "city": self.city.pk, "dist": "", "hood": "", "x": "", "y": "", "lat": "38.07",
                "lng": "46.3", "address": "تبریز، خیابان امام، پلاک ۴", "price": "9000000000", "vis": "agency", "src": "phone",
                "version": "0", "step": "5"}
        data.update(kw)
        return data

    def row(self, city=None):
        city = city or self.city
        return next(c for p in places.tree() for c in p["cities"] if c["id"] == city.pk)

    def hoods(self, n, seen=2, district=None):
        return [Neighborhood.objects.create(city=self.city, district=district, name=f"محله {i}", seen=seen) for i in range(n)]

    def test_official_list_loads_and_can_run_again(self):
        call_command("load_iran_locations", stdout=io.StringIO())
        self.assertEqual(Province.objects.count(), 31)
        n = City.objects.count()
        self.assertGreater(n, 1400)
        self.assertEqual(City.objects.get(name="کرج").province.name, "البرز")
        self.assertFalse(City.objects.filter(name__regex=r"[0-9]").exists())
        call_command("load_iran_locations", stdout=io.StringIO())
        self.assertEqual(City.objects.count(), n)
        self.assertEqual(Property.objects.filter(agency=self.agency, city__isnull=True).count(), 0)

    def test_saving_a_file_learns_the_neighborhood(self):
        with self.neshan(hood="صدر"):
            login(MANAGER).post("/files/new/", self.form())
        p = Property.objects.get(owner__mobile="09120004242")
        self.assertEqual((p.city, p.neighborhood.name, p.neighborhood.seen, p.district), (self.city, "صدر", 1, None))

    def test_file_with_a_city_only(self):
        with self.neshan():
            login(MANAGER).post("/files/new/", self.form())
        p = Property.objects.get(owner__mobile="09120004242")
        self.assertEqual((p.city, p.neighborhood, p.region, p.place_path), (self.city, None, "تبریز", "تبریز"))
        self.assertEqual(login(MANAGER).get(f"/files/{p.pk}/").status_code, 200)

    def test_city_is_required(self):
        with self.neshan():
            login(MANAGER).post("/files/new/", self.form(city="", prov=""))
        self.assertFalse(Property.objects.filter(owner__mobile="09120004242").exists())

    def test_neighborhoods_open_only_at_the_threshold(self):
        self.hoods(9)
        self.assertEqual(self.row()["hoods"], [])
        Neighborhood.objects.create(city=self.city, name="یک‌بار دیده‌شده", seen=1)
        self.assertEqual(self.row()["hoods"], [])  # a name seen once does not count
        Neighborhood.objects.create(city=self.city, name="دهمی", seen=2)
        self.assertEqual(len(self.row()["hoods"]), 10)

    def test_districts_open_only_at_the_threshold(self):
        for i in range(2):
            District.objects.create(city=self.city, name=f"منطقه {i}", seen=2)
        self.assertEqual(self.row()["dists"], [])
        District.objects.create(city=self.city, name="منطقه ۹", seen=2)
        self.assertEqual(len(self.row()["dists"]), 3)

    def test_administrator_can_open_a_city_early(self):
        self.hoods(2, seen=1)
        self.city.regions_open = True
        self.city.save()
        self.assertEqual(len(self.row()["hoods"]), 2)

    def test_neighborhood_is_offered_under_its_district(self):
        dists = [District.objects.create(city=self.city, name=f"منطقه {i}", seen=2) for i in range(3)]
        self.hoods(10, district=dists[0])
        Neighborhood.objects.create(city=self.city, name="بدون منطقه", seen=2)
        row = self.row()
        self.assertEqual(len(row["dists"][0]["hoods"]), 10)
        self.assertEqual(row["dists"][1]["hoods"], [])
        self.assertEqual([h["name"] for h in row["hoods"]], ["بدون منطقه"])

    def test_form_rejects_a_neighborhood_of_another_district(self):
        a, b = (District.objects.create(city=self.city, name=n) for n in ("منطقه ۱", "منطقه ۲"))
        h = Neighborhood.objects.create(city=self.city, district=a, name="صدر")
        with self.neshan():
            login(MANAGER).post("/files/new/", self.form(dist=b.pk, hood=h.pk))
            self.assertFalse(Property.objects.filter(owner__mobile="09120004242").exists())
            other = Neighborhood.objects.get(name="ونک")
            login(MANAGER).post("/files/new/", self.form(hood=other.pk))
            self.assertFalse(Property.objects.filter(owner__mobile="09120004242").exists())

    def test_learned_neighborhood_gets_its_district_later(self):
        City.objects.filter(pk=self.city.pk).update(county=county_of(self.prov, "تبریز"))
        h = Neighborhood.objects.create(city=self.city, name="صدر", seen=1)
        places.learn(self.city, place_reply(zone="3", hood="صدر"))
        h.refresh_from_db()
        self.assertEqual((h.district.name, h.seen), ("منطقه ۳", 2))
        places.learn(self.city, place_reply(zone="3", hood="صدر"))
        self.assertEqual(District.objects.filter(city=self.city).count(), 1)

    def test_same_name_is_not_learned_twice(self):
        places.learn(self.city, place_reply(hood="سعادت‌آباد"))
        places.learn(self.city, place_reply(hood="سعادت آباد"))
        places.learn(self.city, place_reply(hood="سعادت اباد".replace("اباد", "آباد")))
        self.assertEqual(self.city.neighborhoods.count(), 1)

    def test_a_village_falls_back_to_the_county_and_teaches_nothing(self):
        natanz = City.objects.create(province=self.prov, name="نطنز", county=county_of(self.prov, "نطنز"))
        r = place_reply(city="", county="شهرستان نطنز")
        _, city, outside = places.find_city(r)
        self.assertEqual((city, outside), (natanz, True))
        with self.neshan(city="", county="شهرستان نطنز"):
            js = login(MANAGER).get("/geo/reverse/?lat=33.57&lng=51.6").json()
        self.assertEqual((js["city"], js["outside"]), (natanz.pk, True))

    def test_island_name_is_understood(self):
        kish = City.objects.create(province=self.prov, name="کیش", county=county_of(self.prov, "بندر لنگه"))
        self.assertEqual(places.find_city(place_reply(city="جزیره کیش"))[1], kish)

    def test_editing_a_file_in_a_locked_city_keeps_its_neighborhood(self):
        h = Neighborhood.objects.create(city=self.city, name="صدر", seen=1)
        p = Property.objects.create(agency=self.agency, agent=self.member(AGENT), neighborhood=h, deal="sale", size=90, rooms=2,
                                    price=9_000_000_000, lat=38.07, lng=46.3, title="ت")
        self.assertEqual(p.city, self.city)
        with self.neshan(hood="صدر") as get:
            login(MANAGER).post(f"/files/{p.pk}/edit/", self.form(version=p.version, owner_mode="new", omob="09120004243"))
        p.refresh_from_db()
        self.assertEqual(p.neighborhood, h)
        h.refresh_from_db()
        self.assertEqual(h.seen, 1)  # same point: nothing new to learn
        get.assert_not_called()

    def test_filters_show_the_note_until_the_city_opens(self):
        page = login(MANAGER).get(f"/files/?prov={self.prov.pk}&city={self.city.pk}").content.decode()
        self.assertIn(places.LOCKED_NOTE, page)
        self.hoods(10)
        page = login(MANAGER).get(f"/files/?prov={self.prov.pk}&city={self.city.pk}").content.decode()
        self.assertNotIn(places.LOCKED_NOTE, page)
        self.assertIn('name="hood"', page)

    def test_city_filter_finds_files_without_a_neighborhood(self):
        Property.objects.create(agency=self.agency, agent=self.member(AGENT), city=self.city, deal="sale", size=90, rooms=2,
                                price=9_000_000_000, title="بدون محله تبریز", status="active")
        self.assertIn("بدون محله تبریز", login(MANAGER).get(f"/files/?prov={self.prov.pk}&city={self.city.pk}").content.decode())

    def test_matching_without_neighborhoods(self):
        c = Contact.objects.create(agency=self.agency, first="خریدار", mobile="09120001111")
        d = Demand.objects.create(agency=self.agency, contact=c, agent=self.member(AGENT), deal="sale", city=self.city, province=self.prov,
                                  budget_max=10_000_000_000, size_min=50, size_max=200, rooms_min=1)
        p = Property.objects.create(agency=self.agency, agent=self.member(AGENT), city=self.city, deal="sale", size=90, rooms=2,
                                    price=9_000_000_000, title="ت", status="active")
        region = next(x for x in matching.match(d, p).criteria if x.key == "region")
        self.assertEqual(region.state, matching.ON)  # the whole city was asked for
        h = Neighborhood.objects.create(city=self.city, name="صدر")
        d.neighborhoods.set([h])
        region = next(x for x in matching.match(d, p).criteria if x.key == "region")
        self.assertEqual(region.state, matching.HALF)  # right city, neighborhood unknown
        p.city = City.objects.create(province=self.prov, name="مراغه")
        region = next(x for x in matching.match(d, p).criteria if x.key == "region")
        self.assertEqual(region.state, matching.OFF)

    def test_referral_works_for_a_city_without_neighborhoods(self):
        js = login(SECRETARY).get(f"/routing/suggest/?kind=demand&deal=sale&city={self.city.pk}").json()
        self.assertTrue(js["items"])

    def test_files_of_another_city_earn_no_referral_points(self):
        d, hoods = routing.demand_spec("sale", [], budget_max=20_000_000_000, city_id=self.city.pk)
        self.assertFalse([s.member.name for s in routing.suggest(self.agency, "sale", demand=d, hood_ids=hoods) if s.best])

    def test_intake_needs_only_a_city(self):
        login(SECRETARY).post("/intake/", {"kind": "demand", "deal": "sale", "name": "خریدار", "mobile": "09120002222", "source": "phone",
                                           "city": self.city.pk, "agent": self.member(AGENT).pk})
        d = Demand.objects.get(contact__mobile="09120002222")
        self.assertEqual((d.city, d.neighborhoods.count()), (self.city, 0))

    def test_demand_form_needs_no_district(self):
        a = login(AGENT)
        a.post("/demands/new/", {"contact_mode": "new", "cname": "متقاضی", "cmob": "09120003333", "deal": "sale", "prov": self.prov.pk,
                                 "city": self.city.pk, "budget_max": "9000000000", "size_min": "50", "size_max": "100", "rooms_min": "1",
                                 "source": "phone"})
        self.assertEqual(Demand.objects.get(contact__mobile="09120003333").city, self.city)

    def test_file_outside_vumelk_cannot_be_published_and_says_why(self):
        p = Property.objects.create(agency=self.agency, agent=self.member(AGENT), city=self.city, deal="sale", size=90, rooms=2, title="ت")
        self.assertTrue(any("ویوملک" in x for x in vumelk.missing_refs(p)))


def square(west, south, size=0.01):
    return {"type": "Polygon", "coordinates": [[[west, south], [west + size, south], [west + size, south + size],
                                                [west, south + size], [west, south]]]}


def address(hood="", zone="", city="تهران"):
    return {"formatted_address": "", "state": "استان تهران", "city": city, "neighbourhood": hood,
            "municipality_zone": zone, "village": "", "county": ""}


def box(west, south, east, north):
    return {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]]}


@override_settings(SECRETS_KEY="test-secrets-key")
class BoundaryTests(CRMTestCase):
    def setUp(self):
        cache.clear()
        self.city = City.objects.get(name="تهران")
        self.hood = self.city.neighborhoods.first()
        self.answers = {}

    def shape(self, kind, ref, west, name="", district_ref=""):
        return {"ref": ref, "kind": kind, "name": name, "province": "تهران", "city": "تهران", "city_ref": "c",
                "district_ref": district_ref, "geometry": square(west, 35.7)}

    def load(self, rows, points=3):
        def lookup(lat, lng):
            return next(a for west, a in self.answers.items() if west <= lng < west + 0.01)
        with mock.patch("apps.crm.services.places.lookup", side_effect=lookup), mock.patch("apps.crm.services.boundaries.PAUSE", 0):
            return boundaries.load_city(self.city, rows, points, say=lambda *_: None)

    def outline(self, level="hood", west=51.0, **kw):
        kw.setdefault("city", self.city)
        return Boundary.objects.create(level=level, name=kw.pop("name", "x"), geometry=json.dumps(square(west, 35.7)),
                                       south=35.7, west=west, north=35.71, east=west + 0.01, source="osm", **kw)

    def test_levels_of_openstreetmap(self):
        admin = {"boundary": "administrative"}
        self.assertEqual(classify({**admin, "admin_level": "7", "name": "شهر تهران"}), "city")
        self.assertIsNone(classify({**admin, "admin_level": "7", "name": "دهستان مویز"}))
        self.assertEqual(classify({**admin, "admin_level": "9", "name": "منطقه ۹"}), "district")
        self.assertEqual(classify({**admin, "admin_level": "10", "name": "ناحیه ۲"}), "area")
        self.assertEqual(classify({**admin, "admin_level": "10", "name": "کوی ولیعصر"}), "hood")
        self.assertEqual(classify({"place": "quarter", "name": "برومند"}), "place")

    def test_shape_takes_the_name_neshan_gives_it(self):
        self.answers[51.0] = address("نام نشان", "7")
        made = self.load([self.shape("hood", "w1", 51.0, "مرز محله")])
        self.assertEqual([b.name for b in made], ["نام نشان"])
        hood = Neighborhood.objects.get(city=self.city, name="نام نشان")
        self.assertTrue(hood.verified)
        self.assertEqual(hood.district.name, "منطقه ۷")

    def test_district_neshan_reports_replaces_an_older_one(self):
        wrong = self.city.districts.get(name="منطقه ۲")
        right = self.city.districts.get(name="منطقه ۵")
        hood = Neighborhood.objects.create(city=self.city, district=wrong, name="جابجا")
        p = Property.objects.first()
        Property.objects.filter(pk=p.pk).update(neighborhood=hood, district=wrong)
        self.assertEqual(places.confirm(self.city, "5", "جابجا"), (right, hood))
        hood.refresh_from_db()
        p.refresh_from_db()
        self.assertEqual((hood.district, p.district), (right, right))

    def test_outline_gives_the_neighborhood_its_centre(self):
        self.answers[51.0] = address("مرکزدار")
        self.load([self.shape("hood", "w1", 51.0)])
        hood = Neighborhood.objects.get(city=self.city, name="مرکزدار")
        self.assertAlmostEqual(hood.lng, 51.005, places=2)

    def test_align_only_reports(self):
        a = Neighborhood.objects.create(city=self.city, name="قدیمی الف")
        target = Neighborhood.objects.create(city=self.city, name="نام نشان")
        self.outline(neighborhood=target)
        said = []
        with mock.patch("apps.crm.services.boundaries.neshan.geocode", return_value=(35.7, 51.4)), \
                mock.patch("apps.crm.services.places.lookup", return_value=address("نام نشان")):
            boundaries.align(self.city, said.append)
        self.assertIn("قدیمی الف → نام نشان?", said)
        self.assertTrue(Neighborhood.objects.filter(pk=a.pk).exists())

    def test_merge_goes_to_the_name_it_is_given(self):
        a = Neighborhood.objects.create(city=self.city, name="قدیمی الف")
        target = Neighborhood.objects.create(city=self.city, name="نام نشان")
        boundaries.merge_names(self.city, [("قدیمی الف", "نام نشان")], say=lambda *_: None)
        self.assertFalse(Neighborhood.objects.filter(pk=a.pk).exists())
        target.refresh_from_db()
        self.assertIn("قدیمی الف", target.known_as)

    def test_merge_with_an_unknown_name_changes_nothing(self):
        a = Neighborhood.objects.create(city=self.city, name="قدیمی الف")
        b = Neighborhood.objects.create(city=self.city, name="قدیمی ب")
        target = Neighborhood.objects.create(city=self.city, name="نام نشان")
        with self.assertRaises(ValueError):
            boundaries.merge_names(self.city, [("قدیمی الف", target.name), ("قدیمی ب", "نام ناموجود")], say=lambda *_: None)
        self.assertEqual(Neighborhood.objects.filter(pk__in=[a.pk, b.pk]).count(), 2)

    def test_shapes_with_one_name_become_one_outline(self):
        self.answers.update({51.0: address("یکی"), 51.02: address("یکی")})
        made = self.load([self.shape("hood", "w1", 51.0), self.shape("hood", "w2", 51.02)])
        self.assertEqual(len(made), 1)
        self.assertEqual(Neighborhood.objects.filter(city=self.city, name="یکی").count(), 1)

    def test_shape_without_a_clear_name_waits_for_review(self):
        calls = iter(["الف", "ب", "ج"])
        with mock.patch("apps.crm.services.places.lookup", side_effect=lambda *_: address(next(calls))), \
                mock.patch("apps.crm.services.boundaries.PAUSE", 0):
            made = boundaries.load_city(self.city, [self.shape("hood", "w1", 51.0, "نام OSM")], say=lambda *_: None)
        self.assertTrue(made[0].review)
        self.assertFalse(Neighborhood.objects.filter(name__in=["الف", "ب", "ج"]).exists())
        self.assertEqual(boundaries.for_selection(city=self.city), ([], []))

    def test_quota_running_out_leaves_the_city_as_it_was(self):
        old = self.outline(neighborhood=self.hood)
        with mock.patch("apps.crm.services.places.lookup", side_effect=neshan.NeshanError("سهمیه تمام شد")), \
                mock.patch("apps.crm.services.boundaries.PAUSE", 0), self.assertRaises(neshan.NeshanError):
            boundaries.load_city(self.city, [self.shape("hood", "w1", 51.0)], say=lambda *_: None)
        self.assertTrue(Boundary.objects.filter(pk=old.pk).exists())

    def test_point_outranks_the_neighborhood_chosen_in_the_form(self):
        other = Neighborhood.objects.create(city=self.city, name="محله نشان", verified=True)
        p = Property.objects.filter(city=self.city).first()
        p.neighborhood = self.hood
        with mock.patch("apps.crm.services.places.lookup", return_value=address("محله نشان")):
            places.from_point(p, 35.7, 51.4)
        self.assertEqual(p.neighborhood, other)

    def test_old_name_finds_the_merged_neighborhood_and_makes_no_duplicate(self):
        into = Neighborhood.objects.create(city=self.city, name="نام رسمی")
        old = Neighborhood.objects.create(city=self.city, name="نام قدیمی", vumelk_id=991)
        d = Demand.objects.first()
        d.neighborhoods.add(old)
        p = Property.objects.first()
        Property.objects.filter(pk=p.pk).update(neighborhood=old)
        places.merge_hood(old, into)
        into.refresh_from_db()
        p.refresh_from_db()
        self.assertEqual((p.neighborhood, into.vumelk_id), (into, 991))
        self.assertIn(into, d.neighborhoods.all())
        count = Neighborhood.objects.count()
        places.learn(self.city, address("نام قدیمی"))
        self.assertEqual(Neighborhood.objects.count(), count)

    def halves(self, west_name="غرب", east_name="شرق", split_at=51.005):
        """Neshan names the western part of a square one thing and the eastern part another."""
        return lambda p: address(west_name if p.x < split_at else east_name, "2")

    def refine(self, ask):
        with mock.patch("apps.crm.services.boundaries.PAUSE", 0):
            return boundaries.refine_city(self.city, ask, say=lambda *_: None)

    def test_grid_points_lie_inside_the_shape(self):
        from shapely.geometry import shape
        geom = shape(square(51.0, 35.7))
        pts = boundaries.grid_points(geom, 12)
        self.assertEqual(len(pts), 12)
        self.assertTrue(all(geom.contains(p) for p in pts))
        self.assertEqual(len({(round(p.x, 6), round(p.y, 6)) for p in pts}), 12)

    def test_outline_is_divided_where_neshan_divides_the_ground(self):
        self.outline(neighborhood=self.hood, name=self.hood.name)
        made, stats = self.refine(self.halves())
        self.assertEqual(stats["split"], 1)
        from shapely.geometry import shape
        share = {b.name: shape(json.loads(b.geometry)).area / 0.0001 for b in made}
        self.assertEqual(set(share), {"غرب", "شرق"})
        # eight points in the square, so the line falls within a grid step of the truth
        self.assertAlmostEqual(share["غرب"], 0.5, delta=0.2)
        self.assertAlmostEqual(share["غرب"] + share["شرق"], 1, places=6)
        west = Neighborhood.objects.get(city=self.city, name="غرب")
        self.assertEqual((west.verified, west.district.name), (True, "منطقه ۲"))

    def test_a_few_points_across_the_street_do_not_divide(self):
        self.outline(neighborhood=self.hood, name=self.hood.name)
        _, stats = self.refine(self.halves(self.hood.name, "همسایه", split_at=51.0095))
        self.assertEqual((stats["split"], stats["kept"]), (0, 1))
        self.assertEqual(Boundary.objects.get(city=self.city, level="hood").neighborhood, self.hood)

    def test_outline_neshan_calls_otherwise_is_renamed(self):
        self.outline(neighborhood=self.hood, name=self.hood.name)
        made, stats = self.refine(lambda p: address("نام درست", "2"))
        self.assertEqual((stats["renamed"], [b.name for b in made]), (1, ["نام درست"]))

    def test_parts_of_one_name_become_one_outline(self):
        self.outline(neighborhood=self.hood, name=self.hood.name, west=51.0)
        other = self.city.neighborhoods.exclude(pk=self.hood.pk).first()
        self.outline(neighborhood=other, name=other.name, west=51.01)
        made, _ = self.refine(lambda p: address("یکی", "2"))
        self.assertEqual([(b.name, round(b.west, 3), round(b.east, 3)) for b in made], [("یکی", 51.0, 51.02)])

    def test_quota_running_out_midway_changes_nothing(self):
        old = self.outline(neighborhood=self.hood, name=self.hood.name)
        with self.assertRaises(neshan.NeshanError):
            self.refine(mock.Mock(side_effect=neshan.NeshanError("سهمیه تمام شد")))
        self.assertTrue(Boundary.objects.filter(pk=old.pk).exists())

    def test_saved_file_reports_a_point_neshan_names_otherwise(self):
        b = self.outline(neighborhood=self.hood, name=self.hood.name)
        p = Property.objects.filter(city=self.city).first()
        with mock.patch("apps.crm.services.places.lookup", return_value=address("محله دیگر", "3")):
            places.from_point(p, 35.7051234, 51.0051234)
        miss = BoundaryMiss.objects.get(boundary=b)
        self.assertEqual((miss.name, miss.zone, miss.lat, miss.lng), ("محله دیگر", "3", 35.7051, 51.0051))
        self.assertEqual(p.neighborhood.name, "محله دیگر")

    def test_matching_or_old_name_reports_nothing(self):
        self.hood.known_as = "نام قدیمی"
        self.hood.save()
        self.outline(neighborhood=self.hood, name=self.hood.name)
        p = Property.objects.filter(city=self.city).first()
        for name in (self.hood.name, "نام قدیمی"):
            with mock.patch("apps.crm.services.places.lookup", return_value=address(name)):
                places.from_point(p, 35.705, 51.005)
        self.assertFalse(BoundaryMiss.objects.exists())

    def test_name_where_no_outline_is_reported_as_a_gap(self):
        self.outline(neighborhood=self.hood, name=self.hood.name)
        p = Property.objects.filter(city=self.city).first()
        with mock.patch("apps.crm.services.places.lookup", return_value=address("بیرون")):
            places.from_point(p, 35.9, 51.9)
        with mock.patch("apps.crm.services.places.lookup", return_value=address("")):
            places.from_point(p, 35.95, 51.95)
        miss = BoundaryMiss.objects.get()
        self.assertEqual((miss.name, miss.boundary, miss.city, miss.kind), ("بیرون", None, self.city, "بیرون از مرزها"))

    def test_city_without_outlines_reports_no_gaps(self):
        p = Property.objects.filter(city=self.city).first()
        with mock.patch("apps.crm.services.places.lookup", return_value=address("هرجا")):
            places.from_point(p, 35.9, 51.9)
        self.assertFalse(BoundaryMiss.objects.exists())

    def test_point_neshan_puts_in_another_city_is_reported_and_changes_nothing(self):
        rey = self.rey()
        Neighborhood.objects.create(city=rey, name="محله ری", verified=True)
        p = Property.objects.filter(city=self.city).first()
        before = p.neighborhood
        with mock.patch("apps.crm.services.places.lookup", return_value=address("محله ری", "20", city="ری")):
            places.from_point(p, 35.6, 51.4)
        miss = BoundaryMiss.objects.get()
        self.assertEqual((miss.city, miss.neshan_city, miss.name, miss.kind), (self.city, "ری", "محله ری", "شهر دیگر"))
        self.assertEqual(p.neighborhood, before)

    def test_broken_outline_never_stops_a_save(self):
        b = self.outline(neighborhood=self.hood, name=self.hood.name)
        Boundary.objects.filter(pk=b.pk).update(geometry="not json")
        p = Property.objects.filter(city=self.city).first()
        with mock.patch("apps.crm.services.places.lookup", return_value=address("محله دیگر")):
            places.from_point(p, 35.705, 51.005)
        self.assertEqual(p.neighborhood.name, "محله دیگر")

    def test_refine_uses_reported_points_and_clears_them(self):
        b = self.outline(neighborhood=self.hood, name=self.hood.name)
        for lng in (51.0085, 51.0088, 51.0091, 51.0094, 51.0097):
            BoundaryMiss.objects.create(city=self.city, boundary=b, name="گوشه", zone="2", lat=35.705, lng=lng)
        asked = []
        made, stats = self.refine(lambda p: asked.append(p) or address(self.hood.name, "2"))
        self.assertEqual(stats["split"], 1)
        self.assertIn("گوشه", {x.name for x in made})
        self.assertFalse(BoundaryMiss.objects.exists())
        self.assertEqual(len(asked), boundaries.FEWEST)

    def test_admin_lists_outlines_with_reports(self):
        b = self.outline(neighborhood=self.hood, name=self.hood.name)
        BoundaryMiss.objects.create(city=self.city, boundary=b, name="x", lat=35.7, lng=51.0)
        BoundaryMiss.objects.create(city=self.city, name="شکاف", lat=35.8, lng=51.2)
        admin_user = get_user_model().objects.create_superuser("root", password="x-Pass-12345")
        c = Client()
        c.force_login(admin_user)
        r = c.get("/admin/crm/boundary/?misses=yes")
        self.assertContains(r, self.hood.name)
        self.assertEqual(c.get(f"/admin/crm/boundary/{b.pk}/change/").status_code, 200)
        r = c.get("/admin/crm/boundarymiss/?kind=gap")
        self.assertContains(r, "شکاف")
        self.assertNotContains(r, ">x<")

    def rey(self):
        return City.objects.get_or_create(province=self.city.province, name="ری")[0]

    def zone_20(self):
        """Tehran's district 20 with a neighborhood, outlines, a file and two requests."""
        dist = District.objects.create(city=self.city, name="منطقه ۲۰", verified=True)
        hood = Neighborhood.objects.create(city=self.city, district=dist, name="دولت آباد", verified=True)
        self.outline("city", name="تهران")
        Boundary.objects.filter(city=self.city, level="city").update(geometry=json.dumps(box(51.0, 35.7, 51.02, 35.71)), east=51.02)
        self.outline("district", west=51.01, name=dist.name, district=dist)
        self.outline("area", west=51.01, name="ناحیه ۱", district=dist)
        self.outline(west=51.01, name=hood.name, district=dist, neighborhood=hood)
        p = Property.objects.filter(city=self.city).first()
        Property.objects.filter(pk=p.pk).update(district=dist, neighborhood=hood)
        only = Demand.objects.filter(agency=self.agency).first()
        only.city = self.city
        only.save()
        only.districts.set([dist])
        only.neighborhoods.set([hood])
        both = Demand.objects.filter(agency=self.agency).exclude(pk=only.pk).first()
        both.city = self.city
        both.save()
        both.neighborhoods.set([hood, self.hood])
        return dist, hood, p, only, both

    def in_rey(self, n):
        from shapely.geometry import Point
        return [(Point(51.012 + i * 0.001, 35.705), address("دولت آباد", "20", city="ری")) for i in range(n)]

    def test_district_neshan_puts_in_another_city_moves_with_all_in_it(self):
        rey = self.rey()
        dist, hood, p, only, both = self.zone_20()
        moved = boundaries.settle(self.city, self.in_rey(boundaries.SETTLE_POINTS), say=lambda *_: None)
        self.assertEqual(moved, [(dist, rey, 1)])
        for row in (dist, hood, p, only, both):
            row.refresh_from_db()
        self.assertEqual((dist.city, hood.city, p.city, p.district, only.city), (rey, rey, rey, dist, rey))
        self.assertEqual(both.city, self.city)  # asks for both cities: left for a person
        self.assertEqual(set(Boundary.objects.filter(district=dist).values_list("city", flat=True)), {rey.pk})
        tehran = Boundary.objects.get(city=self.city, level="city")
        self.assertAlmostEqual(tehran.east, 51.01, places=6)
        self.assertEqual(Boundary.objects.get(city=rey, level="city").west, 51.01)
        rey.refresh_from_db()
        self.assertTrue(rey.regions_open)
        self.assertEqual(places.read(address("دولت آباد", "20", city="ری"), rey), (dist, hood))

    def test_district_joins_one_of_the_same_name_in_the_other_city(self):
        rey = self.rey()
        there = District.objects.create(city=rey, name="منطقه ۲۰")
        same = Neighborhood.objects.create(city=rey, district=there, name="دولت آباد", vumelk_id=77)
        dist, hood, p, only, _ = self.zone_20()
        boundaries.settle(self.city, self.in_rey(boundaries.SETTLE_POINTS), say=lambda *_: None)
        self.assertFalse(District.objects.filter(pk=dist.pk).exists())
        self.assertFalse(Neighborhood.objects.filter(pk=hood.pk).exists())
        p.refresh_from_db()
        self.assertEqual((p.city, p.district, p.neighborhood), (rey, there, same))
        self.assertEqual(list(only.districts.all()), [there])
        self.assertEqual(Boundary.objects.get(level="hood", neighborhood=same).city, rey)

    def test_a_few_points_in_another_city_move_nothing(self):
        self.rey()
        dist, *_ = self.zone_20()
        self.assertEqual(boundaries.settle(self.city, self.in_rey(boundaries.SETTLE_POINTS - 1), say=lambda *_: None), [])
        dist.refresh_from_db()
        self.assertEqual(dist.city, self.city)

    def test_import_puts_a_district_where_neshan_puts_it(self):
        rey = self.rey()
        self.answers.update({51.0: address("دولت آباد", "20", city="ری"), 51.02: address("نارمک", "8")})
        self.load([self.shape("district", "d20", 51.0), self.shape("hood", "w1", 51.0),
                   self.shape("district", "d8", 51.02), self.shape("hood", "w2", 51.02)])
        self.assertEqual(Neighborhood.objects.get(name="دولت آباد").city, rey)
        self.assertEqual(rey.districts.get().name, "منطقه ۲۰")
        self.assertEqual(Neighborhood.objects.get(name="نارمک").city, self.city)

    def test_refine_leaves_points_of_another_city_out(self):
        self.outline(neighborhood=self.hood, name=self.hood.name)
        made, stats = self.refine(lambda p: address("دولت آباد", "20", city="ری") if p.x > 51.005 else address(self.hood.name, "2"))
        self.assertEqual(([b.name for b in made], stats["split"]), ([self.hood.name], 0))
        self.assertFalse(Neighborhood.objects.filter(name="دولت آباد").exists())

    def test_refine_of_named_outlines_finds_a_corner_and_grows_the_neighbour(self):
        other = self.city.neighborhoods.exclude(pk=self.hood.pk).first()
        mine = self.outline(neighborhood=self.hood, name=self.hood.name, west=51.0)
        theirs = self.outline(neighborhood=other, name=other.name, west=51.01)
        BoundaryMiss.objects.create(city=self.city, boundary=theirs, name="z", lat=35.705, lng=51.015)

        def ask(p):
            if p.x > 51.008 and p.y > 35.708:
                return address("گوشه", "2")
            return address(other.name if p.x > 51.007 else self.hood.name, "2")
        with mock.patch("apps.crm.services.boundaries.PAUSE", 0):
            made, stats = boundaries.refine_city(self.city, ask, lambda *_: None, only=[self.hood.name], density=400, share=0)
        self.assertEqual({b.name for b in made}, {self.hood.name, "گوشه"})
        self.assertFalse(Boundary.objects.filter(pk=mine.pk).exists())
        theirs.refresh_from_db()
        self.assertEqual(stats["grown"], 1)
        self.assertAlmostEqual(theirs.west, 51.007, delta=0.0006)
        self.assertTrue(BoundaryMiss.objects.filter(boundary=theirs).exists())  # the neighbour kept its reports

    def test_refine_names_an_outline_that_does_not_exist(self):
        with self.assertRaises(ValueError):
            boundaries.refine_plan(self.city, ["ناموجود"])

    def gap_city(self):
        """A district two squares wide whose western square alone has an outline."""
        dist = self.city.districts.get(name="منطقه ۲")
        Boundary.objects.create(level="district", name=dist.name, city=self.city, district=dist, source="osm",
                                geometry=json.dumps(box(51.0, 35.7, 51.02, 35.71)), south=35.7, west=51.0, north=35.71, east=51.02)
        return self.outline(neighborhood=self.hood, name=self.hood.name, district=dist)

    def fill(self, ask):
        with mock.patch("apps.crm.services.boundaries.PAUSE", 0):
            return boundaries.fill_gaps(self.city, ask, say=lambda *_: None)

    def test_gap_neshan_names_joins_that_outline(self):
        mine = self.gap_city()
        self.assertEqual(len(boundaries.gap_parts(self.city)), 1)
        made, stats = self.fill(lambda p: address(self.hood.name, "2"))
        mine.refresh_from_db()
        self.assertEqual((made, stats["grown"], round(mine.east, 3)), ([], 1, 51.02))
        self.assertEqual(boundaries.gap_parts(self.city), [])

    def test_gap_with_two_names_is_divided_and_a_new_name_gets_an_outline(self):
        self.gap_city()
        made, _ = self.fill(lambda p: address("تازه", "2") if p.x > 51.015 else address(self.hood.name, "2"))
        self.assertEqual([b.name for b in made], ["تازه"])
        self.assertAlmostEqual(made[0].west, 51.015, delta=0.002)
        self.assertEqual(Neighborhood.objects.get(city=self.city, name="تازه").district.name, "منطقه ۲")

    def test_gap_neshan_gives_no_name_stays_empty(self):
        mine = self.gap_city()
        made, stats = self.fill(lambda p: address("", "2"))
        mine.refresh_from_db()
        self.assertEqual((made, stats["unnamed"], round(mine.east, 3)), ([], 1, 51.01))

    def test_fill_uses_reported_gap_points_and_clears_them(self):
        self.gap_city()
        for lat in (35.702, 35.705, 35.708):
            BoundaryMiss.objects.create(city=self.city, name="گزارش‌شده", zone="2", lat=lat, lng=51.019)
        made, _ = self.fill(lambda p: address("", "2"))
        self.assertEqual([b.name for b in made], ["گزارش‌شده"])
        self.assertFalse(BoundaryMiss.objects.exists())

    def test_parts_carry_the_ids_a_picker_needs(self):
        dist = self.city.districts.get(name="منطقه ۲")
        self.outline("city", name="تهران")
        self.outline("district", name=dist.name, district=dist)
        self.outline(neighborhood=self.hood, name=self.hood.name, district=dist)
        c = login(AGENT)
        self.assertEqual([(x["level"], x["dist"]) for x in c.get(f"/geo/shape/?city={self.city.pk}").json()["parts"]], [("district", dist.pk)])
        r = c.get(f"/geo/shape/?dist={dist.pk}").json()
        self.assertEqual([x["hood"] for x in r["parts"] if x["level"] == "hood"], [self.hood.pk])

    def test_country_view_has_every_province_simplified(self):
        prov = self.city.province
        detail = {"type": "Polygon", "coordinates": [[[51 + i / 1000, 35.7 + (i % 2) / 100000] for i in range(50)] + [[51.05, 36.0], [51.0, 35.7]]]}
        Boundary.objects.create(level="province", name=prov.name, province=prov, source="neshan", geometry=json.dumps(detail),
                                south=35.7, west=51.0, north=36.0, east=51.05)
        r = login(AGENT).get("/geo/shape/?level=country").json()
        self.assertEqual([(x["level"], x["prov"]) for x in r["shapes"]], [("province", prov.pk)])
        self.assertLess(len(r["shapes"][0]["geometry"]["coordinates"][0]), 10)

    def test_intake_offers_the_map_when_neshan_has_a_key(self):
        sec = login(SECRETARY)
        with mock.patch("apps.crm.views.routing._neshan_map", return_value=None):
            self.assertNotIn('id="hp-map"', sec.get("/intake/").content.decode())
        with mock.patch("apps.crm.views.routing._neshan_map", return_value={"key": "k", "center": [35.7, 51.39]}):
            page = sec.get("/intake/").content.decode()
        self.assertIn('id="hp-map"', page)
        self.assertIn('id="neshan-cfg"', page)
        dist = self.city.districts.get(name="منطقه ۲")
        self.assertIn(f'data-dist="{dist.pk}"', page)

    def test_city_outline_comes_with_its_parts(self):
        self.outline("city", name="تهران")
        self.outline("district", name="منطقه ۱")
        r = login(AGENT).get(f"/geo/shape/?city={self.city.pk}").json()
        self.assertEqual([x["level"] for x in r["shapes"]], ["city"])
        self.assertEqual([x["level"] for x in r["parts"]], ["district"])
        self.assertEqual(r["bounds"], [35.7, 51.0, 35.71, 51.01])

    def test_several_neighborhoods_are_drawn_together(self):
        other = self.city.neighborhoods.exclude(pk=self.hood.pk).first()
        self.outline(neighborhood=self.hood, west=51.0)
        self.outline(neighborhood=other, west=51.2)
        r = login(SECRETARY).get(f"/geo/shape/?hood={self.hood.pk}&hood={other.pk}").json()
        self.assertEqual(len(r["shapes"]), 2)
        self.assertEqual(r["bounds"][1::2], [51.0, 51.21])

    def test_neshan_outline_of_a_city_wins_over_openstreetmap(self):
        self.outline("city", name="تهران")
        mine = self.outline("city", name="تهران", west=51.3)
        Boundary.objects.filter(pk=mine.pk).update(source="neshan")
        self.assertEqual(boundaries.for_selection(city=self.city)[0][0].pk, mine.pk)

    def test_province_shows_its_cities(self):
        for level, source in (("province", "neshan"), ("city", "neshan")):
            b = self.outline(level, province=self.city.province, city=None)
            Boundary.objects.filter(pk=b.pk).update(source=source)
        chosen, parts = boundaries.for_selection(prov=self.city.province)
        self.assertEqual(([x.level for x in chosen], [x.level for x in parts]), (["province"], ["city"]))

    def test_place_with_no_outline_answers_empty(self):
        r = login(AGENT).get(f"/geo/shape/?hood={self.hood.pk}").json()
        self.assertEqual((r["shapes"], r["bounds"]), ([], None))

    def test_outlines_need_a_signed_in_member(self):
        self.assertEqual(Client().get(f"/geo/shape/?city={self.city.pk}").status_code, 302)

    def test_place_with_no_files_still_shows_the_map(self):
        cfg = NeshanConfig(pk=1)
        cfg.service_key, cfg.map_key = SERVICE_KEY, MAP_KEY
        cfg.save()
        empty = Neighborhood.objects.create(city=self.city, name="بدون فایل", verified=True)
        q = f"prov={self.city.province_id}&city={self.city.pk}&hood={empty.pk}"
        page = login(MANAGER).get(f"/files/?view=map&{q}").content.decode()
        self.assertIn('id="nfmap"', page)
        NeshanConfig.objects.all().delete()
        self.assertNotIn('id="nfmap"', login(MANAGER).get(f"/files/?view=map&{q}").content.decode())

    def test_files_map_asks_for_the_outline_of_the_filter(self):
        cfg = NeshanConfig(pk=1)
        cfg.service_key, cfg.map_key = SERVICE_KEY, MAP_KEY
        cfg.save()
        q = f"prov={self.city.province_id}&city={self.city.pk}&hood={self.hood.pk}"
        with mock.patch("apps.integrations.neshan.requests.get", return_value=mock.Mock(status_code=200, json=lambda: {"items": []})):
            r = login(MANAGER).get(f"/files/?view=map&{q}")
        self.assertEqual(r.context["shape_query"], q)


OUTSIDE, OUTSIDE2 = "09350000001", "09350000002"


class NetworkTests(CRMTestCase):
    """Two agencies. Parseh (the demo agency) holds files; Alborz asks for them."""

    def setUp(self):
        cache.clear()
        self.other = Agency.objects.create(name="املاک البرز")
        defaults.ensure_agency_defaults(self.other)
        self.boss = self.add_member(OUTSIDE, "سارا البرزی", Member.MANAGER)
        self.colleague = self.add_member(OUTSIDE2, "کاوه البرزی", Member.AGENT)
        self.join(self.agency)
        self.join(self.other)
        self.city = City.objects.get(name="تهران")
        self.hood = Neighborhood.objects.get(name="ونک")
        self.holder = self.member(AGENT)
        self.owner = Contact.objects.create(agency=self.agency, first="مالک", last="محرمانه", mobile="09351112233")
        self.p = Property.objects.create(
            agency=self.agency, agent=self.holder, owner=self.owner, title="ملک خانم رضایی 09351112233", deal="sale", size=120, rooms=2, price=10_000_000_000,
            floor_price=8_123_000_000, price_note="یادداشت قیمت محرمانه", note="یادداشت داخلی محرمانه", description="توضیح محرمانه 09351112233",
            address="خیابان محرمانه پلاک ۷", city=self.city, district=self.hood.district, neighborhood=self.hood, lat=35.7571234, lng=51.4101234,
            visibility="network", status="active")
        self.buyer = Contact.objects.create(agency=self.other, first="مشتری", last="البرز", mobile="09354445566")
        self.d = Demand.objects.create(agency=self.other, contact=self.buyer, agent=self.colleague, deal="sale", city=self.city,
                                       budget_min=8_000_000_000, budget_max=11_000_000_000, size_min=100, size_max=140, rooms_min=2)
        self.d.neighborhoods.add(self.hood)

    def add_member(self, mobile, name, role):
        user = get_user_model().objects.create(username=mobile, mobile=mobile)
        return Member.objects.create(agency=self.other, user=user, name=name, mobile=mobile, role=role)

    def join(self, agency):
        return NetworkMembership.objects.create(agency=agency, terms_version=network.TERMS_VERSION)

    def see(self, url="/network/", mobile=OUTSIDE2):
        return login(mobile).get(url)

    def ask(self, mobile=OUTSIDE2, demand=None):
        return login(mobile).post(f"/network/{self.p.pk}/request/", {"demand": (demand or self.d).pk, "note": "سلام"})

    def asked(self):
        self.ask()
        return NetworkRequest.objects.get(property=self.p, demand=self.d)

    def accept(self, mobile=AGENT):
        req = self.asked()
        login(mobile).post(f"/network/requests/{req.pk}/answer/", {"accept": "1", "commission": "پنجاه پنجاه"})
        req.refresh_from_db()
        return req

    # membership

    def test_access_log_shows_network_events(self):
        login(OUTSIDE).post("/network/leave/")
        page = login(OUTSIDE).get("/access/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "خروج از شبکه همکاران")

    def test_every_logged_action_has_a_tone(self):
        from apps.crm.views.reports import ACTION_TONES
        self.assertEqual(set(ACTION_TONES), set(dict(AccessLog.ACTIONS)))

    def test_agency_outside_the_network_sees_nothing(self):
        NetworkMembership.objects.filter(agency=self.other).delete()
        self.assertEqual(self.see()["Location"], "/network/join/")
        self.assertEqual(self.see(f"/network/{self.p.pk}/")["Location"], "/network/join/")
        self.assertEqual(self.ask()["Location"], "/network/join/")
        self.assertFalse(NetworkRequest.objects.exists())

    def test_only_the_manager_accepts_the_terms_and_must_tick_them(self):
        NetworkMembership.objects.filter(agency=self.other).delete()
        self.assertEqual(login(OUTSIDE2).post("/network/join/", {"accept": "1"}).status_code, 403)
        login(OUTSIDE).post("/network/join/", {})
        self.assertFalse(network.is_member(self.other))
        login(OUTSIDE).post("/network/join/", {"accept": "1"})
        m = NetworkMembership.objects.get(agency=self.other)
        self.assertEqual((m.terms_version, m.accepted_by), (network.TERMS_VERSION, self.boss))
        self.assertTrue(AccessLog.objects.filter(agency=self.other, action="network").exists())

    def test_new_terms_close_the_network_until_accepted_again(self):
        with mock.patch.object(network, "TERMS_VERSION", network.TERMS_VERSION + 1):
            self.assertFalse(network.is_member(self.other))
            self.assertFalse(network.listings().exists())

    def test_leaving_takes_the_files_out_and_cancels_what_was_open(self):
        req = self.asked()
        self.assertEqual(login(AGENT).post("/network/leave/").status_code, 403)
        login(MANAGER).post("/network/leave/")
        self.p.refresh_from_db()
        req.refresh_from_db()
        self.assertEqual((self.p.visibility, req.status), ("agency", "canceled"))
        self.assertEqual(self.see(f"/network/{self.p.pk}/").status_code, 404)

    def test_network_visibility_needs_membership(self):
        NetworkMembership.objects.filter(agency=self.agency).delete()
        errors = views_properties.form_errors({**views_properties._form_initial(self.p, None), "vis": "network", "version": ""}, self.holder)
        self.assertIn("vis", errors)

    # what crosses

    def test_card_holds_only_the_allowed_fields(self):
        p = network.listings().get(pk=self.p.pk)
        self.assertEqual(set(network.card(p, self.colleague)), {"id", "url", "code", "deal", "deal_label", "kind", "size", "rooms", "price", "hood", "city",
                                                                  "title", "photos", "agency", "agent", "own", "updated_at"})

    @override_settings(SECRETS_KEY="test-secrets-key")
    def test_nothing_private_reaches_another_agency(self):
        secrets = ["محرمانه", "رضایی", "8,123", "۸٫۱", "8123000000", "09351112233", "۰۹۳۵۱۱۱۲۲۳۳", "35.7571", "51.4101", self.holder.mobile]
        cfg = NeshanConfig(pk=1)
        cfg.service_key, cfg.map_key = SERVICE_KEY, MAP_KEY
        cfg.save()
        c = login(OUTSIDE2)
        with mock.patch("apps.integrations.neshan.requests.get", return_value=mock.Mock(status_code=200, json=lambda: {"items": [{"location": {"latitude": 35.76, "longitude": 51.41}}]})):
            replies = [c.get(u) for u in ("/network/", "/network/?view=map", f"/network/{self.p.pk}/")]
        pins = replies[1].context["pins"]
        self.assertTrue(pins)
        # On the map the data sits in a JSON block with Persian escaped, so it is read back first.
        pages = [r.content.decode() for r in replies] + [json.dumps(pins, ensure_ascii=False)]
        for page in pages[:1] + pages[2:]:
            self.assertIn("ونک", page)
        for page in pages:
            for word in secrets:
                self.assertNotIn(word, page)

    def test_map_never_uses_the_point_of_the_file(self):
        Neighborhood.objects.filter(pk=self.hood.pk).update(lat=35.75, lng=51.40)
        p = network.listings().get(pk=self.p.pk)
        pin = network.pins([p], self.colleague)[0]
        self.assertTrue(pin["approx"])
        self.assertLess(abs(pin["lat"] - 35.75), 0.006)
        self.assertNotEqual(round(pin["lat"], 3), 35.757)

    def test_score_gives_nothing_away_about_the_floor_price(self):
        ctx = matching.DemandContext(self.d)
        low = network.score(ctx, self.p)
        self.p.floor_price = 1_000_000_000
        self.assertEqual(network.score(ctx, self.p), low)

    def test_only_network_files_cross(self):
        for vis in ("personal", "private", "agency", "public"):
            Property.objects.filter(pk=self.p.pk).update(visibility=vis)
            self.assertEqual(self.see(f"/network/{self.p.pk}/").status_code, 404, vis)

    def test_closed_file_leaves_the_network(self):
        Property.objects.filter(pk=self.p.pk).update(status="sold")
        self.assertEqual(self.see(f"/network/{self.p.pk}/").status_code, 404)

    def test_files_of_the_crm_stay_closed_to_the_other_agency(self):
        self.assertEqual(self.see(f"/files/{self.p.pk}/").status_code, 404)

    def test_own_file_opens_as_a_file(self):
        self.assertEqual(self.see(f"/network/{self.p.pk}/", AGENT)["Location"], f"/files/{self.p.pk}/")

    # filters

    def ids(self, query):
        return [c["id"] for c in self.see(f"/network/?{query}").context["cards"]]

    def test_filters(self):
        self.assertIn(self.p.pk, self.ids(f"hood={self.hood.pk}"))
        self.assertNotIn(self.p.pk, self.ids("hood=" + str(Neighborhood.objects.exclude(pk=self.hood.pk).first().pk)))
        self.assertIn(self.p.pk, self.ids(f"prov={self.city.province_id}&city={self.city.pk}"))
        self.assertIn(self.p.pk, self.ids(f"dist={self.hood.district_id}"))
        self.assertIn(self.p.pk, self.ids("price=10-20"))
        self.assertNotIn(self.p.pk, self.ids("price=lt5"))
        self.assertNotIn(self.p.pk, self.ids("deal=rent"))

    def test_price_filter_cannot_find_the_floor_price(self):
        self.assertNotIn(self.p.pk, self.ids("price=5-10"))

    def test_bad_filters_are_ignored(self):
        self.assertEqual(self.see("/network/?hood=x&price=';--&page=abc&city=1 or 1").status_code, 200)

    def test_list_is_paged(self):
        with mock.patch("apps.crm.views.network.PER_PAGE", 1):
            for i in range(3):
                Property.objects.create(agency=self.agency, agent=self.holder, title=str(i), deal="sale", size=80, rooms=1, price=9_000_000_000,
                                        city=self.city, visibility="network", status="active")
            r = self.see("/network/")
        self.assertEqual((len(r.context["cards"]), r.context["total"]), (1, 4))

    def test_copying_the_network_is_stopped(self):
        c = login(OUTSIDE2)
        with mock.patch("apps.crm.views.network.VIEWS_PER_MINUTE", 2):
            codes = [c.get(f"/network/{self.p.pk}/").status_code for _ in range(4)]
        self.assertEqual(codes, [200, 200, 429, 429])

    # permissions

    def set_network(self, level):
        access.save_role_levels(self.other, Member.AGENT, {"network": level})

    def test_permission_table_closes_the_section(self):
        self.set_network("none")
        self.assertEqual(self.see().status_code, 403)
        self.assertEqual(self.see(f"/network/{self.p.pk}/").status_code, 403)
        self.assertNotIn('href="/network/"', self.see("/files/").content.decode())

    def test_view_only_member_cannot_ask(self):
        self.set_network("view")
        self.assertEqual(self.see(f"/network/{self.p.pk}/").status_code, 200)
        self.ask()
        self.assertFalse(NetworkRequest.objects.exists())

    def test_pages_need_sign_in_and_posts_need_post(self):
        self.assertEqual(Client().get("/network/").status_code, 302)
        c = login(OUTSIDE2)
        for url in (f"/network/{self.p.pk}/request/", "/network/leave/", "/network/requests/1/answer/", "/network/requests/1/cancel/"):
            self.assertEqual(c.get(url).status_code, 405, url)

    def test_forms_need_the_csrf_token(self):
        c = Client(enforce_csrf_checks=True)
        c.cookies = login(OUTSIDE2).cookies
        self.assertEqual(c.post(f"/network/{self.p.pk}/request/", {"demand": self.d.pk}).status_code, 403)

    # requests

    def test_request_reaches_the_holder_without_the_client(self):
        req = self.asked()
        self.assertEqual((req.holder_agency, req.requester_agency, req.requester), (self.agency, self.other, self.colleague))
        note = Notification.objects.get(agency=self.agency, member=self.holder, url="/network/requests/")
        self.assertIn("کاوه البرزی", note.text)
        self.assertNotIn("مشتری", note.text)
        page = self.see("/network/requests/", AGENT).content.decode()
        self.assertIn("کاوه البرزی", page)
        for word in ("مشتری البرز", self.buyer.mobile, OUTSIDE2):
            self.assertNotIn(word, page)

    def test_demand_of_a_colleague_or_another_agency_cannot_be_used(self):
        mine = Demand.objects.filter(agency=self.agency, deal="sale").first()
        self.assertEqual(self.ask(demand=mine).status_code, 404)
        self.assertFalse(NetworkRequest.objects.exists())

    def test_own_agency_cannot_ask(self):
        d = Demand.objects.filter(agency=self.agency, agent=self.holder, deal="sale", status="active").first()
        self.ask(AGENT, d)
        self.assertFalse(NetworkRequest.objects.exists())

    def test_deal_must_be_the_same(self):
        Demand.objects.filter(pk=self.d.pk).update(deal="rent")
        self.ask()
        self.assertFalse(NetworkRequest.objects.exists())

    def test_asking_twice_makes_one_request_and_one_notice(self):
        self.ask()
        self.ask()
        self.assertEqual(NetworkRequest.objects.count(), 1)
        self.assertEqual(Notification.objects.filter(member=self.holder, url="/network/requests/").count(), 1)

    def test_requests_are_capped_per_day(self):
        with mock.patch.object(network, "REQUESTS_PER_DAY", 0):
            self.ask()
        self.assertFalse(NetworkRequest.objects.exists())

    def test_canceled_request_can_be_sent_again(self):
        req = self.asked()
        login(OUTSIDE2).post(f"/network/requests/{req.pk}/cancel/")
        req.refresh_from_db()
        self.assertEqual(req.status, "canceled")
        self.ask()
        req.refresh_from_db()
        self.assertEqual(req.status, "pending")

    def test_only_the_holder_side_answers(self):
        req = self.asked()
        for mobile in (OUTSIDE2, OUTSIDE, AGENT2):
            login(mobile).post(f"/network/requests/{req.pk}/answer/", {"accept": "1"})
        req.refresh_from_db()
        self.assertEqual((req.status, req.case), ("pending", None))

    def test_only_the_requester_side_cancels(self):
        req = self.asked()
        login(AGENT).post(f"/network/requests/{req.pk}/cancel/")
        req.refresh_from_db()
        self.assertEqual(req.status, "pending")

    def test_acceptance_opens_a_case_for_the_holder_without_the_client(self):
        req = self.accept()
        case = req.case
        self.assertEqual((req.status, case.agency, case.agent, case.property), ("accepted", self.agency, self.holder, self.p))
        self.assertEqual(req.commission, "پنجاه پنجاه")
        stand_in = case.demand
        self.assertNotEqual(stand_in.pk, self.d.pk)
        self.assertEqual((stand_in.agency, stand_in.status, stand_in.source), (self.agency, "inactive", "network"))
        self.assertEqual(stand_in.contact.mobile, OUTSIDE2)
        self.assertFalse(Contact.objects.filter(agency=self.agency, mobile=self.buyer.mobile).exists())
        page = self.see(f"/cases/{case.pk}/", AGENT).content.decode()
        self.assertNotIn(self.buyer.name, page)
        self.assertNotIn(self.buyer.mobile, page)

    def test_case_stays_closed_to_the_other_agency(self):
        req = self.accept()
        self.assertEqual(self.see(f"/cases/{req.case_id}/").status_code, 404)

    def test_mobiles_are_shown_only_after_acceptance(self):
        self.asked()
        self.assertNotIn(self.holder.mobile, self.see("/network/requests/").content.decode())
        NetworkRequest.objects.update(status="pending")
        req = NetworkRequest.objects.get()
        login(AGENT).post(f"/network/requests/{req.pk}/answer/", {"accept": "1"})
        fa_mobile = F.fa(self.holder.mobile)
        page = self.see("/network/requests/").content.decode()
        self.assertIn(fa_mobile, page)
        self.assertNotIn(self.owner.mobile, page)
        self.assertIn(F.fa(OUTSIDE2), self.see("/network/requests/", AGENT).content.decode())

    def test_answering_twice_opens_one_case(self):
        req = self.accept()
        login(AGENT).post(f"/network/requests/{req.pk}/answer/", {"accept": "1"})
        self.assertEqual(Case.objects.filter(property=self.p).count(), 1)

    def test_file_taken_out_cannot_be_accepted(self):
        req = self.asked()
        Property.objects.filter(pk=self.p.pk).update(visibility="agency")
        login(AGENT).post(f"/network/requests/{req.pk}/answer/", {"accept": "1"})
        req.refresh_from_db()
        self.assertEqual(req.status, "pending")
        self.assertFalse(Case.objects.filter(property=self.p).exists())

    def test_stand_in_demand_is_matched_nowhere(self):
        req = self.accept()
        Property.objects.filter(pk=self.p.pk).update(visibility="network")
        self.assertEqual(req.case.demand.status, "inactive")
        self.assertNotIn(req.case.demand, Demand.objects.filter(status="active"))

    def test_database_refuses_a_request_inside_one_agency(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            NetworkRequest.objects.create(property=self.p, demand=self.d, holder_agency=self.agency, requester_agency=self.agency, requester=self.holder)

    # matches

    def test_matching_file_tells_the_consultant_of_the_other_agency_once(self):
        self.assertEqual(network.on_property_change(self.p), 1)
        self.assertEqual(network.on_property_change(self.p), 0)
        note = Notification.objects.get(agency=self.other, member=self.colleague)
        self.assertEqual(note.url, f"/network/{self.p.pk}/?demand={self.d.pk}")
        self.assertIn("مشتری البرز", note.text)
        self.assertFalse(Notification.objects.filter(agency=self.agency, text__contains="مشتری البرز").exists())

    def test_new_demand_hears_about_a_file_already_in_the_network(self):
        self.assertEqual(network.on_demand_change(self.d), 1)
        self.assertTrue(NetworkMatch.objects.filter(property=self.p, demand=self.d).exists())

    def test_own_agency_is_not_told(self):
        Demand.objects.filter(pk=self.d.pk).update(agency=self.agency, agent=self.holder)
        self.assertEqual(network.on_property_change(self.p), 0)

    def test_agency_outside_is_not_told(self):
        NetworkMembership.objects.filter(agency=self.other).delete()
        self.assertEqual(network.on_property_change(self.p), 0)
        self.assertEqual(network.on_demand_change(self.d), 0)

    def test_weak_match_is_not_told(self):
        Demand.objects.filter(pk=self.d.pk).update(budget_max=1_000_000_000, budget_min=0, size_min=300, size_max=400)
        self.d.neighborhoods.clear()
        self.assertEqual(network.on_property_change(self.p), 0)

    def test_consultant_without_the_section_is_not_told(self):
        self.set_network("none")
        self.assertEqual(network.on_property_change(self.p), 0)

    def test_failed_news_does_not_stop_a_save(self):
        with mock.patch.object(network, "matching", side_effect=RuntimeError):
            self.assertEqual(network.safely(lambda _: 1 / 0, self.p), 0)


class MobileNavTests(CRMTestCase):
    def sections(self, mobile):
        r = login(mobile).get("/")
        html = r.content.decode()
        sheet = html[html.index('id="dlg-more"'):html.index('id="dlg-search"')]
        return r, sheet

    def test_every_section_of_the_side_menu_is_reachable_on_a_phone(self):
        r, sheet = self.sections(MANAGER)
        self.assertGreater(len(r.context["nav"]), 8)
        for n in r.context["nav"]:
            self.assertIn(f'href="{n["href"]}"', sheet, n["key"])

    def test_phone_menu_follows_the_permission_table(self):
        access.save_role_levels(self.agency, Member.AGENT, {"cases": "none", "network": "none"})
        _, sheet = self.sections(AGENT)
        self.assertNotIn('href="/cases/"', sheet)
        self.assertNotIn('href="/network/"', sheet)
        self.assertIn('href="/files/"', sheet)

    def test_more_shows_there_is_something_new_inside(self):
        access.save_role_levels(self.agency, Member.AGENT, {})
        Agency.objects.get(pk=self.agency.pk)
        r, _ = self.sections(MANAGER)
        more = next(n for n in r.context["mnav"] if n["key"] == "more")
        hidden = sum(n["badge"] for n in r.context["nav"] if n["key"] not in ("home", "leads", "quick", "files", "more"))
        self.assertEqual(more["badge"], hidden)


class PhotoTests(TestCase):
    def picture(self):
        from io import BytesIO
        from PIL import Image
        exif = Image.Exif()
        exif[0x010F] = "secret-camera"
        out = BytesIO()
        Image.new("RGB", (60, 40), (10, 120, 200)).save(out, "JPEG", exif=exif)
        return out.getvalue()

    def test_metadata_is_dropped(self):
        raw = self.picture()
        self.assertIn(b"secret-camera", raw)
        self.assertNotIn(b"secret-camera", photos.to_jpeg(raw))

    def test_upload_gets_a_name_nobody_can_guess(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        a = photos.from_upload(SimpleUploadedFile("owner-home.jpg", self.picture()))
        self.assertNotIn("owner", a.name)
        self.assertRegex(a.name, r"^[0-9a-f]{32}\.jpg$")

    def test_stored_photos_are_cleaned_once_and_the_old_file_goes(self):
        import tempfile
        from django.contrib.auth import get_user_model as users
        from django.core.files.base import ContentFile
        agency = Agency.objects.create(name="آژانس")
        agent = Member.objects.create(agency=agency, user=users().objects.create(username="u1"), name="م", mobile="09350000009", role=Member.AGENT)
        p = Property.objects.create(agency=agency, agent=agent, title="x", deal="sale", size=80, rooms=1)
        with tempfile.TemporaryDirectory() as tmp, override_settings(MEDIA_ROOT=tmp):
            row = PropertyPhoto.objects.create(property=p, image=ContentFile(self.picture(), name="owner-home.jpg"))
            old = row.image.path
            call_command("clean_photos", verbosity=0, stdout=io.StringIO())
            row.refresh_from_db()
            self.assertNotIn("owner", row.image.name)
            self.assertNotIn(b"secret-camera", open(row.image.path, "rb").read())
            self.assertFalse(Path(old).exists())

    def test_what_is_not_an_image_is_refused(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.assertIsNone(photos.from_upload(SimpleUploadedFile("x.jpg", b"<?php echo 1; ?>")))

    def property_with_photos(self, n):
        from django.contrib.auth import get_user_model as users
        agency = Agency.objects.create(name="آژانس")
        agent = Member.objects.create(agency=agency, user=users().objects.create(username="u2"), name="م", mobile="09350000008", role=Member.AGENT)
        p = Property.objects.create(agency=agency, agent=agent, title="x", deal="sale", size=80, rooms=1)
        return p, [PropertyPhoto.objects.create(property=p, image=f"photos/{i}.jpg", order=i) for i in range(n)]

    def test_cover_goes_first_and_the_rest_keep_their_order(self):
        p, (a, b, c, d) = self.property_with_photos(4)
        photos.make_cover(p, c)
        self.assertEqual(list(p.photos.all()), [c, a, b, d])
        self.assertEqual([ph.order for ph in p.photos.all()], [0, 1, 2, 3])

    def test_cover_of_another_property_is_ignored(self):
        p, (a, b) = self.property_with_photos(2)
        other = Property.objects.create(agency=p.agency, agent=p.agent, title="y", deal="sale", size=60, rooms=1)
        photos.make_cover(other, b)
        self.assertEqual(list(p.photos.all()), [a, b])

    def test_cover_key_points_at_a_saved_ad_or_new_photo(self):
        p, (a, b) = self.property_with_photos(2)
        saved = p.photos.all()
        self.assertEqual(photos.cover_from_key(f"old:{b.pk}", saved, {}, {}), b)
        self.assertEqual(photos.cover_from_key("ad:https://s100.divarcdn.com/1.webp", saved, {"https://s100.divarcdn.com/1.webp": a}, {}), a)
        self.assertEqual(photos.cover_from_key("new:1", saved, {}, {1: b}), b)
        for key in ("", "old:abc", "new:9", "ad:https://evil.test/x.jpg", "old:999999"):
            self.assertIsNone(photos.cover_from_key(key, saved, {}, {}), key)


@override_settings(SECRETS_KEY="test-secrets-key")
class FilesMapTests(CRMTestCase):
    def setUp(self):
        cache.clear()
        cfg = NeshanConfig(pk=1)
        cfg.service_key, cfg.map_key = SERVICE_KEY, MAP_KEY
        cfg.save()
        self.reply = {"items": [{"location": {"latitude": 35.75, "longitude": 51.41}}]}

    def neshan(self):
        return mock.patch("apps.integrations.neshan.requests.get",
                          return_value=mock.Mock(status_code=200, json=lambda: self.reply))

    def pins(self, mobile):
        with self.neshan() as get:
            r = login(mobile).get("/files/?view=map")
        self.get = get
        return r.context["pins"], r

    def test_schematic_map_stays_without_a_key(self):
        NeshanConfig.objects.all().delete()
        page = login(MANAGER).get("/files/?view=map").content.decode()
        self.assertIn('id="fmap"', page)
        self.assertNotIn("static.neshan.org", page)

    def test_file_page_shows_a_pin_only_to_those_who_may_see_the_address(self):
        p = Property.objects.filter(agency=self.agency, visibility="agency").exclude(agent__mobile=AGENT).first()
        p.lat, p.lng = 35.7571234, 51.4101234
        p.save()
        with self.neshan():
            mine = login(MANAGER).get(f"/files/{p.pk}/").context["spot"]
            theirs = login(AGENT).get(f"/files/{p.pk}/").context["spot"]
        self.assertEqual((mine["lat"], mine["exact"]), (35.757123, True))
        self.assertEqual((theirs["lat"], theirs["exact"]), (35.757, False))

    def test_file_page_works_without_a_map_key(self):
        NeshanConfig.objects.all().delete()
        p = Property.objects.filter(agency=self.agency).first()
        r = login(MANAGER).get(f"/files/{p.pk}/")
        self.assertIsNone(r.context["spot"])
        self.assertNotIn("static.neshan.org", r.content.decode())

    def test_private_fields_stay_off_the_page_for_those_who_may_not_see_them(self):
        p = Property.objects.filter(agency=self.agency, visibility="agency").exclude(agent__mobile=AGENT).first()
        p.address = "نشانی محرمانه تست"
        p.note = "یادداشت محرمانه تست"
        p.save()
        with self.neshan():
            page = login(AGENT).get(f"/files/{p.pk}/").content.decode()
        self.assertNotIn("نشانی محرمانه تست", page)
        self.assertNotIn("یادداشت محرمانه تست", page)
        self.assertNotIn(p.owner.mobile, page)

    def test_key_is_sent_only_on_the_map_view(self):
        self.assertNotIn(MAP_KEY, login(MANAGER).get("/files/?view=table").content.decode())

    def test_pin_shows_type_and_price_and_links_to_the_file(self):
        p = Property.objects.filter(agency=self.agency, deal="sale", price__isnull=False).first()
        p.lat, p.lng = 35.7571234, 51.4101234
        p.save()
        pins, r = self.pins(MANAGER)
        pin = next(x for x in pins if x["url"] == f"/files/{p.pk}/")
        self.assertEqual((pin["lat"], pin["approx"]), (35.757123, False))
        self.assertIn("آپارتمان", pin["label"])
        self.assertIn("میلیارد", pin["label"])
        self.assertFalse({"address", "owner", "mobile", "floor_price", "note"} & set(pin))
        self.assertNotIn(p.address, json.dumps(pins, ensure_ascii=False))
        self.assertNotIn(p.owner.mobile, r.content.decode())

    def test_exact_point_is_rounded_for_those_who_may_not_see_the_address(self):
        p = Property.objects.filter(agency=self.agency, visibility="agency").exclude(agent__mobile=AGENT).first()
        p.lat, p.lng = 35.7571234, 51.4101234
        p.save()
        pins, _ = self.pins(AGENT)
        pin = next(x for x in pins if x["url"] == f"/files/{p.pk}/")
        self.assertEqual((pin["lat"], pin["lng"], pin["approx"]), (35.757, 51.41, True))

    def test_file_without_a_point_sits_near_its_neighborhood_and_the_centre_is_kept(self):
        pins, _ = self.pins(MANAGER)
        self.assertTrue(pins and all(x["approx"] for x in pins))
        self.assertLessEqual(self.get.call_count, 12)
        self.assertTrue(Neighborhood.objects.exclude(lat=None).exists())
        first = self.get.call_count
        self.pins(MANAGER)
        self.assertLessEqual(self.get.call_count, 12)
        self.assertGreater(first, 0)

    def test_neshan_failure_does_not_break_the_page(self):
        with mock.patch("apps.integrations.neshan.requests.get", return_value=mock.Mock(status_code=500, json=dict)) as get:
            r = login(MANAGER).get("/files/?view=map")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(r.context["pins"], [])
        self.assertGreater(r.context["unplaced"], 0)

    def test_personal_files_of_others_are_not_on_the_map(self):
        p = Property.objects.get(agency=self.agency, visibility="personal")
        pins, _ = self.pins(MANAGER)
        self.assertFalse([x for x in pins if x["url"] == f"/files/{p.pk}/"])


class PipelineTests(CRMTestCase):
    def open_case(self):
        return Case.objects.filter(agency=self.agency, stage="negotiate").first()

    def test_contract_applies_all_effects(self):
        c = self.open_case()
        p = c.property
        Property.objects.filter(pk=p.pk).update(ad_status="published")
        other = Case.objects.create(agency=self.agency, demand=Demand.objects.exclude(pk=c.demand_id).first(), property=p, agent=c.agent)
        r = login(MANAGER).post(f"/cases/{c.pk}/contract/", {
            "type": "sale", "code": "1405-0612-99", "amount": "13800000000", "pct": "0.5",
            "share_member": [c.agent_id], "share_pct": ["100"]})
        self.assertEqual(r.status_code, 302)
        c.refresh_from_db(), p.refresh_from_db(), other.refresh_from_db()
        k = Contract.objects.get(case=c)
        self.assertEqual(k.commission, 138_000_000)  # 0.5% of 13.8B from each side
        self.assertEqual(c.stage, "contract")
        self.assertEqual(p.status, "sold")
        self.assertEqual(p.ad_status, "inactive")
        self.assertEqual(c.demand.status, "done")
        self.assertEqual(other.stage, "closed")
        self.assertEqual(other.close_reason, "معامله با متقاضی دیگر")

    def test_contract_rejects_bad_split(self):
        c = self.open_case()
        login(MANAGER).post(f"/cases/{c.pk}/contract/", {"type": "sale", "code": "1405-0612-99", "amount": "1000000000",
                                                         "pct": "0.5", "share_member": [c.agent_id], "share_pct": ["60"]})
        self.assertFalse(Contract.objects.filter(case=c).exists())

    def test_rent_commission(self):
        _, side, total = pipeline.commission("rent", 2_700_000_000, 46_000_000, 25)
        self.assertEqual(side, round((46_000_000 + 2_700_000_000 * 0.03) * 0.25))
        self.assertEqual(total, side * 2)

    def test_close_cancels_planned_and_offers_alternatives(self):
        c = Case.objects.filter(agency=self.agency, stage="visit").first()
        r = login(MANAGER).post(f"/cases/{c.pk}/close/", {"outcome": "عدم توافق", "reason": "اختلاف قیمت"})
        c.refresh_from_db()
        self.assertEqual(c.stage, "closed")
        self.assertFalse(c.activities.filter(status="planned").exists())
        self.assertIn(r["Location"], (f"/cases/{c.pk}/alternatives/", "/"))

    def test_stage_move_and_contract_lock(self):
        c = Case.objects.filter(agency=self.agency, stage="new").first()
        js = login(MANAGER).post(f"/cases/{c.pk}/move/", {"stage": "follow"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()
        self.assertEqual(js["prev"], "new")
        k = Case.objects.filter(agency=self.agency, stage="contract").first()
        r = login(MANAGER).post(f"/cases/{k.pk}/move/", {"stage": "follow"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(r.status_code, 400)

    def test_delete_stage_moves_cases_back(self):
        st = PipelineStage.objects.get(agency=self.agency, key="visit")
        n = Case.objects.filter(agency=self.agency, stage="visit").count()
        login(MANAGER).post("/settings/pipeline/", {"action": "delete", "id": st.pk})
        self.assertEqual(Case.objects.filter(agency=self.agency, stage="follow").count() >= n, True)
        self.assertFalse(Case.objects.filter(agency=self.agency, stage="visit").exists())

    def test_activity_visit_advances_stage(self):
        c = Case.objects.filter(agency=self.agency, stage="new").first()
        login(MANAGER).post("/activities/new/", {"case": c.pk, "type": "visit", "date": timezone.localdate().isoformat(),
                                                 "hour": "16", "minute": "30", "status": "planned"})
        c.refresh_from_db()
        self.assertEqual(c.stage, "visit")
        self.assertTrue(c.activities.filter(type="visit", status="planned").exists())


class LeadAndAdTests(CRMTestCase):
    def test_lead_to_case(self):
        lead = Lead.objects.filter(agency=self.agency, property__isnull=False, status="open").first()
        login(MANAGER).post(f"/leads/{lead.pk}/case/")
        lead.refresh_from_db()
        self.assertEqual(lead.status, "converted")
        self.assertTrue(Case.objects.filter(demand=lead.demand, property=lead.property).exists())

    def test_closing_status_deactivates_ad(self):
        p = Property.objects.filter(agency=self.agency, ad_status="published").first()
        login(MANAGER).post(f"/files/{p.pk}/status/", {"status": "reserved"})
        p.refresh_from_db()
        self.assertEqual(p.ad_status, "inactive")

    def test_delete_ad_archives_file(self):
        p = Property.objects.filter(agency=self.agency, ad_status="published").first()
        login(MANAGER).post(f"/files/{p.pk}/delete-ad/")
        p.refresh_from_db()
        self.assertEqual((p.status, p.ad_status), ("archived", "none"))

    def test_publish_creates_draft_and_continues_in_vumelk_panel(self):
        p = Property.objects.filter(agency=self.agency, ad_status="none").first()
        c = login(MANAGER)
        r = c.post(f"/files/{p.pk}/publish/")
        p.refresh_from_db()
        self.assertEqual(p.ad_status, "draft")
        self.assertTrue(p.ad_id)
        self.assertEqual(p.ad_request_key, "")
        self.assertTrue(r["Location"].startswith(f"/integrations/vumelk/mock/complete/{p.ad_id}?t="))
        self.assertEqual(c.get(r["Location"]).status_code, 200)
        # Pays in the (simulated) Vumelk panel and comes back to the file.
        token = r["Location"].split("?t=")[1]
        back = c.post(f"/integrations/vumelk/mock/complete/{p.ad_id}", {"t": token})
        self.assertEqual(back["Location"], f"/files/{p.pk}/?tab=ad")
        p.refresh_from_db()
        self.assertEqual(p.ad_status, "pending")
        # The panel can be reopened only while the ad is a draft.
        self.assertEqual(c.post(f"/files/{p.pk}/complete-ad/")["Location"], f"/files/{p.pk}/?tab=ad")

    def test_mock_panel_needs_a_valid_ticket(self):
        p = Property.objects.filter(agency=self.agency, ad_status="none").first()
        login(MANAGER).post(f"/files/{p.pk}/publish/")
        p.refresh_from_db()
        r = Client().post(f"/integrations/vumelk/mock/complete/{p.ad_id}", {"t": "forged"})
        self.assertEqual(r.status_code, 403)
        p.refresh_from_db()
        self.assertEqual(p.ad_status, "draft")

    def test_rejected_ad_is_resubmitted_without_payment(self):
        p = Property.objects.filter(agency=self.agency, ad_status="published").first()
        p.ad_status, p.reject_reason = "rejected", "عکس نامناسب"
        p.save()
        r = login(MANAGER).post(f"/files/{p.pk}/publish/")
        p.refresh_from_db()
        self.assertEqual(p.ad_status, "pending")
        self.assertEqual(r["Location"], f"/files/{p.pk}/?tab=ad")

    def sign(self, body, ts=None):
        ts = str(ts or int(time.time()))
        return {"HTTP_X_VUMELK_TIMESTAMP": ts,
                "HTTP_X_VUMELK_SIGNATURE": "sha256=" + hmac.new(b"s3cret", ts.encode() + b"." + body, hashlib.sha256).hexdigest()}

    def hook(self, event, data, event_id=None):
        body = json.dumps({"id": event_id or f"evt-{event}-{time.time_ns()}", "event": event, "agencyId": "demo-parseh",
                           "occurredAt": timezone.now().isoformat(), "source": "site", "data": data}).encode()
        return Client().post("/integrations/vumelk/webhook/", body, content_type="application/json", **self.sign(body))

    def test_webhook_signature_and_replay(self):
        body = json.dumps({"id": "evt-1", "event": "lead.created", "agencyId": "demo-parseh", "data": {}}).encode()

        def post(**headers):
            return Client().post("/integrations/vumelk/webhook/", body, content_type="application/json", **headers)
        self.assertEqual(post(HTTP_X_VUMELK_TIMESTAMP=str(int(time.time())), HTTP_X_VUMELK_SIGNATURE="sha256=00").status_code, 403)
        self.assertEqual(post(**self.sign(body, ts=int(time.time()) - 3600)).status_code, 403)

    def test_webhook_lead_is_applied_once(self):
        p = Property.objects.filter(agency=self.agency, ad_status="published").first()
        data = {"id": 77, "name": "تست", "mobile": "09120000077", "channel": "chat", "adId": p.ad_id, "message": "سلام"}
        self.assertEqual(self.hook("lead.created", data, "evt-77").status_code, 200)
        self.assertTrue(self.hook("lead.created", data, "evt-77").json().get("duplicate"))
        lead = Lead.objects.get(external_id="vm-77")
        self.assertEqual((lead.channel, lead.property, lead.assignee), ("چت", p, p.agent))

    def site_ad(self):
        nb = Neighborhood.objects.get(name="ونک")
        nb.vumelk_id = 31
        nb.save()
        agent = self.member(AGENT)
        agent.user.vumelk_user_id = "1532"
        agent.user.save()
        self.hook("ad.created", {**SITE_AD, "id": 9001, "userId": 1532, "zoneId": 31, "status": "published", "version": 1})
        return Ad.objects.get(agency=self.agency, vumelk_id="9001"), agent, nb

    def test_webhook_ad_created_from_site_waits_in_ads_list(self):
        ad, agent, nb = self.site_ad()
        self.assertFalse(Property.objects.filter(ad_id="9001").exists())
        self.assertEqual((ad.agent, ad.neighborhood, ad.deal, ad.size, ad.rooms, ad.status), (agent, nb, "rent", 111, 2, "published"))
        self.assertEqual((ad.deposit, ad.rent, ad.place), (10000000000, 20000000, "ستارخان"))
        self.assertIn(ad.title, login(AGENT).get("/ads/").content.decode())
        self.assertNotIn(ad.title, login(AGENT2).get("/ads/").content.decode())

    def test_ad_registered_as_file_takes_only_the_missing_fields(self):
        ad, agent, nb = self.site_ad()
        self.hook("visit_request.created", {"id": 801, "adId": 9001, "userId": 1532, "status": "new", "version": 1,
                                            "applicant": {"name": "رضا کریمی", "mobile": "09121112233"},
                                            "visitAt": "2026-11-02T10:30:00+03:30"})
        c = login(AGENT)
        r = c.post(f"/ads/{ad.pk}/to-file/", {"owner_mode": "new", "oname": "مالک تست", "omob": "09120001122",
                                               "address": "ونک، خیابان ملاصدرا، پلاک ۱۲، واحد ۴", "status": "active"})
        p = Property.objects.get(ad_id="9001")
        self.assertEqual(r["Location"], f"/files/{p.pk}/")
        self.assertEqual((p.owner.mobile, p.agent, p.neighborhood, p.deal, p.deposit, p.estate_type, p.ad_status),
                         ("09120001122", agent, nb, "rent", 10000000000, 2, "published"))
        ad.refresh_from_db()
        self.assertEqual(ad.property, p)
        v = VisitRequest.objects.get(vumelk_id="801")
        self.assertEqual((v.lead.property, v.activity.property), (p, p))
        # A second registration of the same ad goes to the existing file.
        self.assertEqual(c.post(f"/ads/{ad.pk}/to-file/", {})["Location"], f"/files/{p.pk}/")

    def test_ad_to_file_validates(self):
        ad, _, _ = self.site_ad()
        login(AGENT).post(f"/ads/{ad.pk}/to-file/", {"owner_mode": "new", "oname": "", "omob": "12", "address": "کوتاه"})
        self.assertFalse(Property.objects.filter(ad_id="9001").exists())

    def test_visit_request_goes_to_the_ad_consultant_and_calendar(self):
        p = Property.objects.filter(agency=self.agency, ad_status="published").exclude(agent__mobile=AGENT).first()
        self.hook("visit_request.created", {"id": 802, "adId": p.ad_id, "status": "new", "version": 1,
                                            "applicant": {"name": "مینا صالحی", "mobile": "09125554433"},
                                            "visitAt": "2026-11-03T16:00:00+03:30", "description": "عصر بهتر است"})
        v = VisitRequest.objects.get(vumelk_id="802")
        self.assertEqual((v.agent, v.property, v.activity.agent, v.activity.type), (p.agent, p, p.agent, "visit"))
        self.assertEqual(v.activity.at.isoformat(), "2026-11-03T12:30:00+00:00")
        self.assertEqual((v.lead.channel, v.lead.property, v.lead.assignee), ("درخواست بازدید", p, p.agent))
        # The applicant cancels on the site: the calendar event is canceled too.
        self.hook("visit_request.updated", {"id": 802, "adId": p.ad_id, "status": "canceled", "version": 2,
                                            "applicant": {"name": "مینا صالحی", "mobile": "09125554433"},
                                            "visitAt": "2026-11-03T16:00:00+03:30"})
        v.refresh_from_db()
        self.assertEqual((v.status, v.activity.status), ("canceled", "canceled"))

    def test_visit_reply_reschedules(self):
        p = Property.objects.filter(agency=self.agency, ad_status="published", agent__mobile=AGENT).first()
        self.hook("visit_request.created", {"id": 803, "adId": p.ad_id, "status": "new", "version": 1,
                                            "applicant": {"name": "کاوه نادری", "mobile": "09351237788"},
                                            "visitAt": "2026-11-04T11:00:00+03:30"})
        v = VisitRequest.objects.get(vumelk_id="803")
        login(AGENT).post(f"/ads/visits/{v.pk}/reply/", {"status": "rescheduled", "text": "ساعت ۱۷ بهتر است",
                                                          "date": "2026-11-04", "hour": "17", "minute": "00"})
        v.refresh_from_db()
        self.assertEqual((v.status, v.reply_text, v.lead.answered), ("rescheduled", "ساعت ۱۷ بهتر است", True))
        self.assertEqual(v.activity.at, v.visit_at)
        self.assertEqual(timezone.localtime(v.visit_at).hour, 17)
        # Another consultant cannot answer it.
        self.assertEqual(login(AGENT2).post(f"/ads/visits/{v.pk}/reply/", {"status": "done"}).status_code, 404)

    def test_member_events(self):
        self.hook("member.attached", {"userId": 77, "mobile": "09120007777", "name": "مشاور تازه", "role": "consultant"})
        m = Member.objects.get(agency=self.agency, mobile="09120007777")
        self.assertEqual((m.role, m.active, m.pending), ("agent", True, True))
        self.hook("member.detached", {"mobile": "09120007777"})
        m.refresh_from_db()
        self.assertFalse(m.active)

    def test_webhook_newer_version_updates_file_older_is_ignored(self):
        p = Property.objects.filter(agency=self.agency, ad_status="published", deal="sale").first()
        p.ad_version = 5
        p.save()
        old_title = p.title
        sale = {**SITE_AD, "id": p.ad_id, "contractTypeId": 2, "totalPrice": 9_000_000_000, "status": "published"}
        self.hook("ad.updated", {**sale, "title": "کهنه", "version": 4})
        p.refresh_from_db()
        self.assertEqual(p.title, old_title)
        self.hook("ad.updated", {**sale, "title": "تازه", "version": 6})
        p.refresh_from_db()
        self.assertEqual((p.title, p.price, p.ad_version), ("تازه", 9_000_000_000, 6))
        self.assertTrue(p.price_history.filter(value=9_000_000_000).exists())

    def test_webhook_status_changes(self):
        p = Property.objects.filter(agency=self.agency, ad_status="none").first()
        login(MANAGER).post(f"/files/{p.pk}/publish/")
        p.refresh_from_db()
        self.hook("ad.status_changed", {"id": p.ad_id, "status": "pending", "version": 2})
        self.hook("ad.status_changed", {"id": p.ad_id, "status": "rejected", "rejectReason": "قیمت نامعتبر", "version": 3})
        p.refresh_from_db()
        self.assertEqual((p.ad_status, p.reject_reason, p.ad_version), ("rejected", "قیمت نامعتبر", 3))
        self.hook("ad.deleted", {"id": p.ad_id})
        p.refresh_from_db()
        self.assertEqual((p.ad_status, p.status, p.ad_id), ("none", "archived", None))

    def test_unhandled_events_are_stored(self):
        r = self.hook("user.logout", {"userId": 1532}, "evt-501")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(WebhookEvent.objects.get(event_id="evt-501").processed)


# One ad exactly as /estate/ads/listAll returned it on vumelk.net, plus the
# fields the integration resource adds.
SITE_AD = {
    "id": 617, "title": "erfan", "areaId": 2, "areaName": "منطقه 2", "zoneId": 23, "zoneName": "ستارخان",
    "estateTypeId": 2, "estateTypeName": "ویلایی", "bedCount": 2, "floor": 0, "depositPrice": 10000000000,
    "rentalPrice": 20000000, "estateAdsPriceTypeId": 4, "createYear": 1398, "earthArea": 111, "contractTypeId": 1,
    "contractTypeName": "اجاره", "usageTypeId": 2, "usageTypeName": "تجاری", "pricePerMeter": 0, "totalPrice": 0,
    "latLong": "35.722044133570705,51.3538474607498",
    "description": "", "facilities": ["پارکینگ"], "views": 12, "calls": 1,
}
LIVE = {"MODE": "live", "API_TOKEN": "tok", "API_BASE": "https://vumelk.test/api/api/v1", "CRM_BASE_URL": "https://crm.test"}


@override_settings(VUMELK={**__import__("django.conf").conf.settings.VUMELK, **LIVE})
class LiveClientTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", allow_live=True, verbosity=0)
        cls.prop = Property.objects.filter(deal="sale").select_related("neighborhood__district__city__province").first()

    def ready(self):
        nb = self.prop.neighborhood
        for i, obj in enumerate((nb.district.city.province, nb.district.city, nb.district, nb), start=1):
            obj.vumelk_id = i * 10
            obj.save()
        self.prop.agent.user.vumelk_user_id = "1532"
        self.prop.agent.user.save()
        self.prop.refresh_from_db()

    def reply(self, status, js):
        return mock.Mock(status_code=status, json=lambda: js, text="")

    def test_not_ready_without_a_neighborhood(self):
        self.ready()
        Property.objects.filter(pk=self.prop.pk).update(neighborhood=None)
        self.prop.refresh_from_db()
        with self.assertRaises(NotReady) as e:
            vumelk.LiveClient().create_draft(self.prop, "https://crm.test/files/1/?tab=ad", "k1")
        self.assertIn("محله", str(e.exception))

    def draft_body(self, reply=None):
        js = {"data": {"id": 1258, "status": "draft", "version": 1, **(reply or {})}}
        with mock.patch("apps.integrations.vumelk.requests.request", return_value=self.reply(201, js)) as req:
            res = vumelk.LiveClient().create_draft(self.prop, "https://crm.test/files/1/?tab=ad", "k1")
        return req.call_args.kwargs["json"], res

    def test_neighborhood_new_to_vumelk_goes_by_name_and_its_ids_are_kept(self):
        self.ready()
        nb = self.prop.neighborhood
        Neighborhood.objects.filter(pk=nb.pk).update(vumelk_id=None)
        District.objects.filter(pk=nb.district_id).update(vumelk_id=None)
        self.prop.refresh_from_db()
        body, res = self.draft_body({"zoneId": 777, "areaId": 66})
        self.assertEqual((body["zoneId"], body["zoneName"], body["areaId"], body["areaName"]),
                         (None, self.prop.neighborhood.name, None, self.prop.neighborhood.district.name))
        ads._take(self.prop, res)
        nb.refresh_from_db()
        self.assertEqual((nb.vumelk_id, nb.district.vumelk_id), (777, 66))

    def test_neighborhood_without_a_district_sends_an_empty_area(self):
        self.ready()
        Neighborhood.objects.filter(pk=self.prop.neighborhood_id).update(district=None)
        self.prop.refresh_from_db()
        body, _ = self.draft_body()
        self.assertEqual((body["areaId"], body["areaName"], body["zoneId"]), (None, None, 40))

    def test_id_already_taken_is_not_stolen(self):
        self.ready()
        Neighborhood.objects.filter(pk=self.prop.neighborhood_id).update(vumelk_id=None)
        other = Neighborhood.objects.exclude(pk=self.prop.neighborhood_id).first()
        Neighborhood.objects.filter(pk=other.pk).update(vumelk_id=555)
        self.prop.refresh_from_db()
        ads._take(self.prop, {"zoneId": 555})
        self.assertIsNone(Neighborhood.objects.get(pk=self.prop.neighborhood_id).vumelk_id)


    def test_draft_request_carries_only_public_fields(self):
        self.ready()
        js = {"data": {"id": 1258, "status": "draft", "version": 1, "completePath": "/myDocuments/complete/1258"}}
        with mock.patch("apps.integrations.vumelk.requests.request", return_value=self.reply(201, js)) as req:
            res = vumelk.LiveClient().create_draft(self.prop, "https://crm.test/files/1/?tab=ad", "k1")
        self.assertEqual(res["completePath"], "/myDocuments/complete/1258")
        self.assertEqual(req.call_args.args, ("POST", "https://vumelk.test/api/api/v1/integration/ads"))
        kw = req.call_args.kwargs
        self.assertEqual((kw["headers"]["Idempotency-Key"], kw["headers"]["Authorization"]), ("k1", "Bearer tok"))
        body = kw["json"]
        self.assertEqual((body["status"], body["userId"], body["zoneId"], body["areaId"], body["contractTypeId"]),
                         ("draft", 1532, 40, 30, 2))
        self.assertEqual(body["totalPrice"], self.prop.price)
        for private in ("address", "floorPrice", "note", "priceNote", "owner", "ownerMobile"):
            self.assertNotIn(private, body)
        self.assertNotIn(self.prop.owner.mobile, json.dumps(body))

    def test_conflict_is_reported(self):
        self.ready()
        self.prop.ad_id, self.prop.ad_version, self.prop.ad_status = "1258", 3, "published"
        self.prop.save()
        with mock.patch("apps.integrations.vumelk.requests.request",
                        return_value=self.reply(409, {"data": {"id": 1258, "version": 4}})) as req:
            ads.push_update(self.prop, self.prop.agent)
        self.assertEqual(req.call_args.kwargs["headers"]["If-Match"], "3")
        self.prop.refresh_from_db()
        self.assertTrue(self.prop.sync_error)
        self.assertEqual(self.prop.ad_version, 4)

    def test_sync_asks_only_for_the_agency_and_moves_the_cursor(self):
        page = {"data": [{**SITE_AD, "id": 7001, "status": "published", "version": 1,
                          "updatedAt": "2026-10-20T10:00:00+03:30"}], "meta": {"last_page": 1}}
        def answer(method, url, **kw):
            if url.endswith("/integration/ads"):
                return self.reply(200, page)
            if url.endswith("/members") or url.endswith("/visit-requests"):
                return self.reply(200, {"data": [], "meta": {"last_page": 1}})
            return self.reply(200, {"data": {"id": url.rsplit("/", 1)[1], "status": "pending"}})
        with mock.patch("apps.integrations.vumelk.requests.request", side_effect=answer) as req:
            call_command("sync_vumelk", stdout=io.StringIO())
        params = next(c.kwargs["params"] for c in req.call_args_list if c.args[1].endswith("/integration/ads"))
        self.assertEqual(params["agencyId"], "demo-parseh")
        self.assertNotIn("updatedSince", params)
        ag = Agency.objects.get(vumelk_agency_id="demo-parseh")
        self.assertEqual(ag.vumelk_synced_at.isoformat(), "2026-10-20T06:30:00+00:00")
        self.assertTrue(Ad.objects.filter(agency=ag, vumelk_id="7001").exists())


    def exchange_reply(self, profile):
        def answer(method, url, **kw):
            if url.endswith("/integration/sso/exchange"):
                return self.reply(200, {"data": profile})
            if url.endswith("/integration/sso/ticket"):
                return self.reply(200, {"data": {"url": "https://vumelk.test/sso?ticket=abc"}})
            return self.reply(404, {})
        return mock.patch("apps.integrations.vumelk.requests.request", side_effect=answer)

    def sign_in(self, c, profile, next_path="/"):
        """Goes through the shared sign-in as a browser would; returns the callback response."""
        r = c.get(f"/accounts/login/?next={next_path}")
        state = parse_qs(urlsplit(r["Location"]).query)["state"][0]
        with self.exchange_reply(profile):
            return c.get(f"/accounts/sso/callback/?code=one-time&state={state}")

    def test_sign_in_from_vumelk_needs_no_second_code(self):
        profile = {"userId": 4410, "mobile": "09123334455", "name": "سینا مرادی", "agencyId": "demo-parseh",
                   "role": "consultant", "sid": "sid-1"}
        c = Client()
        r = self.sign_in(c, profile, "/ads/")
        self.assertEqual(r["Location"], "/ads/")
        self.assertEqual(c.get("/ads/").status_code, 200)
        m = Member.objects.get(agency__vumelk_agency_id="demo-parseh", mobile="09123334455")
        self.assertEqual(m.user.vumelk_user_id, "4410")
        # «پنل ویوملک» goes back with a one-time ticket.
        with self.exchange_reply(profile):
            self.assertIn("https://vumelk.test/sso?ticket=abc", c.get("/panel/").content.decode())

    def test_new_consultant_of_a_known_agency_gets_a_membership(self):
        profile = {"userId": 4411, "mobile": "09120004411", "name": "مشاور جدید", "agencyId": "demo-parseh",
                   "role": "consultant"}
        self.sign_in(Client(), profile)
        m = Member.objects.get(agency__vumelk_agency_id="demo-parseh", mobile="09120004411")
        self.assertEqual((m.role, m.pending, m.active), ("agent", False, True))

    def test_callback_rejects_a_foreign_state(self):
        c = Client()
        c.get("/accounts/login/")
        r = c.get("/accounts/sso/callback/?code=x&state=forged")
        self.assertEqual(r["Location"], "/accounts/login/?failed=1")
        # a code with no state at all is not taken either
        self.assertEqual(Client().get("/accounts/sso/callback/?code=x")["Location"], "/accounts/login/?failed=1")
        # the failed page stays put instead of going round again
        self.assertEqual(c.get("/accounts/login/?failed=1").status_code, 200)


    @override_settings(VUMELK={**__import__("django.conf").conf.settings.VUMELK, **LIVE, "AMOUNT_FACTOR": 10})
    def test_amounts_in_rials(self):
        self.ready()
        body = vumelk.public_payload(self.prop)
        self.assertEqual(body["totalPrice"], self.prop.price * 10)
        self.assertEqual(vumelk.ad_to_fields({**SITE_AD, "id": 1})["deposit"], 1_000_000_000)



@override_settings(VUMELK={**__import__("django.conf").conf.settings.VUMELK, **LIVE, "WEBHOOK_SECRET": "s3cret",
                           "SSO_AUTHORIZE_URL": "https://vumelk.test/sso/authorize"})
class SharedSignInTests(TestCase):
    """Signed in on one side means signed in on the other (docs/vumelk-sso.md)."""
    PROFILE = {"userId": 4410, "mobile": "09123334455", "name": "سینا مرادی", "agencyId": "demo-parseh",
               "role": "consultant", "sid": "sid-1", "sessionExpiresAt": "2099-01-01T00:00:00+00:00"}

    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", allow_live=True, verbosity=0)

    def reply(self, status, js):
        return mock.Mock(status_code=status, json=lambda: js, text="")

    def vumelk(self, profile=None, introspect=None, revoke=None):
        """Answers Vumelk would give; introspect and revoke may be an exception to raise."""
        calls = []

        def answer(method, url, **kw):
            calls.append((url, kw.get("json")))
            if url.endswith("/integration/sso/revoke"):
                if isinstance(revoke, Exception):
                    raise revoke
                return self.reply(200, {"data": {"revoked": True}})
            if url.endswith("/integration/sso/exchange"):
                return self.reply(200, {"data": profile or self.PROFILE})
            if url.endswith("/integration/sso/introspect"):
                if isinstance(introspect, Exception):
                    raise introspect
                return self.reply(200, {"data": introspect or {"active": True, "userId": 4410}})
            return self.reply(404, {})
        patch = mock.patch("apps.integrations.vumelk.requests.request", side_effect=answer)
        patch.calls = calls
        return patch

    def sign_in(self, c, profile=None, next_path="/"):
        r = c.get(f"/accounts/login/?next={next_path}")
        q = parse_qs(urlsplit(r["Location"]).query)
        with self.vumelk(profile) as v:
            done = c.get(f"/accounts/sso/callback/?code=one-time&state={q['state'][0]}")
        return r, q, done, v

    def test_login_goes_to_vumelk_with_state_and_pkce(self):
        c = Client()
        r, q, done, v = self.sign_in(c, next_path="/files/")
        self.assertTrue(r["Location"].startswith("https://vumelk.test/sso/authorize?"))
        self.assertEqual((q["client_id"][0], q["redirect_uri"][0], q["code_challenge_method"][0]),
                         ("crm", "https://crm.test/accounts/sso/callback/", "S256"))
        self.assertEqual(done["Location"], "/files/")

    def test_code_is_exchanged_with_the_verifier_and_the_session_is_kept(self):
        c = Client()
        r = c.get("/accounts/login/")
        q = parse_qs(urlsplit(r["Location"]).query)
        patch = self.vumelk()
        with patch as req:
            c.get(f"/accounts/sso/callback/?code=one-time&state={q['state'][0]}")
        body = req.call_args.kwargs["json"]
        digest = base64.urlsafe_b64encode(hashlib.sha256(body["codeVerifier"].encode()).digest()).rstrip(b"=").decode()
        self.assertEqual((body["code"], digest, body["redirectUri"]),
                         ("one-time", q["code_challenge"][0], "https://crm.test/accounts/sso/callback/"))
        self.assertEqual(c.session["vm_sid"], "sid-1")
        self.assertEqual(DeviceSession.objects.get(session_key=c.session.session_key).vumelk_sid, "sid-1")
        self.assertEqual(c.session.get_expiry_date().year, 2099)

    def test_the_same_code_flow_cannot_be_replayed(self):
        c = Client()
        r = c.get("/accounts/login/")
        state = parse_qs(urlsplit(r["Location"]).query)["state"][0]
        with self.vumelk():
            c.get(f"/accounts/sso/callback/?code=one-time&state={state}")
            again = Client().get(f"/accounts/sso/callback/?code=one-time&state={state}")
        self.assertEqual(again["Location"], "/accounts/login/?failed=1")

    def test_vumelk_saying_no_shows_the_page_instead_of_looping(self):
        c = Client()
        c.get("/accounts/login/")
        self.assertEqual(c.get("/accounts/sso/callback/?error=access_denied&state=x")["Location"], "/accounts/login/?failed=1")
        page = c.get("/accounts/login/?failed=1")
        self.assertEqual(page.status_code, 200)
        self.assertIn("تلاش دوباره با حساب ویوملک", page.content.decode())

    def test_open_shared_session_is_checked_now_and_then(self):
        c = Client()
        self.sign_in(c)
        with self.vumelk() as req:
            self.assertEqual(c.get("/").status_code, 200)
        self.assertFalse(any(a.args[1].endswith("/introspect") for a in req.call_args_list))
        s = c.session
        s["vm_checked"] = time.time() - 301
        s.save()
        with self.vumelk() as req:
            self.assertEqual(c.get("/").status_code, 200)
        self.assertEqual(req.call_args.kwargs["json"], {"sid": "sid-1"})

    def test_signing_out_on_vumelk_signs_out_here(self):
        c = Client()
        self.sign_in(c)
        s = c.session
        s["vm_checked"] = 0
        s.save()
        with self.vumelk(introspect={"active": False}):
            r = c.get("/files/")
        self.assertEqual(r["Location"], "/accounts/login/?next=/files/")
        self.assertFalse(DeviceSession.objects.filter(vumelk_sid="sid-1").exists())

    def test_another_user_on_vumelk_means_another_user_here(self):
        c = Client()
        self.sign_in(c)
        s = c.session
        s["vm_checked"] = 0
        s.save()
        with self.vumelk(introspect={"active": True, "userId": 9999}):
            r = c.get("/files/", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(r.status_code, 401)

    def test_vumelk_out_of_reach_signs_nobody_out(self):
        c = Client()
        self.sign_in(c)
        s = c.session
        s["vm_checked"] = 0
        s.save()
        with self.vumelk(introspect=vumelk.VumelkError("timeout")):
            self.assertEqual(c.get("/").status_code, 200)
        # and it asks again within a minute rather than after five
        self.assertAlmostEqual(300 - (time.time() - c.session["vm_checked"]), 60, delta=5)

    def hook(self, data, agency=None):
        body = json.dumps({"id": f"evt-{time.time_ns()}", "event": "session.revoked", "agencyId": agency,
                           "occurredAt": timezone.now().isoformat(), "source": "site", "data": data}).encode()
        ts = str(int(time.time()))
        sig = "sha256=" + hmac.new(b"s3cret", ts.encode() + b"." + body, hashlib.sha256).hexdigest()
        return Client().post("/integrations/vumelk/webhook/", body, content_type="application/json",
                             HTTP_X_VUMELK_TIMESTAMP=ts, HTTP_X_VUMELK_SIGNATURE=sig)

    def test_session_revoked_closes_that_session(self):
        a, b = Client(), Client()
        self.sign_in(a)
        self.sign_in(b, {**self.PROFILE, "sid": "sid-2"})
        self.assertEqual(self.hook({"sid": "sid-1", "userId": 4410}).status_code, 200)
        self.assertEqual(a.get("/")["Location"], "/accounts/login/?next=/")
        with self.vumelk():
            self.assertEqual(b.get("/").status_code, 200)
        # without a sid: every session of that user
        self.hook({"userId": 4410})
        self.assertEqual(b.get("/").status_code, 302)

    def test_sign_out_here_closes_the_shared_session_server_to_server(self):
        c = Client()
        self.sign_in(c)
        with self.vumelk() as req:
            r = c.post("/accounts/logout/")
        self.assertEqual(r["Location"], "/accounts/signed-out/")
        self.assertTrue(req.call_args.args[1].endswith("/integration/sso/revoke"))
        self.assertEqual(req.call_args.kwargs["json"], {"sid": "sid-1", "reason": "logout"})
        self.assertNotIn("vm_reauth", r.cookies)
        self.assertIn("خارج شدید", Client().get("/accounts/signed-out/").content.decode())
        # signing out is a POST: a link or an image cannot do it
        self.assertEqual(Client().get("/accounts/logout/").status_code, 405)

    def test_sign_out_with_vumelk_unreachable_asks_for_the_sign_in_page_next_time(self):
        c = Client()
        self.sign_in(c)
        with self.vumelk(revoke=vumelk.VumelkError("timeout")):
            r = c.post("/accounts/logout/")
        self.assertEqual(r.cookies["vm_reauth"].value, "1")
        self.assertTrue(r.cookies["vm_reauth"]["httponly"])
        q = parse_qs(urlsplit(c.get("/accounts/login/")["Location"]).query)
        self.assertEqual(q["prompt"][0], "login")
        with self.vumelk():
            done = c.get(f"/accounts/sso/callback/?code=one-time&state={q['state'][0]}")
        self.assertEqual(done.cookies["vm_reauth"].value, "")
        self.assertNotIn("prompt", parse_qs(urlsplit(c.get("/accounts/sso/start/")["Location"]).query))

    def test_callback_is_not_cached_and_leaks_no_referer(self):
        c = Client()
        r, q, done, v = self.sign_in(c)
        self.assertEqual(done["Referrer-Policy"], "no-referrer")
        self.assertIn("no-store", done["Cache-Control"])
        bad = Client().get("/accounts/sso/callback/?code=x&state=y")
        self.assertEqual((bad["Referrer-Policy"], bad["Location"]), ("no-referrer", "/accounts/login/?failed=1"))

    def test_a_stale_sign_in_flow_is_refused(self):
        c = Client()
        r = c.get("/accounts/login/")
        state = parse_qs(urlsplit(r["Location"]).query)["state"][0]
        s = c.session
        s["sso_flow"] = {**s["sso_flow"], "at": time.time() - 601}
        s.save()
        with self.vumelk() as req:
            done = c.get(f"/accounts/sso/callback/?code=one-time&state={state}")
        self.assertEqual(done["Location"], "/accounts/login/?failed=1")
        self.assertFalse(req.called)

    def test_sign_in_gives_a_new_session_key(self):
        c = Client()
        c.get("/accounts/login/")
        before = c.session.session_key
        self.sign_in(c)
        self.assertNotEqual(c.session.session_key, before)

    def test_a_session_ends_thirty_days_after_sign_in_however_active(self):
        c = Client()
        self.sign_in(c)
        s = c.session
        s["auth_at"] = time.time() - 30 * 24 * 3600 - 1
        s.save()
        with self.vumelk():
            r = c.get("/files/")
        self.assertEqual(r["Location"], "/accounts/login/?next=/files/")

    @override_settings(VUMELK={**__import__("django.conf").conf.settings.VUMELK, **LIVE, "WEBHOOK_SECRET": "new-key, s3cret"})
    def test_webhooks_signed_with_the_old_key_pass_while_keys_change(self):
        a = Client()
        self.sign_in(a)
        self.assertEqual(self.hook({"sid": "sid-1", "userId": 4410}).status_code, 200)
        body = json.dumps({"id": "evt-x", "event": "session.revoked", "data": {}}).encode()
        ts = str(int(time.time()))
        sig = "sha256=" + hmac.new(b"wrong", ts.encode() + b"." + body, hashlib.sha256).hexdigest()
        r = Client().post("/integrations/vumelk/webhook/", body, content_type="application/json",
                          HTTP_X_VUMELK_TIMESTAMP=ts, HTTP_X_VUMELK_SIGNATURE=sig)
        self.assertEqual(r.status_code, 403)
        old = str(int(time.time()) - 301)
        sig = "sha256=" + hmac.new(b"s3cret", old.encode() + b"." + body, hashlib.sha256).hexdigest()
        r = Client().post("/integrations/vumelk/webhook/", body, content_type="application/json",
                          HTTP_X_VUMELK_TIMESTAMP=old, HTTP_X_VUMELK_SIGNATURE=sig)
        self.assertEqual(r.status_code, 403)

    def test_signed_in_as_someone_else_follows_vumelk(self):
        c = Client()
        self.sign_in(c)
        manager = {"userId": 4400, "mobile": "09121001120", "name": "مهدی پارسا", "agencyId": "demo-parseh",
                   "role": "owner", "sid": "sid-9"}
        r = c.get("/accounts/login/")
        if r.status_code == 302 and r["Location"] == "/":
            # already signed in: a new sign-in starts at /accounts/sso/start/
            r = c.get("/accounts/sso/start/")
        state = parse_qs(urlsplit(r["Location"]).query)["state"][0]
        with self.vumelk(manager):
            c.get(f"/accounts/sso/callback/?code=x&state={state}")
        self.assertEqual(c.session["vm_sid"], "sid-9")
        self.assertEqual(DeviceSession.objects.filter(vumelk_sid="sid-1").count(), 0)




class VumelkMappingTests(TestCase):
    def test_names_match_loosely(self):
        self.assertEqual(vumelk.norm_name("منطقه ۲"), vumelk.norm_name("منطقه 2"))
        self.assertEqual(vumelk.norm_name("سعادت‌آباد"), vumelk.norm_name("سعادت آباد"))

    def test_floor_text_to_number(self):
        self.assertEqual([vumelk.floor_number(x) for x in ("۳ از ۵", "همکف", "", "-1")], [3, 0, None, -1])

    def test_statuses(self):
        self.assertEqual([vumelk.ad_status(x) for x in ("awaiting_payment", "expired", "PUBLISHED", "??")],
                         ["draft", "inactive", "published", "inactive"])


class OTPTests(TestCase):
    def test_otp_expires_after_attempts(self):
        from apps.accounts.models import User
        u = User.objects.create(username="x", mobile="09120000001")
        OTPCode.issue(u)
        for _ in range(5):
            OTPCode.verify(u, "99999")
        ok, _ = OTPCode.verify(u, OTPCode.objects.filter(user=u).last().code)
        self.assertFalse(ok)


def reply(city="", hood="", zone="", village="", county="شهرستان تهران", state="استان تهران"):
    return {"formatted_address": "", "state": state, "city": city, "neighbourhood": hood, "municipality_zone": zone,
            "village": village, "county": county}


class SurveyTests(CRMTestCase):
    def setUp(self):
        import tempfile
        from apps.crm.services import survey
        self.survey = survey
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.memo = survey.Memo(Path(self.tmp.name) / "answers.jsonl")
        self.addCleanup(self.memo.close)
        self.city = City.objects.get(name="تهران")

    def test_answers_survive_a_restart_and_a_cut_off_line(self):
        self.memo.add("35.70000,51.40000", reply("تهران", "ونک"))
        self.memo.close()
        with open(self.memo.path, "a", encoding="utf-8") as f:
            f.write('{"k": "35.8')
        again = self.survey.Memo(self.memo.path)
        self.addCleanup(again.close)
        self.assertEqual(list(again.data), ["35.70000,51.40000"])

    def test_collect_asks_only_what_is_missing_and_keeps_answers_when_the_quota_ends(self):
        self.memo.add(self.survey.key(35.7, 51.4), reply("تهران", "ونک"))
        asked = []

        def answer(lat, lng):
            asked.append((lat, lng))
            if len(asked) > 2:
                raise neshan.NeshanError("سهمیه تمام شد")
            return reply("تهران", "پونک")
        pts = [(35.7, 51.4), (35.71, 51.4), (35.72, 51.4), (35.73, 51.4)]
        with mock.patch("apps.crm.services.survey.neshan.reverse", side_effect=answer), \
                mock.patch("apps.crm.services.survey.PAUSE", 0), self.assertRaises(neshan.NeshanError):
            self.survey.collect(self.memo, pts, say=lambda *_: None, workers=1)
        self.assertNotIn((35.7, 51.4), asked)
        self.assertEqual(len(self.memo.data), 3)

    def test_a_broken_moment_at_neshan_is_waited_out(self):
        calls = iter([neshan.NeshanError("سرویس نشان پاسخ نداد؛ دوباره امتحان کنید"), reply("تهران", "ونک")])

        def answer(*_):
            x = next(calls)
            if isinstance(x, Exception):
                raise x
            return x
        with mock.patch("apps.crm.services.survey.neshan.reverse", side_effect=answer),                 mock.patch("apps.crm.services.survey.time.sleep") as slept:
            self.assertEqual(self.survey.ask(35.7, 51.4)["neighbourhood"], "ونک")
        self.assertEqual(slept.call_args_list[1].args, (3,))

    def test_the_quota_running_out_is_not_waited_for(self):
        with mock.patch("apps.crm.services.survey.neshan.reverse", side_effect=neshan.NeshanError("سهمیه سرویس نشان تمام شده است")),                 mock.patch("apps.crm.services.survey.time.sleep") as slept, self.assertRaises(neshan.NeshanError):
            self.survey.ask(35.7, 51.4)
        self.assertEqual(slept.call_count, 1)

    def test_point_with_no_address_is_an_empty_answer(self):
        with mock.patch("apps.crm.services.survey.neshan.reverse", side_effect=neshan.NeshanError("برای این نقطه آدرسی پیدا نشد")), \
                mock.patch("apps.crm.services.survey.PAUSE", 0):
            self.assertEqual(self.survey.ask(30.0, 55.0), {})

    def test_build_writes_neighborhoods_districts_new_cities_and_villages(self):
        for i, (city, hood, zone) in enumerate([("تهران", "محله تازه", "4"), ("تهران", "محله تازه", "4"),
                                                 ("شهر تازه", "مرکز", ""), ("شهر تازه", "مرکز", ""), ("شهر تازه", "مرکز", ""),
                                                 ("شهر یک‌بار", "جایی", "")]):
            self.memo.add(self.survey.key(35.5 + i / 100, 51.0), reply(city, hood, zone))
        villages = [{"id": 1, "name": "کن OSM", "lat": 35.77, "lng": 51.2}, {"id": 2, "name": "بی‌نام", "lat": 35.78, "lng": 51.2},
                    {"id": 3, "name": "شهرشده", "lat": 35.79, "lng": 51.2}, {"id": 4, "name": "تکراری", "lat": 35.8, "lng": 51.2}]
        self.memo.add(self.survey.key(35.77, 51.2), reply(village="کن"))
        self.memo.add(self.survey.key(35.78, 51.2), reply())
        self.memo.add(self.survey.key(35.79, 51.2), reply("تهران", "حصارک"))
        self.memo.add(self.survey.key(35.8, 51.2), reply(village="کن"))
        stats = self.survey.build(self.memo, villages, say=lambda *_: None)
        hood = Neighborhood.objects.get(city=self.city, name="محله تازه")
        self.assertEqual((hood.district.name, hood.verified, round(hood.lat, 3)), ("منطقه ۴", True, 35.505))
        new = City.objects.get(name="شهر تازه")
        self.assertEqual((new.province, new.county.name, new.neighborhoods.get().name), (self.city.province, "تهران", "مرکز"))
        self.assertFalse(City.objects.filter(name="شهر یک‌بار").exists())
        self.assertEqual(sorted((v.name, v.verified, v.city_id) for v in Village.objects.all()),
                         [("بی‌نام", False, self.city.pk), ("کن", True, self.city.pk)])
        self.assertEqual((stats["villages inside a city"], stats["villages of a name already there"]), (1, 1))

    def test_a_city_spelled_otherwise_is_not_added_twice(self):
        prov = self.city.province
        old = City.objects.create(province=prov, name="قایم شهر")
        for i in range(4):
            self.memo.add(self.survey.key(36.4 + i / 100, 52.8), reply("قائمشهر", "مرکز", state="استان " + prov.name))
        self.survey.build(self.memo, say=lambda *_: None)
        self.assertEqual(City.objects.filter(province=prov, name__contains="قا").count(), 1)
        self.assertEqual(old.neighborhoods.get().name, "مرکز")

    def test_neshans_own_name_for_a_city_is_learned_from_its_outline(self):
        town = City.objects.create(province=self.city.province, name="دوگنبدان")
        Boundary.objects.create(level="city", name="گچساران", city=town, province=town.province, source="neshan",
                                geometry=json.dumps(square(50.8, 30.35)), south=30.35, west=50.8, north=30.36, east=50.81)
        for lat, lng in [p for _, pts in self.survey.outline_points() for p in pts]:
            self.memo.add(self.survey.key(lat, lng), reply("گچساران", "مرکز شهر"))
        stats = self.survey.build(self.memo, say=lambda *_: None)
        town.refresh_from_db()
        self.assertEqual((stats["other names of cities"], town.known_as, stats["new cities"]), (1, "گچساران", 0))
        self.assertEqual(town.neighborhoods.get().name, "مرکز شهر")
        _, found, _ = places.find_city(reply("گچساران", state="استان " + town.province.name))
        self.assertEqual(found, town)

    def test_every_city_gets_a_centre_inside_its_province(self):
        prov = self.city.province
        Boundary.objects.create(level="province", name=prov.name, province=prov, source="neshan",
                                geometry=json.dumps(square(51.0, 35.5, 1.0)), south=35.5, west=51.0, north=36.5, east=52.0)
        City.objects.filter(province=prov).update(lat=None, lng=None)
        outlined = City.objects.create(province=prov, name="با مرز")
        Boundary.objects.create(level="city", name="با مرز", city=outlined, province=prov, source="neshan",
                                geometry=json.dumps(square(51.2, 35.7)), south=35.7, west=51.2, north=35.71, east=51.21)
        far = City.objects.create(province=prov, name="دورود")

        def geocode(text, province, city):
            return (29.6, 52.5) if city == "دورود" else (35.9, 51.4)
        with mock.patch("apps.crm.services.survey.PAUSE", 0):
            self.survey.city_centres(say=lambda *_: None, geocode=geocode)
        outlined.refresh_from_db()
        far.refresh_from_db()
        self.assertEqual((round(outlined.lat, 3), round(outlined.lng, 3)), (35.705, 51.205))
        self.assertIsNone(far.lat)  # Shiraz is no answer for a city of Tehran province
        self.assertEqual(City.objects.get(pk=self.city.pk).lat, 35.9)
        # OpenStreetMap: a hamlet spelled one letter off is taken, a far one of the same name is not
        towns = [{"kind": "hamlet", "name": "دورد", "lat": 35.8, "lng": 51.6},
                 {"kind": "village", "name": "دورود", "lat": 29.6, "lng": 52.5}]
        with mock.patch("apps.crm.services.survey.PAUSE", 0):
            self.survey.city_centres(say=lambda *_: None, geocode=lambda *a: None, towns=towns)
        far.refresh_from_db()
        self.assertEqual((far.lat, far.lng), (35.8, 51.6))

    def test_a_name_one_letter_off_is_that_city_and_not_a_new_one(self):
        prov = self.city.province
        old = City.objects.create(province=prov, name="هشتجین")
        for i in range(4):
            self.memo.add(self.survey.key(37.3 + i / 100, 48.3), reply("هشجین", "مرکز", state="استان " + prov.name))
        stats = self.survey.build(self.memo, say=lambda *_: None)
        old.refresh_from_db()
        self.assertEqual((stats["new cities"], stats["cities spelled otherwise"], old.known_as), (0, 1, "هشجین"))
        self.assertFalse(places.close("تهران", "کرمان"))

    def test_export_writes_a_workbook_and_an_import_script(self):
        from openpyxl import load_workbook
        Village.objects.create(city=self.city, name="ده's", county=county_of(self.city.province, "تهران"), verified=True)
        call_command("export_places", out=self.tmp.name, stdout=io.StringIO())
        wb = load_workbook(Path(self.tmp.name) / "vumelk-places.xlsx", read_only=True)
        self.assertEqual(wb.sheetnames, ["راهنما", "province", "county", "city", "city_alias", "area", "zone", "village"])
        rows = list(wb["village"].values)
        self.assertEqual(rows[0][:4], ("id", "name", "city_id", "county_id"))
        self.assertEqual(rows[1][1:3], ("ده's", self.city.pk))
        self.assertEqual(rows[1][3], County.objects.get(name="تهران", province=self.city.province).pk)
        wb.close()
        sql = (Path(self.tmp.name) / "vumelk-places.sql").read_text(encoding="utf-8")
        self.assertIn("('ده''s', 'تهران', 'تهران', 'تهران')", sql)
        self.assertIn('CREATE TABLE IF NOT EXISTS :"t_county"', sql)
        self.assertIn(r"\set t_province proviance", sql)
        self.assertTrue(sql.rstrip().endswith("COMMIT;"))


class SwapTests(CRMTestCase):
    """Filters and tabs load in place: each page marks the parts swap() replaces."""

    def parts(self, url):
        return re.findall(r'id="([\w-]+)"[^>]*data-swap-part', login(MANAGER).get(url).content.decode())

    def test_pages_mark_their_swapped_parts(self):
        pk = Property.objects.filter(agency=self.agency).first().pk
        self.assertEqual(self.parts("/files/?deal=sale"), ["files-main", "files-modals"])
        self.assertEqual(self.parts(f"/files/{pk}/?tab=log"), ["pd-body"])
        self.assertEqual(self.parts("/ads/?tab=visits"), ["ads-main", "ads-modals"])

    def test_view_switch_still_opens_the_page(self):
        page = login(MANAGER).get("/files/").content.decode()
        self.assertIn('aria-label="نوع نمایش" data-swap-off', page)


class ErrorPageTests(CRMTestCase):
    def test_a_colleagues_record_says_no_access_not_missing(self):
        agent = Member.objects.get(mobile=AGENT)
        d = Demand.objects.filter(agency=self.agency).exclude(pk__in=access.demands(agent).values("pk")).first()
        r = login(AGENT).get(f"/demands/{d.pk}/")
        self.assertEqual(r.status_code, 403)
        page = r.content.decode()
        self.assertIn("این فایل متقاضی در محدوده دسترسی شما نیست", page)
        self.assertIn("«مشاور»", page)
        self.assertIn('href="/demands/"', page)
        self.assertNotIn(d.code, page)
        js = login(AGENT).get(f"/demands/{d.pk}/", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual((js.status_code, js.json()["ok"]), (403, False))

    def test_missing_pages_and_closed_sections(self):
        a = login(AGENT)
        r = a.get("/demands/999999/")
        self.assertEqual(r.status_code, 404)
        self.assertIn("صفحه‌ای که دنبالش هستید پیدا نشد", r.content.decode())
        r = a.get("/no-such-page/")
        self.assertEqual(r.status_code, 404)
        self.assertIn("err-card", r.content.decode())
        r = a.get("/reports/")
        self.assertEqual(r.status_code, 403)
        self.assertIn("دسترسی به «گزارش‌ها» برای شما فعال نیست", r.content.decode())
        r = a.post("/settings/numbering/", {})
        self.assertEqual(r.status_code, 403)
        self.assertIn("این بخش مخصوص مدیر آژانس است", r.content.decode())


class RegionSettingsTests(CRMTestCase):
    def tehran_and_another(self):
        tehran = City.objects.get(name="تهران")
        town = City.objects.create(province=tehran.province, name="شهر آزمایشی")
        for i in range(12):
            Neighborhood.objects.create(city=town, name=f"محله آزمایشی {i}", verified=True)
        cities = {c["name"]: c for p in places.groups() for c in p["cities"]}
        return cities["تهران"], cities["شهر آزمایشی"]

    def test_page_shows_one_city_not_the_whole_country(self):
        tehran, other = self.tehran_and_another()
        page = login(MANAGER).get("/settings/regions/").content.decode()
        self.assertIn('<h3>تهران</h3>', page)
        other_hood = next(d["hoods"][0]["name"] for d in other["dists"] if d["hoods"])
        self.assertNotIn(f'data-rg-name="{other_hood}"', page)
        page = login(MANAGER).get(f"/settings/regions/?city={other['id']}").content.decode()
        self.assertIn(f'<h3>{other["name"]}</h3>', page)
        self.assertIn(f'data-rg-name="{other_hood}"', page)

    def test_saving_a_city_keeps_the_other_cities(self):
        tehran, other = self.tehran_and_another()
        regions = self.agency.settings.regions
        kept = set(regions.values_list("pk", flat=True))
        self.assertTrue(kept)
        ids = [h["id"] for d in other["dists"] for h in d["hoods"]][:3]
        r = login(MANAGER).post("/settings/regions/", {"city": other["id"], "action": "save", "hoods": ids})
        self.assertEqual(r["Location"], f"/settings/regions/?city={other['id']}")
        self.assertEqual(set(regions.values_list("pk", flat=True)), kept | set(ids))
        login(MANAGER).post("/settings/regions/", {"city": other["id"], "action": "save", "hoods": ids[:1]})
        self.assertEqual(set(regions.values_list("pk", flat=True)), kept | set(ids[:1]))
        login(MANAGER).post("/settings/regions/", {"city": other["id"], "action": "remove"})
        self.assertEqual(set(regions.values_list("pk", flat=True)), kept)
        # a neighborhood of another city sent along is not saved under this one
        login(MANAGER).post("/settings/regions/", {"city": other["id"], "action": "save", "hoods": list(kept)[:1]})
        self.assertEqual(set(regions.values_list("pk", flat=True)), kept)
        self.assertEqual(login(AGENT).post("/settings/regions/", {"city": other["id"], "action": "remove"}).status_code, 403)


class NumberingTests(CRMTestCase):
    """Document codes in the format the agency sets (services/numbering.py)."""

    def contact(self):
        return Contact.objects.create(agency=self.agency, first="تست", last="کد", mobile=f"0935{time.time_ns() % 10**7:07d}")

    def set_rule(self, kind, **rule):
        s = self.agency.settings
        s.numbering = {**s.numbering, kind: {**numbering.DEFAULTS[kind], **rule}}
        s.save()

    def test_codes_keep_the_old_look_until_changed(self):
        last = Contact.objects.filter(agency=self.agency).order_by("-pk").first()
        c = self.contact()
        self.assertRegex(c.code, r"^P\d+$")
        self.assertGreater(int(c.code[1:]), int(last.code[1:]))
        c.save()
        self.assertEqual(Contact.objects.get(pk=c.pk).code, c.code)  # a code never changes

    def test_new_format_with_year_starts_at_its_start_number(self):
        self.set_rule("contact", prefix="CN", sep="/", year="yyyy", digits=4, start=1)
        year = numbering.year_part({"year": "yyyy"})
        a, b = self.contact(), self.contact()
        self.assertEqual((a.code, b.code), (f"CN/{year}/0001", f"CN/{year}/0002"))
        # next year the same pattern starts again
        import datetime as dt
        r = numbering.rule(self.agency, "contact")
        later = timezone.localdate() + dt.timedelta(days=366)
        self.assertTrue(numbering.next_code(self.agency, "contact", later).endswith("/0001"))
        self.assertNotEqual(numbering.scope(r, later), numbering.scope(r))

    def test_a_number_already_taken_is_skipped(self):
        self.set_rule("contact", prefix="X", sep="-", start=5)
        taken = self.contact()
        Contact.objects.filter(pk=taken.pk).update(code="X-6")
        self.assertEqual(self.contact().code, "X-7")

    def test_each_agency_counts_on_its_own(self):
        other = Agency.objects.create(name="آژانس دیگر")
        defaults.ensure_agency_defaults(other)
        mine = self.contact().code
        theirs = Contact.objects.create(agency=other, first="الف", last="ب", mobile="09350000001").code
        self.assertEqual(theirs, "P101")
        self.assertNotEqual(mine, theirs)

    def test_settings_page_saves_and_checks_the_format(self):
        c = login(MANAGER)
        form = {f"{k}__{f}": v for k in numbering.DEFAULTS for f, v in numbering.DEFAULTS[k].items()}
        form.update({"property__prefix": "ملک", "property__year": "yy", "property__digits": "4", "property__start": "۱"})
        c.post("/settings/numbering/", form)
        self.agency.settings.refresh_from_db()
        self.assertEqual(self.agency.settings.numbering["property"],
                         {"prefix": "ملک", "sep": "-", "year": "yy", "digits": 4, "start": 1})
        self.assertTrue(AccessLog.objects.filter(agency=self.agency, action="settings").exists())
        # a prefix with digits, or a code with neither prefix nor year, is refused
        c.post("/settings/numbering/", {**form, "property__prefix": "F1"})
        c.post("/settings/numbering/", {**form, "demand__prefix": "", "demand__year": ""})
        self.agency.settings.refresh_from_db()
        self.assertEqual(self.agency.settings.numbering["property"]["prefix"], "ملک")
        self.assertIn("D", self.agency.settings.numbering["demand"]["prefix"])
        page = c.get("/settings/numbering/").content.decode()
        self.assertIn('value="ملک"', page)
        # only the manager may change it
        self.assertEqual(login(AGENT).post("/settings/numbering/", form).status_code, 403)

    def test_search_finds_a_document_by_its_code(self):
        p = Property.objects.filter(agency=self.agency).first()
        js = login(MANAGER).get("/search/", {"q": F.fa(p.code)}).json()
        self.assertIn(f"/files/{p.pk}/", json.dumps(js))


class LeadsPageTests(CRMTestCase):
    def test_leads_page_is_called_leads_and_swaps_its_tabs(self):
        page = login(MANAGER).get("/leads/?tab=all").content.decode()
        self.assertIn("<h1>سرنخ‌ها</h1>", page)
        self.assertNotIn("صندوق سرنخ", page)
        self.assertIn('id="leads-main" data-swap data-swap-part', page)
        # every open lead has the three action slots: call, main action, more
        self.assertGreater(page.count('class="btn btn-primary ld-main"'), 0)


class DocumentTests(CRMTestCase):
    """Deeds and contracts stay private: random names outside the public folder, checked downloads."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.enterContext(override_settings(MEDIA_ROOT=self.tmp.name + "/public", PRIVATE_MEDIA_ROOT=self.tmp.name + "/private"))
        self.addCleanup(self.tmp.cleanup)
        self.p = Property.objects.filter(agency=self.agency, agent=self.member(AGENT), visibility="agency").first()

    def upload(self, c, name="سند مالک.pdf", body=b"%PDF-1.4 deed"):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return c.post(f"/files/{self.p.pk}/docs/", {"docs": SimpleUploadedFile(name, body)})

    def test_upload_is_stored_privately_under_a_random_name(self):
        self.upload(login(AGENT))
        d = self.p.documents.get()
        self.assertEqual(d.name, "سند مالک.pdf")
        self.assertRegex(d.file.name, r"^docs/\d{4}/\d{2}/[0-9a-f]{32}\.pdf$")
        self.assertTrue((Path(self.tmp.name) / "private" / d.file.name).is_file())
        self.assertFalse((Path(self.tmp.name) / "public").exists())
        with self.assertRaises(ValueError):
            d.file.url

    def test_owner_downloads_with_the_original_name(self):
        c = login(AGENT)
        self.upload(c)
        d = self.p.documents.get()
        r = c.get(f"/files/{self.p.pk}/docs/{d.pk}/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(b"".join(r.streaming_content), b"%PDF-1.4 deed")
        self.assertIn("filename*=UTF-8''", r["Content-Disposition"])
        self.assertEqual(r["Cache-Control"], "private, no-store")
        self.assertEqual(r["X-Content-Type-Options"], "nosniff")

    def test_nginx_sends_the_bytes_when_configured(self):
        c = login(AGENT)
        self.upload(c)
        d = self.p.documents.get()
        with override_settings(PRIVATE_MEDIA_INTERNAL_URL="/_private/"):
            r = c.get(f"/files/{self.p.pk}/docs/{d.pk}/")
        self.assertEqual(r["X-Accel-Redirect"], "/_private/" + d.file.name)
        self.assertEqual(r.content, b"")

    def test_others_cannot_open_it(self):
        self.upload(login(AGENT))
        d = self.p.documents.get()
        agent2 = self.member(AGENT2)
        self.assertFalse(access.can_private(agent2, self.p))
        self.assertIn(login(AGENT2).get(f"/files/{self.p.pk}/docs/{d.pk}/").status_code, (403, 404))
        self.assertEqual(Client().get(f"/files/{self.p.pk}/docs/{d.pk}/").status_code, 302)

    def test_document_of_another_file_is_not_reachable_through_this_one(self):
        c = login(AGENT)
        self.upload(c)
        d = self.p.documents.get()
        other = Property.objects.filter(agency=self.agency, agent=self.member(AGENT), visibility="agency").exclude(pk=self.p.pk).first()
        self.assertTrue(access.can_private(self.member(AGENT), other))
        r = c.get(f"/files/{other.pk}/docs/{d.pk}/")
        self.assertIn(r.status_code, (403, 404))
        self.assertNotIn(b"deed", r.content)

    def test_files_a_browser_would_run_are_refused(self):
        c = login(AGENT)
        for name in ("x.html", "x.svg", "x.js", "noext"):
            self.upload(c, name, b"<script>alert(1)</script>")
        self.assertFalse(self.p.documents.exists())

    def test_too_big_is_refused(self):
        from apps.crm.services import documents
        with mock.patch.object(documents, "MAX_MB", 0):
            self.upload(login(AGENT))
        self.assertFalse(self.p.documents.exists())

    def test_folder_part_of_the_name_is_dropped(self):
        self.upload(login(AGENT), name="../../etc/passwd.pdf")
        d = self.p.documents.get()
        self.assertEqual(d.name, "passwd.pdf")
        self.assertNotIn("..", d.file.name)

    def test_deleting_removes_the_file(self):
        c = login(AGENT)
        self.upload(c)
        d = self.p.documents.get()
        path = Path(self.tmp.name) / "private" / d.file.name
        c.post(f"/files/{self.p.pk}/docs/{d.pk}/delete/")
        self.assertFalse(self.p.documents.exists())
        self.assertFalse(path.exists())


class AdImportRedirectTests(TestCase):
    """A link on an allowed site must not lead the server anywhere else."""

    def reply(self, status, location="", body=b""):
        return mock.Mock(status_code=status, headers={"Location": location}, url="", encoding="utf-8",
                         iter_content=lambda n: [body])

    def test_redirect_to_another_host_is_not_followed(self):
        with mock.patch("apps.crm.services.adimport.requests.get",
                        side_effect=[self.reply(302, "http://169.254.169.254/latest/meta-data/")]) as get, \
                self.assertRaises(adimport.ImportFailed):
            adimport._download("https://divar.ir/v/x/AbCd1234")
        self.assertEqual(get.call_count, 1)
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_redirect_within_the_site_is_followed(self):
        with mock.patch("apps.crm.services.adimport.requests.get",
                        side_effect=[self.reply(301, "/v/y/AbCd1234"), self.reply(200, body=b"<html>ok</html>")]) as get:
            body, url = adimport._download("https://divar.ir/v/x/AbCd1234")
        self.assertEqual(get.call_args_list[1].args[0], "https://divar.ir/v/y/AbCd1234")
        self.assertIn("ok", body)

    def test_endless_redirects_stop(self):
        with mock.patch("apps.crm.services.adimport.requests.get",
                        side_effect=[self.reply(302, "https://divar.ir/v/x/1")] * 10), self.assertRaises(adimport.ImportFailed):
            adimport._download("https://divar.ir/v/x/AbCd1234")



class SecurityTests(CRMTestCase):
    def test_sms_code_is_not_sent_again_within_a_minute(self):
        user = self.member(AGENT).user
        with override_settings(DEMO_OTP=""):
            self.assertIsNotNone(OTPCode.issue(user))
            self.assertIsNone(OTPCode.issue(user))
            self.assertGreater(OTPCode.wait_seconds(user), 0)
            OTPCode.objects.filter(user=user).update(created_at=timezone.now() - timezone.timedelta(seconds=61))
            self.assertIsNotNone(OTPCode.issue(user))

    def test_five_codes_an_hour_at_most(self):
        user = self.member(AGENT).user
        with override_settings(DEMO_OTP=""):
            for _ in range(5):
                OTPCode.objects.create(user=user, code="00000")
            OTPCode.objects.filter(user=user).update(created_at=timezone.now() - timezone.timedelta(minutes=10))
            self.assertIsNone(OTPCode.issue(user))

    def test_a_new_code_does_not_bring_new_guesses(self):
        user = self.member(AGENT).user
        with override_settings(DEMO_OTP=""):
            for _ in range(3):
                otp = OTPCode.issue(user)
                for _ in range(5):
                    OTPCode.verify(user, "99999" if otp.code != "99999" else "88888")
                OTPCode.objects.filter(user=user).update(created_at=timezone.now() - timezone.timedelta(seconds=61))
            otp = OTPCode.objects.create(user=user, code="12121")
            ok, err = OTPCode.verify(user, "12121")
        self.assertFalse(ok)
        self.assertIn("یک ساعت", err)

    def test_demo_code_never_applies_in_live_mode(self):
        import importlib
        import os
        from config import settings as conf
        with mock.patch.dict(os.environ, {"VUMELK_MODE": "live", "CRM_DEMO_OTP": "12345", "DJANGO_DEBUG": "1"}):
            importlib.reload(conf)
            self.assertEqual(conf.DEMO_OTP, "")
        importlib.reload(conf)

    def test_seed_demo_refuses_live_mode(self):
        from django.conf import settings
        from django.core.management.base import CommandError
        with override_settings(VUMELK={**settings.VUMELK, "MODE": "live"}), self.assertRaises(CommandError):
            call_command("seed_demo", "--reset", verbosity=0, stdout=io.StringIO())

    def test_unsigned_webhook_is_refused_on_a_server(self):
        from django.conf import settings
        body = json.dumps({"id": "ev-u1", "event": "agency.suspended", "agencyId": "demo-parseh", "data": {}}).encode()
        conf = {**settings.VUMELK, "MODE": "mock", "WEBHOOK_SECRET": ""}
        with override_settings(VUMELK=conf, DEBUG=False):
            self.assertFalse(vumelk.verify_signature(body, "", ""))
        with override_settings(VUMELK=conf, DEBUG=True):
            self.assertTrue(vumelk.verify_signature(body, "", ""))

    def test_csv_cells_cannot_become_formulas(self):
        from apps.crm.views.base import csv_writer
        out = io.StringIO()
        csv_writer(out).writerow(["=HYPERLINK(\"http://x\")", "+98", "-1+1", "@SUM(A1)", "علی", 5, -3])
        self.assertTrue(out.getvalue().startswith("\"'=HYPERLINK"))
        self.assertIn(",'+98,'-1+1,'@SUM(A1),علی,5,-3", out.getvalue())

    def test_client_address_is_the_one_nginx_added(self):
        from django.test import RequestFactory
        from apps.accounts.netinfo import client_ip
        rf = RequestFactory()
        self.assertEqual(client_ip(rf.get("/", REMOTE_ADDR="127.0.0.1", HTTP_X_FORWARDED_FOR="6.6.6.6, 5.5.5.5")), "5.5.5.5")
        self.assertEqual(client_ip(rf.get("/", REMOTE_ADDR="9.9.9.9", HTTP_X_FORWARDED_FOR="6.6.6.6")), "9.9.9.9")
        with override_settings(PROXY_HOPS=2):
            behind_edge = rf.get("/", REMOTE_ADDR="172.18.0.5", HTTP_X_FORWARDED_FOR="6.6.6.6, 5.5.5.5, 192.168.50.1")
            self.assertEqual(client_ip(behind_edge), "5.5.5.5")

    def test_admin_password_guessing_is_cut_off(self):
        from django.contrib.auth import get_user_model
        get_user_model().objects.create_superuser("boss", password="right-horse-battery")
        cache.clear()
        c = Client()
        for _ in range(10):
            self.assertEqual(c.post("/admin/login/", {"username": "boss", "password": "wrong"}).status_code, 200)
        r = c.post("/admin/login/", {"username": "boss", "password": "right-horse-battery"})
        self.assertEqual(r.status_code, 429)
        cache.clear()
        self.assertEqual(c.post("/admin/login/", {"username": "boss", "password": "right-horse-battery"}).status_code, 302)


class SignInPageTests(CRMTestCase):
    """The sign-in page shows the shared Vumelk sign-in only; demo helpers exist
    only on a developer's machine (mock mode with DEBUG on)."""

    def live(self, **extra):
        from django.conf import settings
        return override_settings(VUMELK={**settings.VUMELK, "MODE": "live", "SSO_AUTHORIZE_URL": "https://vumelk.test/sso/authorize"},
                                 DEMO_TOOLS=False, DEMO_OTP="", **extra)

    def test_live_goes_straight_to_vumelk(self):
        with self.live():
            r = Client().get("/accounts/login/")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].startswith("https://vumelk.test/sso/authorize?"))

    def test_failed_sign_in_offers_another_try_and_nothing_else(self):
        with self.live():
            page = Client().get("/accounts/login/?failed=1").content.decode()
        self.assertIn("ورود انجام نشد", page)
        self.assertIn("/accounts/sso/start/", page)
        for leak in (AGENT, MANAGER, "اعضای نمونه", "کد:", "/accounts/sso/mock/", "demo"):
            self.assertNotIn(leak, page)

    def test_no_member_list_or_code_without_debug(self):
        with override_settings(DEMO_TOOLS=False):
            page = Client().get("/accounts/sso/start/").content.decode()
            self.assertNotIn("اعضای نمونه", page)
            self.assertNotIn(self.member(AGENT).name, page)
            c = Client()
            c.post("/accounts/sso/mock/", {"mobile": AGENT})
            self.assertNotIn("12345", c.get("/accounts/otp/").content.decode())

    def test_developer_machine_keeps_the_helpers(self):
        with override_settings(DEMO_TOOLS=True):
            self.assertIn("اعضای نمونه", Client().get("/accounts/sso/start/").content.decode())

    def test_role_switch_is_closed_without_debug_and_stays_in_the_agency(self):
        c = login(AGENT)
        other = Member.objects.exclude(agency=self.agency).filter(user__isnull=False).first()
        manager = self.member(MANAGER)
        with override_settings(DEMO_TOOLS=False):
            self.assertEqual(c.post("/accounts/demo/switch/", {"member": manager.pk}).status_code, 400)
            self.assertNotIn("demo/switch", c.get("/").content.decode())
        with override_settings(DEMO_TOOLS=True):
            if other:
                c.post("/accounts/demo/switch/", {"member": other.pk})
                self.assertEqual(int(c.session["member_id"]), self.member(AGENT).pk)
            c.post("/accounts/demo/switch/", {"member": manager.pk})
            self.assertEqual(int(c.session["member_id"]), manager.pk)


LOCAL = dict(VUMELK={**__import__("django.conf").conf.settings.VUMELK, "MODE": "live", "WEBHOOK_SECRET": "s3cret"},
             LOCAL_SIGN_IN=True, VUMELK_LINKED=False, LOCAL_SIGN_IN_OTP=False, DEMO_TOOLS=False, DEMO_OTP="")


@override_settings(**LOCAL)
class LocalSignInTests(CRMTestCase):
    """CRM_AUTH_MODE=local: mobile and password kept in the CRM until the
    shared Vumelk sign-in exists; nothing is sent to Vumelk meanwhile."""

    def setUp(self):
        cache.clear()

    def with_password(self, mobile, pw="Kh0b-ramz-1405", must_change=False):
        u = self.member(mobile).user
        u.set_password(pw)
        u.must_change_password = must_change
        u.save()
        return pw

    def sign_in(self, mobile, pw):
        c = Client()
        return c, c.post("/accounts/login/", {"mobile": mobile, "password": pw})

    def test_login_page_asks_for_mobile_and_password_and_never_goes_to_vumelk(self):
        r = Client().get("/accounts/login/")
        self.assertEqual(r.status_code, 200)
        page = r.content.decode()
        self.assertIn('name="password"', page)
        for leak in ("sso/authorize", "/accounts/sso/mock/", "اعضای نمونه", self.member(AGENT).name):
            self.assertNotIn(leak, page)
        self.assertEqual(Client().get("/accounts/sso/start/")["Location"], "/accounts/login/")

    def test_right_password_signs_in(self):
        pw = self.with_password(AGENT)
        c, r = self.sign_in(AGENT, pw)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(c.get("/").status_code, 200)
        # persian digits and +98 are accepted too
        c2, r2 = self.sign_in("+98" + F.fa(AGENT[1:]), pw)
        self.assertEqual(r2.status_code, 302)

    def test_wrong_password_and_unknown_mobile_get_the_same_answer(self):
        self.with_password(AGENT)
        _, wrong = self.sign_in(AGENT, "not-it")
        _, unknown = self.sign_in("09120000099", "not-it")
        self.assertEqual(wrong.status_code, 200)
        self.assertIn("شماره موبایل یا رمز عبور درست نیست", wrong.content.decode())
        self.assertIn("شماره موبایل یا رمز عبور درست نیست", unknown.content.decode())

    def test_inactive_member_cannot_sign_in(self):
        pw = self.with_password(AGENT2)
        Member.objects.filter(pk=self.member(AGENT2).pk).update(active=False)
        _, r = self.sign_in(AGENT2, pw)
        self.assertEqual(r.status_code, 200)

    def test_too_many_failures_pause_the_form_even_for_the_right_password(self):
        pw = self.with_password(AGENT)
        for _ in range(5):
            self.sign_in(AGENT, "wrong")
        _, r = self.sign_in(AGENT, pw)
        self.assertEqual(r.status_code, 200)
        self.assertIn("تلاش‌های ناموفق زیاد بود", r.content.decode())

    def test_temporary_password_must_be_changed_first(self):
        temp = self.with_password(AGENT, "Temp-pass-77", must_change=True)
        c, _ = self.sign_in(AGENT, temp)
        self.assertEqual(c.get("/files/")["Location"], "/accounts/password/")
        r = c.post("/accounts/password/", {"new": "short", "again": "short"})
        self.assertEqual(r.status_code, 200)
        r = c.post("/accounts/password/", {"new": "Taze-ramz-9182", "again": "Taze-ramz-9182"})
        self.assertEqual(r["Location"], "/files/")
        self.assertEqual(c.get("/files/").status_code, 200)
        u = self.member(AGENT).user
        u.refresh_from_db()
        self.assertFalse(u.must_change_password)
        self.assertEqual(self.sign_in(AGENT, "Taze-ramz-9182")[1].status_code, 302)

    def test_voluntary_change_needs_the_current_password_and_closes_other_devices(self):
        pw = self.with_password(AGENT)
        other, _ = self.sign_in(AGENT, pw)
        c, _ = self.sign_in(AGENT, pw)
        r = c.post("/accounts/password/", {"current": "wrong", "new": "Taze-ramz-9182", "again": "Taze-ramz-9182"})
        self.assertIn("رمز فعلی درست نیست", r.content.decode())
        c.post("/accounts/password/", {"current": pw, "new": "Taze-ramz-9182", "again": "Taze-ramz-9182"})
        self.assertEqual(c.get("/").status_code, 200)
        self.assertEqual(other.get("/").status_code, 302)

    def test_manager_gives_a_member_a_temporary_password(self):
        mpw = self.with_password(MANAGER)
        c, _ = self.sign_in(MANAGER, mpw)
        page = c.get("/settings/members/").content.decode()
        self.assertIn("رمز موقت", page)
        r = c.post("/settings/members/", {"action": "password", "id": self.member(SECRETARY).pk}, follow=True)
        temp = re.search(r"رمز موقت [^:]+: ([a-z0-9]{10})", r.content.decode()).group(1)
        s, _ = self.sign_in(SECRETARY, temp)
        self.assertEqual(s.get("/")["Location"], "/accounts/password/")
        # an agent cannot do it
        apw = self.with_password(AGENT)
        a, _ = self.sign_in(AGENT, apw)
        a.post("/settings/members/", {"action": "password", "id": self.member(SECRETARY).pk})
        self.assertEqual(self.sign_in(SECRETARY, temp)[1].status_code, 302)

    def test_members_are_managed_here(self):
        mpw = self.with_password(MANAGER)
        c, _ = self.sign_in(MANAGER, mpw)
        c.post("/settings/members/", {"action": "invite", "name": "سارا نیک", "mobile": "09127776655", "role": "agent"})
        m = Member.objects.get(agency=self.agency, mobile="09127776655")
        r = c.post("/settings/members/", {"action": "password", "id": m.pk}, follow=True)
        temp = re.search(r"رمز موقت [^:]+: ([a-z0-9]{10})", r.content.decode()).group(1)
        self.assertEqual(self.sign_in("09127776655", temp)[1].status_code, 302)

    def test_command_creates_an_agency_and_its_manager(self):
        out = io.StringIO()
        call_command("crm_agency", name="املاک آزمون", manager="مدیر آزمون", mobile="09124443322", stdout=out)
        temp = re.search(r"temporary password: (\S+)", out.getvalue()).group(1)
        m = Member.objects.get(mobile="09124443322")
        self.assertEqual((m.role, m.agency.name, m.agency.vumelk_agency_id), (Member.MANAGER, "املاک آزمون", None))
        c, r = self.sign_in("09124443322", temp)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(c.get("/")["Location"], "/accounts/password/")
        out = io.StringIO()
        call_command("crm_agency", reset="09124443322", stdout=out)
        self.assertNotIn(temp, out.getvalue())
        self.assertEqual(self.sign_in("09124443322", temp)[1].status_code, 200)

    def test_vumelk_features_say_the_link_is_not_active(self):
        mpw = self.with_password(MANAGER)
        c, _ = self.sign_in(MANAGER, mpw)
        p = Property.objects.filter(agency=self.agency, ad_status="none").first()
        r = c.post(f"/files/{p.pk}/publish/", follow=True)
        self.assertIn("اتصال به ویوملک هنوز فعال نشده است", r.content.decode())
        p.refresh_from_db()
        self.assertEqual(p.ad_status, "none")
        self.assertIn("اتصال به ویوملک هنوز فعال نشده است", c.get("/wizard/").content.decode())

    def test_queue_and_sync_wait_quietly(self):
        from apps.integrations import outbox
        from apps.integrations.models import OutboundJob
        p = Property.objects.filter(agency=self.agency).first()
        outbox.enqueue("push_ad", p)
        self.assertEqual(outbox.run_due(), 0)
        self.assertTrue(OutboundJob.objects.filter(property=p, done=False).exists())
        out, err = io.StringIO(), io.StringIO()
        call_command("sync_vumelk", stdout=out, stderr=err)
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))

    def test_sign_out(self):
        pw = self.with_password(AGENT)
        c, _ = self.sign_in(AGENT, pw)
        r = c.post("/accounts/logout/")
        self.assertEqual(r["Location"], "/accounts/signed-out/")
        page = c.get("/accounts/signed-out/").content.decode()
        self.assertIn("از CRM خارج شدید", page)
        self.assertNotIn("ویوملک خارج", page)


class LocalAgencyJoinsVumelkTests(CRMTestCase):
    def test_agency_started_locally_takes_its_vumelk_id_on_first_shared_sign_in(self):
        from apps.accounts import sso
        call_command("crm_agency", name="املاک محلی", manager="مدیر محلی", mobile="09124443322", stdout=io.StringIO())
        local_member = Member.objects.get(mobile="09124443322")
        user, member = sso.link_profile({"id": "vm-77", "mobile": "09124443322", "name": "مدیر محلی",
                                         "agency_id": "ag-77", "agency_name": "املاک محلی", "is_agency_owner": True})
        self.assertEqual(member.pk, local_member.pk)
        member.agency.refresh_from_db()
        self.assertEqual(member.agency.vumelk_agency_id, "ag-77")
        self.assertEqual(user.vumelk_user_id, "vm-77")
