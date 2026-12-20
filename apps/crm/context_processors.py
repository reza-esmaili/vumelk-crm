import os

from django.conf import settings

from apps.accounts.models import Member
from apps.crm.services.access import can_see, level, perms
from apps.crm.services.routing import assign_q as routing_q

NAV = [
    # daily work first: today's tasks, buyers and tenants, open cases; then inventory, marketing and admin
    ("home", "خانه", "/", "home"),
    ("calendar", "تقویم", "/calendar/", "cal"),
    ("demands", "متقاضیان", "/demands/", "target"),
    ("cases", "پرونده‌ها", "/cases/", "kanban"),
    ("leads", "سرنخ‌ها", "/leads/", "inbox"),
    ("files", "فایل‌های ملک", "/files/", "building"),
    ("contacts", "مخاطبان", "/contacts/", "users"),
    ("ads", "آگهی‌های ویوملک", "/ads/", "monitor"),
    ("prospects", "آگهی دیوار و شیپور", "/prospects/", "phone"),
    ("network", "شبکه همکاران", "/network/", "swap"),
    ("contracts", "قراردادها", "/contracts/", "file"),
    ("reports", "گزارش‌ها", "/reports/", "chart"),
    ("access", "سوابق دسترسی", "/access/", "shield"),
    ("billing", "اشتراک", "/billing/", "wallet"),
    ("settings", "تنظیمات", "/settings/", "gear"),
]
# Four places fit at the bottom of a phone; «بیشتر» opens every section, since the side menu is gone there.
MOBILE_NAV = [("home", "خانه", "/", "home"), ("leads", "سرنخ", "/leads/", "inbox"), ("quick", "", "", "plus"),
              ("files", "فایل‌ها", "/files/", "building"), ("more", "بیشتر", "", "menu")]


ASSETS = ("css/app.css", "js")  # a file, or a folder whose files all count
_asset_v = None


def _mtimes(path):
    if os.path.isdir(path):
        for root, _dirs, files in os.walk(path):
            for name in files:
                yield int(os.path.getmtime(os.path.join(root, name)))
    elif path:
        yield int(os.path.getmtime(path))


def assets(request):
    """A version for the CSS/JS URLs (?v=…), so a browser fetches them again as soon
    as any of them changes instead of running a cached copy. In production the
    manifest storage already puts a hash in the file name."""
    global _asset_v
    if _asset_v is None or settings.DEBUG:
        from django.contrib.staticfiles import finders
        stamps = [m for a in ASSETS for m in _mtimes(finders.find(a))]
        _asset_v = format(max(stamps or [0]), "x")
    return {"asset_v": _asset_v}


def _section(path):
    if path == "/":
        return "home"
    seg = path.strip("/").split("/")[0]
    return {"files": "files", "demands": "demands"}.get(seg, seg)


def my_notifications(member):
    from apps.crm.models import Notification
    return Notification.objects.filter(agency=member.agency).filter(member__isnull=True) | \
        Notification.objects.filter(agency=member.agency, member=member)


def counts(member):
    """The numbers on the nav badges and the bell; /live/ sends the same."""
    from apps.crm.models import Lead
    from apps.crm.services.network import pending_count
    from apps.crm.services.visits import for_member
    leads = Lead.objects.filter(agency=member.agency, status="open")
    if level(member, "leads") == "assigned":
        leads = leads.filter(assignee=member, answered=False)
    else:
        leads = leads.filter(assignee__isnull=True)
    return {"leads": leads.count(),
            "ads": for_member(member).filter(status="new").count(),
            "network": pending_count(member) if can_see(member, "network") else 0,
            "unread": my_notifications(member).filter(read=False).count()}


def shell(request):
    member = getattr(request, "member", None)
    if not member:
        return {"mock": settings.VUMELK["MODE"] == "mock"}
    from apps.crm.models import Property

    cur = _section(request.path)
    c = counts(member)
    nav = []
    for key, label, href, icon in NAV:
        if not can_see(member, key) or (key == "billing" and not member.is_manager):
            continue
        nav.append({"key": key, "label": label, "href": href, "icon": icon, "on": key == cur,
                    "badge": c.get(key, 0)})
    mnav = []
    shown = {x[0] for x in MOBILE_NAV}
    for key, label, href, icon in MOBILE_NAV:
        mnav.append({"key": key, "label": label, "href": href, "icon": icon,
                     "on": key == cur or (key == "more" and cur not in shown),
                     "badge": sum(n["badge"] for n in nav if n["key"] not in shown) if key == "more" else 0})
    sync_err = Property.objects.filter(agency=member.agency, sync_error=True).exists()
    ctx = {
        "me": member,
        "perm": perms(member),
        "can_route": routing_q(member),
        "nav": nav,
        "mnav": mnav,
        "section": cur,
        "unread": c["unread"],
        "live_v": member.agency.live_version,
        "live_n": my_notifications(member).order_by("-id").values_list("id", flat=True).first() or 0,
        "sync_err": sync_err,
        "mock": settings.VUMELK["MODE"] == "mock",
        "local_sign_in": settings.LOCAL_SIGN_IN,
        "vumelk_linked": settings.VUMELK_LINKED,
        "panel_url": settings.VUMELK["PANEL_URL"],
    }
    if settings.DEMO_TOOLS:
        ctx["demo_members"] = Member.objects.filter(agency=member.agency, user__isnull=False, active=True)
    return ctx
