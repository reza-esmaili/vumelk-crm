"""Time-based automation. Run every 5–10 minutes from cron:

    */10 * * * * cd /srv/crm && python manage.py send_reminders

- «یادآوری بازدید» SMS to the customer about 2 hours before a planned visit
  (if the template is switched on);
- a notification to the agent for each visit due today and each follow-up
  that became overdue.
"""
import datetime as dt

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.crm import fa as F
from apps.crm.models import Activity, Notification
from apps.crm.services import sms


class Command(BaseCommand):
    help = "Sends visit reminders and due/overdue notifications"

    def handle(self, *args, **kw):
        now = timezone.now()
        sent = notified = 0
        visits = Activity.objects.filter(type="visit", status="planned", reminded=False,
                                         at__gt=now, at__lte=now + dt.timedelta(hours=2)).select_related("case__demand__contact", "case__property", "agent")
        for a in visits:
            if a.case_id and sms.send_template(a.agency, "vremind", a.case.demand.contact, prop=a.case.property,
                                               case=a.case, member=a.agent, at=a.at, auto=True):
                sent += 1
            Notification.objects.create(agency=a.agency, member=a.agent, tone="amber",
                                        text=f"بازدید امروز {F.hm(a.at)} · " + (a.case.demand.contact.name if a.case_id else a.title),
                                        url=f"/cases/{a.case_id}/" if a.case_id else "/calendar/?mode=agenda")
            a.reminded = True
            a.save(update_fields=["reminded"])
            notified += 1
        overdue = Activity.objects.filter(type__in=["follow", "call"], status="planned", reminded=False, at__lt=now,
                                          case__isnull=False).select_related("case__demand__contact", "agent")
        for a in overdue:
            Notification.objects.create(agency=a.agency, member=a.agent, tone="red",
                                        text=f"پیگیری عقب‌افتاده: {a.case.demand.contact.name}", url=f"/cases/{a.case_id}/")
            a.reminded = True
            a.save(update_fields=["reminded"])
            notified += 1
        self.stdout.write(f"{sent} reminder SMS, {notified} notifications")
