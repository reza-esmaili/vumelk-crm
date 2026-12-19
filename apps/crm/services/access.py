"""Who sees and does what, per role.

The manager of an agency edits the levels of the other two roles in
«تنظیمات · جدول دسترسی» (stored in AgencySettings.permissions). The manager
role itself always has every permission, so an agency can never lock itself
out, and agency settings stay editable by the manager only.

Each permission has a few levels, from the most limited to full access;
DEFAULTS are the rules the CRM was designed with.

Personal files («شخصی مشاور») sit outside the table: the consultant's own
long-standing clients are visible to that consultant only, the manager
included. Others learn only that a matching file exists (see matching and
routing), and work on it through a co-brokering request.
"""
from django.core.exceptions import PermissionDenied
from django.db.models import Q

from apps.accounts.models import Member
from apps.crm.models import AccessLog, Activity, Case, Contact, Contract, Demand, Lead, Property, Prospect

PERMISSIONS = [
    ("files", "دیدن فایل‌های ملک", [("own", "فقط فایل‌های خود"), ("shared", "خود + سطح آژانس"), ("all", "همه")]),
    ("files_edit", "ثبت و ویرایش فایل ملک", [("none", "—"), ("own", "فایل‌های خود"), ("all", "همه")]),
    ("owner_phone", "دیدن شماره کامل مالک", [("masked", "همیشه پوشیده"), ("reason", "با ثبت دلیل")]),
    ("leads", "سرنخ‌ها", [("assigned", "سرنخ‌های تخصیص‌یافته"), ("all", "همه")]),
    ("lead_assign", "تخصیص سرنخ به مشاور", [("no", "—"), ("yes", "✓")]),
    ("demands", "متقاضیان", [("own", "متقاضیان خود"), ("all", "همه")]),
    ("cases", "پرونده‌ها", [("none", "—"), ("own", "پرونده‌های خود"), ("all", "همه")]),
    ("activities", "تقویم و فعالیت‌ها", [("inspection", "فقط بازدید کارشناسی"), ("own", "فعالیت‌های خود"), ("all", "همه")]),
    ("contracts", "قراردادها", [("none", "—"), ("own", "قراردادهای خود"), ("all", "همه")]),
    ("ads", "آگهی‌های ویوملک", [("own", "آگهی‌های خود"), ("all", "همه")]),
    ("prospects", "آگهی دیوار و شیپور", [("own", "موارد خود"), ("all", "همه")]),
    ("visit_reply", "پاسخ به درخواست بازدید", [("no", "—"), ("yes", "✓")]),
    ("reports", "گزارش‌ها", [("no", "—"), ("yes", "✓")]),
    ("access_log", "سوابق دسترسی", [("no", "—"), ("yes", "✓")]),
    ("export", "خروجی اکسل", [("no", "—"), ("yes", "با کد تأیید")]),
    ("network", "شبکه همکاران", [("none", "—"), ("view", "فقط دیدن"), ("request", "دیدن و درخواست همکاری")]),
]
LEVELS = {key: [k for k, _ in opts] for key, _, opts in PERMISSIONS}
EDITABLE_ROLES = [Member.AGENT, Member.SECRETARY]
DEFAULTS = {
    Member.AGENT: {"files": "shared", "files_edit": "own", "owner_phone": "reason", "leads": "assigned",
                   "lead_assign": "no", "demands": "own", "cases": "own", "activities": "own", "contracts": "none",
                   "ads": "own", "prospects": "own", "visit_reply": "yes", "reports": "no", "access_log": "no", "export": "no",
                   "network": "request"},
    Member.SECRETARY: {"files": "all", "files_edit": "all", "owner_phone": "masked", "leads": "all",
                       "lead_assign": "yes", "demands": "all", "cases": "none", "activities": "inspection",
                       "contracts": "none", "ads": "all", "prospects": "all", "visit_reply": "no", "reports": "no", "access_log": "no",
                       "export": "no", "network": "view"},
}
FULL = {key: levels[-1] for key, levels in LEVELS.items()}
# Fixed by the platform, not by the agency: contracts are registered on Vumelk by the
# agency manager and only the manager sees them here (agents and secretaries never do).
LOCKED = {"contracts": "none"}
# Nav sections that depend on a permission; the rest are open to every role.
SECTIONS = {"cases": ("cases", "none"), "contracts": ("contracts", "none"), "reports": ("reports", "no"),
            "access": ("access_log", "no"), "network": ("network", "none")}


