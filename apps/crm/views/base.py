from django.contrib import messages
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme

from apps.crm import fa as F
from apps.crm.models import Contact

PERIODS = [7, 30, 90]
RATE_TIP = "نرخ تبدیل = تعداد قراردادها ÷ تعداد پرونده‌های بسته‌شده در بازه"


def period(request):
    """Selected reporting period (days), remembered per session."""
    p = request.GET.get("period")
    if p and p.isdigit() and int(p) in PERIODS:
        request.session["period"] = int(p)
    return request.session.get("period", 30)


def back(request, default="/"):
    url = request.POST.get("next") or request.META.get("HTTP_REFERER") or default
    if not url_has_allowed_host_and_scheme(url, {request.get_host()}):
        url = default
    return redirect(url)


def toast(request, text, tone="ok", act_url="", act_label="", post=False):
    """A toast for the next page; an optional action link (or POST button)."""
    tags = tone + (f" act|{act_url}|{act_label}|{'post' if post else 'get'}" if act_url else "")
    messages.add_message(request, messages.SUCCESS if tone == "ok" else messages.ERROR, text, extra_tags=tags)


def ajax(request):
    return request.headers.get("x-requested-with") == "XMLHttpRequest" or "application/json" in request.headers.get("accept", "")


def ok(**data):
    return JsonResponse({"ok": True, **data})


def fail(msg, status=400):
    return JsonResponse({"ok": False, "error": msg}, status=status)


def valid_mobile(m):
    m = F.to_en(m or "").strip()
    return len(m) == 11 and m.startswith("09") and m.isdigit()


def find_or_create_contact(agency, name, mobile, member=None, personal=False):
    """The agency's contact for a mobile number, created if new.

    personal=True files a new contact as `member`'s own client. A personal
    client of another consultant that reaches the agency through another
    channel becomes a shared contact, and that consultant is told so."""
    mobile = F.to_en(mobile).strip()
    c = Contact.objects.filter(agency=agency, mobile=mobile).first()
    if c:
        if c.personal_of_id and member and c.personal_of_id != member.pk:
            from apps.crm.models import Notification
            Notification.objects.create(agency=agency, member=c.personal_of, tone="amber",
                                        text=f"مشتری شخصی شما «{c.name}» از مسیر دیگری در آژانس ثبت شد و دیگر شخصی نیست",
                                        url=f"/contacts/{c.pk}/")
            c.personal_of = None
            c.save(update_fields=["personal_of"])
        return c, False
    parts = (name or "").strip().split()
    return Contact.objects.create(agency=agency, first=parts[0] if parts else "بی‌نام", last=" ".join(parts[1:]),
                                  mobile=mobile, personal_of=member if personal and member else None), True


def roles_of(contact):
    r = []
    if contact.owned.exists():
        r.append("مالک")
    if contact.demands.exists():
        r.append("متقاضی")
    from apps.crm.models import Lead
    if Lead.objects.filter(agency=contact.agency, mobile=contact.mobile).exists():
        r.append("سرنخ")
    return r


ROLE_TONE = {"مالک": "green", "متقاضی": "info", "سرنخ": "amber", "معرف": "purple", "همکار": "purple"}


def period_stats(agency, days, agent=None):
    from datetime import timedelta

    from django.utils import timezone

    from apps.crm.models import Case
    since = timezone.now() - timedelta(days=days)
    qs = Case.objects.filter(agency=agency, closed_at__gte=since, stage__in=["contract", "closed"])
    if agent:
        qs = qs.filter(agent=agent)
    closed = qs.count()
    k = qs.filter(stage="contract").count()
    return {"closed": closed, "contracts": k, "rate": round(100 * k / closed) if closed else 0}


class _TelRedirect(HttpResponseRedirect):
    allowed_schemes = ["tel", "sms"]


def dial(request, mobile):
    """Ends a one-click call action: JS gets the tel: link as JSON, plain forms get a redirect."""
    if ajax(request):
        return JsonResponse({"ok": True, "tel": f"tel:{mobile}"})
    return _TelRedirect(f"tel:{mobile}")


def csv_writer(resp):
    """csv.writer whose text cells cannot run as a formula in Excel: a cell that
    starts with = + - @ (a name or note typed by anyone) gets a leading quote."""
    import csv

    w = csv.writer(resp)

    def cell(v):
        return "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r") else v

    class Writer:
        def writerow(self, row):
            return w.writerow([cell(v) for v in row])

    return Writer()

