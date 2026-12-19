"""Pages for «no access» and «not found», in the CRM's own look.

Most screens hide what a member may not see by filtering the queryset, so
opening someone else's file by its address ends in a 404. When the record is
there in the agency, the member is told it is outside their access instead of
being told it does not exist. A section closed by the access table raises
PermissionDenied with the section's name, which picks the wording.

The middleware answers these itself, so the page is the same with DEBUG on
or off; handler403/handler404 cover what happens outside the CRM's views.
"""
import re
from urllib.parse import urlsplit

from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.template.response import TemplateResponse

from apps.accounts.models import Member

# addresses of single records, and what to call them. Contacts are left out:
# the only ones hidden are other consultants' personal clients, whose very
# existence stays private, so they are simply not found.
RECORDS = {
    "files": ("property", "فایل ملک", "این فایل ملک"),
    "demands": ("demand", "فایل متقاضی", "این فایل متقاضی"),
    "cases": ("case", "پرونده", "این پرونده"),
}
RECORD_PATH = re.compile(r"^/(%s)/(\d+)/" % "|".join(RECORDS))


def _model(kind):
    from apps.crm import models as m
    return {"property": m.Property, "demand": m.Demand, "case": m.Case}[kind]


def _section_label(key):
    from apps.crm.context_processors import NAV
    from apps.crm.services.access import PERMISSIONS
    return dict((k, label) for k, label, *_ in NAV).get(key) or dict((k, label) for k, label, _ in PERMISSIONS).get(key)


def _denied_copy(reason, role):
    """(title, text) for a PermissionDenied raised with this reason."""
    if reason == "manager":
        return ("این بخش مخصوص مدیر آژانس است",
                "تنظیمات آژانس، اعضا و سطح دسترسی‌ها فقط با حساب مدیر آژانس قابل مشاهده و تغییر است.")
    if reason == "edit":
        return ("اجازه ویرایش این مورد را ندارید",
                f"ویرایش این مورد برای نقش «{role}» باز نیست یا فقط از مسئول خود آن برمی‌آید. دیدن آن همچنان ممکن است.")
    if reason == "export":
        return ("اجازه گرفتن خروجی ندارید",
                f"خروجی گرفتن از اطلاعات آژانس برای نقش «{role}» در جدول دسترسی فعال نیست.")
    label = _section_label(reason)
    if label:
        return (f"دسترسی به «{label}» برای شما فعال نیست",
                f"این بخش در جدول دسترسی آژانس برای نقش «{role}» بسته است.")
    return ("اجازه انجام این کار را ندارید",
            f"این کار در جدول دسترسی آژانس برای نقش «{role}» فعال نیست.")


def _context(request, status, title, text, back_list=None):
    me = getattr(request, "member", None)
    manager = None
    if me and not me.is_manager:
        manager = Member.objects.filter(agency=me.agency, role=Member.MANAGER, active=True).order_by("id").first()
    ref = request.META.get("HTTP_REFERER", "")
    same_site = ref and urlsplit(ref).netloc == request.get_host() and urlsplit(ref).path != request.path
    return {"status": status, "title": title, "text": text, "path": request.path, "manager": manager,
            "back": ref if same_site else "", "back_list": back_list,
            "denied": status == 403, "bare": me is None}


def render_error(request, status, title, text, back_list=None):
    if request.headers.get("x-requested-with") == "XMLHttpRequest" or "application/json" in request.headers.get("accept", ""):
        return JsonResponse({"ok": False, "error": title}, status=status)
    ctx = _context(request, status, title, text, back_list)
    resp = TemplateResponse(request, "errors/bare.html" if ctx["bare"] else "errors/page.html", ctx, status=status)
    resp.render()
    resp.friendly = True
    return resp


NOT_FOUND = ("صفحه‌ای که دنبالش هستید پیدا نشد",
             "ممکن است نشانی را اشتباه وارد کرده باشید، یا این مورد حذف یا به آژانس دیگری منتقل شده باشد.")


def not_found_response(request):
    """A record the member may not see says so; anything else is simply not found."""
    me = getattr(request, "member", None)
    m = RECORD_PATH.match(request.path)
    if me and m:
        kind, label, this = RECORDS[m.group(1)]
        if _model(kind).objects.filter(agency=me.agency, pk=int(m.group(2))).exists():
            from apps.crm.services.access import can_see
            back = (f"/{m.group(1)}/", f"رفتن به {_section_label(m.group(1)) or label}") if can_see(me, m.group(1)) else None
            return render_error(request, 403, f"{this} در محدوده دسترسی شما نیست",
                                f"{this} در آژانس ثبت شده است، اما سطح دسترسی نقش «{me.get_role_display()}» اجازه دیدن آن را "
                                f"نمی‌دهد؛ معمولاً چون به همکار دیگری سپرده شده یا شخصی است.", back)
    return render_error(request, 404, *NOT_FOUND)


def denied_response(request, reason=""):
    me = getattr(request, "member", None)
    role = me.get_role_display() if me else "شما"
    return render_error(request, 403, *_denied_copy(reason, role))


class FriendlyErrorsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        # an address no view answers (Django's own 404, with DEBUG on a technical page)
        if (response.status_code == 404 and getattr(request, "member", None) and not getattr(response, "friendly", False)
                and "text/html" in response.get("Content-Type", "")):
            return not_found_response(request)
        return response

    def process_exception(self, request, exc):
        if not getattr(request, "member", None):
            return None
        if isinstance(exc, PermissionDenied):
            return denied_response(request, str(exc.args[0]) if exc.args else "")
        if isinstance(exc, Http404):
            return not_found_response(request)
        return None


def handler404(request, exception=None):
    return not_found_response(request)


def handler403(request, exception=None):
    return denied_response(request, str(exception.args[0]) if exception is not None and exception.args else "")
