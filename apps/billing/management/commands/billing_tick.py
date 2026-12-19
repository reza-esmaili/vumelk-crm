"""Run every few minutes from cron: settles open payments and sends reminders.

*/10 * * * *  python manage.py billing_tick
"""
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.accounts.models import Agency
from apps.billing import payments, services
from apps.billing.models import BillingConfig, Period
from apps.integrations.sms import gateway as sms


def _notify(agency, text, dedupe, url="/billing/"):
    if services.log(agency, "reminder", text, dedupe=dedupe) is None:
        return False
    from apps.crm.models import Notification
    for m in services.managers(agency):
        Notification.objects.create(agency=agency, member=m, tone="amber", text=text, url=url)
        if m.mobile:
            sms().send(m.mobile, f"CRM ویوملک: {text}")
    return True


def remind(now=None):
    now = now or timezone.now()
    cfg = BillingConfig.get()
    sent = 0
    for agency in Agency.objects.filter(billing_periods__isnull=False).distinct():
        st = services.state(agency, now)
        end = st.ends_at
        tag = f"{agency.pk}:{end:%Y%m%d%H%M}" if end else ""
        if st.code in (services.TRIALING, services.ACTIVE):
            what = "دوره آزمایشی" if st.code == services.TRIALING else "اشتراک"
            for d in sorted(cfg.reminders):
                if st.days_left <= d:
                    sent += _notify(agency, f"{st.days_left} روز تا پایان {what} آژانس باقی است.", f"rem:{tag}:{d}")
                    break
        elif st.code == services.GRACE:
            sent += _notify(agency, f"اشتراک آژانس تمام شد؛ {cfg.grace_days} روز مهلت تمدید دارید.", f"grace:{tag}")
            if st.grace_days_left <= 1:
                sent += _notify(agency, "فردا CRM آژانس فقط‌خواندنی می‌شود؛ اشتراک را تمدید کنید.", f"grace-last:{tag}")
        elif st.code == services.EXPIRED:
            sent += _notify(agency, "اشتراک آژانس منقضی شد و CRM فقط‌خواندنی است.", f"expired:{tag}")
            if cfg.retention_days and now > st.grace_ends_at + timedelta(days=cfg.retention_days):
                services.log(agency, "retention", f"{cfg.retention_days} روز از انقضا گذشته؛ درباره نگه‌داری داده تصمیم بگیرید.",
                             dedupe=f"retention:{tag}")
    return sent


class Command(BaseCommand):
    help = "Settles open subscription payments and sends renewal reminders."

    def handle(self, *args, **opts):
        n = payments.reconcile()
        r = remind()
        self.stdout.write(f"payments settled: {n} · reminders: {r}")
