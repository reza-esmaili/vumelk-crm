"""SMS templates with variables and sending through the configured gateway.
Every SMS to a case contact is also recorded as an «sms» activity on the case."""
import re

from django.conf import settings
from django.utils import timezone

from apps.crm import fa as F
from apps.crm.models import Activity, SmsMessage, SmsTemplate

VAR_RE = re.compile(r"\{(نام|فایل|مشاور|تاریخ|ساعت|لینک)\}")


def ad_link(prop):
    if prop and prop.ad_id:
        return settings.VUMELK["AD_LINK"].format(ad_id=prop.ad_id)
    return ""


def variables(contact=None, prop=None, member=None, at=None):
    return {
        "نام": contact.first if contact else "",
        "فایل": prop.title if prop else "",
        "مشاور": member.name if member else "",
        "تاریخ": F.rel(at) if at else "",
        "ساعت": F.hm(at) if at else "",
        "لینک": ad_link(prop),
    }


def fill(body, values):
    return VAR_RE.sub(lambda m: values.get(m.group(1), ""), body or "")


def send(agency, to, body, member=None, case=None, template=""):
    from apps.integrations.sms import gateway

    msg = SmsMessage.objects.create(agency=agency, to=to, body=body, template=template, case=case, sent_by=member)
    ok, provider_id = gateway().send(to, body)
    msg.status = "sent" if ok else "failed"
    msg.provider_id = provider_id or ""
    msg.save(update_fields=["status", "provider_id"])
    if case:
        Activity.objects.create(agency=agency, case=case, agent=case.agent, type="sms", at=timezone.now(), duration=5,
                                status="done", title="پیامک" + (f" · {template_label(agency, template)}" if template else ""),
                                note=body)
    return msg


def template_label(agency, key):
    t = SmsTemplate.objects.filter(agency=agency, key=key).first()
    return t.label if t else key


def send_template(agency, key, contact, prop=None, case=None, member=None, at=None, auto=False):
    """Sends a template if it exists (and, for automatic events, is switched on)."""
    t = SmsTemplate.objects.filter(agency=agency, key=key).first()
    if not t or (auto and not t.on) or not contact:
        return None
    body = fill(t.body, variables(contact, prop, member or (case.agent if case else None), at))
    return send(agency, contact.mobile, body, member=member, case=case, template=key)