def role_levels(agency, role):
    """The effective levels of a role in an agency (stored choices over the defaults)."""
    if role == Member.MANAGER:
        return dict(FULL)
    stored = (agency.settings.permissions or {}).get(role, {}) if hasattr(agency, "settings") else {}
    out = dict(DEFAULTS[role])
    out.update({k: v for k, v in stored.items() if k in LEVELS and v in LEVELS[k]})
    out.update(LOCKED)
    return out


def perms(member):
    """Levels of this member, computed once per request."""
    if getattr(member, "_perms", None) is None:
        member._perms = role_levels(member.agency, member.role)
    return member._perms


def level(member, key):
    return perms(member)[key]


def save_role_levels(agency, role, levels):
    """Stores a role's levels; returns the labels of the permissions that changed."""
    current = role_levels(agency, role)
    clean = {k: v for k, v in levels.items() if k in LEVELS and v in LEVELS[k] and k not in LOCKED}
    changed = [label for key, label, _ in PERMISSIONS if key in clean and clean[key] != current[key]]
    st = agency.settings
    st.permissions = {**(st.permissions or {}), role: {**current, **clean}}
    st.save(update_fields=["permissions"])
    return changed


def reset_role_levels(agency):
    st = agency.settings
    st.permissions = {}
    st.save(update_fields=["permissions"])


def can_see(member, section):
    rule = SECTIONS.get(section)
    return not rule or level(member, rule[0]) != rule[1]


def require(member, section):
    if not can_see(member, section):
        raise PermissionDenied(section)


def require_manager(member):
    if not member.is_manager:
        raise PermissionDenied("manager")


def can_export(member):
    return level(member, "export") == "yes"


def others_personal(member):
    return Q(visibility="personal") & ~Q(agent=member)


def properties(member):
    qs = Property.objects.filter(agency=member.agency).select_related("city", "neighborhood", "owner", "agent")
    qs = qs.exclude(others_personal(member))
    lv = level(member, "files")
    if lv == "own":
        return qs.filter(agent=member)
    if lv == "shared":
        return qs.filter(Q(agent=member) | ~Q(visibility="private"))
    return qs


def can_private(member, prop):
    """Private parts of a file (exact address, floor price): whoever may edit every file, or the file's own agent."""
    if prop.visibility == "personal":
        return prop.agent_id == member.id
    return level(member, "files_edit") == "all" or prop.agent_id == member.id


def can_edit_property(member, prop):
    if prop.visibility == "personal":
        return prop.agent_id == member.id
    lv = level(member, "files_edit")
    return lv == "all" or (lv == "own" and prop.agent_id == member.id)


def contacts(member):
    """Contacts this member may see: everyone's but other consultants' personal clients."""
    return Contact.objects.filter(agency=member.agency).exclude(Q(personal_of__isnull=False) & ~Q(personal_of=member))


def prospects(member):
    qs = Prospect.objects.filter(agency=member.agency).select_related("agent", "neighborhood", "property")
    return qs.filter(agent=member) if level(member, "prospects") == "own" else qs


def can_create_property(member):
    return level(member, "files_edit") != "none"


def can_reveal(member):
    return level(member, "owner_phone") == "reason"


def can_assign_leads(member):
    return level(member, "lead_assign") == "yes"


def can_reply_visits(member):
    return level(member, "visit_reply") == "yes"


def cases(member):
    qs = Case.objects.filter(agency=member.agency).select_related("demand__contact", "property__neighborhood", "agent")
    lv = level(member, "cases")
    if lv == "none":
        return qs.none()
    return qs.filter(agent=member) if lv == "own" else qs


def activities(member):
    qs = Activity.objects.filter(agency=member.agency).select_related("case__demand__contact", "property", "agent")
    lv = level(member, "activities")
    if lv == "own":
        return qs.filter(agent=member)
    if lv == "inspection":
        return qs.filter(type="inspection")
    return qs


def leads(member):
    qs = Lead.objects.filter(agency=member.agency).select_related("property", "assignee")
    if level(member, "leads") == "assigned":
        return qs.filter(assignee=member)
    return qs


def demands(member):
    qs = Demand.objects.filter(agency=member.agency).select_related("contact", "agent")
    if level(member, "demands") == "own":
        return qs.filter(agent=member)
    return qs


def contracts(member):
    qs = Contract.objects.filter(agency=member.agency).select_related(
        "case__demand__contact", "case__property", "case__agent"
    ).prefetch_related("shares__member")
    if level(member, "contracts") == "own":
        return qs.filter(Q(case__agent=member) | Q(shares__member=member)).distinct()
    return qs


def log(member, action, target, reason=""):
    return AccessLog.objects.create(agency=member.agency, member=member, action=action, target=target, reason=reason)
