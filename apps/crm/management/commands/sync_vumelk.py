"""Catches up with vumelk.ir for every connected agency.

Webhooks keep the CRM current; this is the safety net for deliveries that
never arrived. It asks the platform only for what changed since the previous
run (Agency.vumelk_synced_at, vumelk_visits_synced_at), so it is cheap to run
often:

    */2 * * * * cd /srv/crm && python manage.py sync_vumelk

Per agency it:
- adds members the platform has and the CRM does not;
- refreshes the agency's ads (new site ads wait in «آگهی‌های ویوملک», files
  take the newer public view, status and view/call counts) and asks drafts
  and pending ads for their status directly;
- refreshes visit requests and their calendar events;
- replays stored webhook events that were not applied yet;
- sends queued CRM changes that are due, in case vumelk_worker is down.
"""
from django.conf import settings
from django.core.management.base import BaseCommand

from apps.accounts.models import Agency
from apps.crm.models import Property
from apps.crm.services import ads, visits
from apps.integrations import events, outbox
from apps.integrations.models import WebhookEvent
from apps.integrations.vumelk import VumelkError, ad_to_fields, client, visit_to_fields


class Command(BaseCommand):
    help = "Synchronises members, ads, visit requests and ad statuses with vumelk.ir"

    def add_arguments(self, parser):
        parser.add_argument("--max-pages", type=int, default=50)
        parser.add_argument("--full", action="store_true", help="ignore the last sync time and read everything")

    def handle(self, *args, max_pages=50, full=False, **kw):
        if not settings.VUMELK_LINKED:
            return   # own sign-in, not linked to Vumelk yet: nothing to catch up with
        self.api, self.max_pages, self.full = client(), max_pages, full
        for ag in Agency.objects.filter(vumelk_connected=True).exclude(vumelk_agency_id=None):
            try:
                for m in self.api.members(ag.vumelk_agency_id):
                    events.attach_member(ag, m)
            except VumelkError as e:
                self.stderr.write(f"{ag.name} members: {e}")
            new_ads = self.pull(ag, "vumelk_synced_at", self.api.list_ads,
                                lambda raw: ads.import_ad(ag, raw), lambda raw: ad_to_fields(raw)["updated_at"])
            new_visits = self.pull(ag, "vumelk_visits_synced_at", self.api.list_visits,
                                   lambda raw: visits.upsert(ag, raw), lambda raw: visit_to_fields(raw)["updated_at"])
            refreshed = sum(ads.refresh(p) for p in Property.objects.filter(agency=ag, ad_status__in=("draft", "pending")))
            self.stdout.write(f"{ag.name}: {new_ads} new ads, {new_visits} new visit requests, "
                              f"{refreshed} ad statuses changed")
        replayed = 0
        for ev in WebhookEvent.objects.filter(processed=False).order_by("received_at"):
            try:
                replayed += events.process(ev)
            except Exception as e:
                self.stderr.write(f"event {ev.event_id}: {e}")
        if replayed:
            self.stdout.write(f"{replayed} stored webhook events applied")
        sent = outbox.run_due(limit=200)
        if sent:
            self.stdout.write(f"{sent} queued changes sent")

    def pull(self, ag, cursor, fetch, apply, stamp):
        """Pages through changes since the agency's cursor; returns how many items were new."""
        since = None if self.full else getattr(ag, cursor)
        newest, created = since, 0
        try:
            page, last = 1, 1
            while page <= last and page <= self.max_pages:
                items, last = fetch(ag.vumelk_agency_id, updated_since=since, page=page)
                for raw in items:
                    _, new = apply(raw)
                    created += new
                    at = stamp(raw)
                    if at and (newest is None or at > newest):
                        newest = at
                page += 1
        except VumelkError as e:
            self.stderr.write(f"{ag.name}: {e}")
            return created
        if newest and newest != getattr(ag, cursor):
            setattr(ag, cursor, newest)
            ag.save(update_fields=[cursor])
        return created
