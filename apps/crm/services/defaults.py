"""Default per-agency configuration, created the first time an agency is used."""
from apps.crm.models import ActivityType, AgencySettings, LeadSource, PipelineStage, SmsTemplate

DEFAULT_STAGES = [("new", "جدید", "info"), ("follow", "پیگیری", "amber"),
                  ("visit", "بازدید حضوری", "green"), ("negotiate", "مذاکره", "purple")]

# Where buyers, tenants and owners come from. Used for leads, demands and property files alike.
DEFAULT_SOURCES = [("vumelk", "ویوملک", "green", "home", True), ("walkin", "مراجعه حضوری", "purple", "users", False),
                   ("phone", "تماس تلفنی", "info", "phone", False), ("referral", "معرفی", "amber", "repeat", False),
                   ("divar", "دیوار", "red", "building", False), ("sheypoor", "شیپور", "info", "building", False),
                   ("social", "شبکه‌های اجتماعی", "purple", "msg", False), ("sign", "تابلو ملک", "neutral", "pin", False),
                   ("colleague", "آژانس همکار", "amber", "users", False), ("personal", "مشتری شخصی مشاور", "green", "spark", False)]

DEFAULT_ACT_TYPES = [("call", "تماس", True), ("follow", "پیگیری", True), ("visit", "بازدید حضوری", True),
                     ("inspection", "بازدید کارشناسی", True), ("negotiate", "مذاکره", True),
                     ("note", "یادداشت", True), ("sms", "پیامک", True)]

DEFAULT_SMS = [
    ("vconfirm", "تأیید بازدید", "خودکار · هنگام تنظیم بازدید",
     "{نام} عزیز، بازدید «{فایل}» برای {تاریخ} ساعت {ساعت} هماهنگ شد. {مشاور} · ویوملک"),
    ("vremind", "یادآوری بازدید", "خودکار · ۲ ساعت قبل", "یادآوری: امروز ساعت {ساعت} بازدید «{فایل}»."),
    ("vchange", "تغییر یا لغو بازدید", "خودکار · جابه‌جایی در تقویم",
     "{نام} عزیز، زمان بازدید «{فایل}» به {تاریخ} ساعت {ساعت} تغییر کرد."),
    ("follow", "پیگیری", "دستی", "{نام} عزیز، درباره «{فایل}» خبر تازه‌ای دارم. {مشاور} · ویوملک"),
    ("offer", "معرفی فایل", "دستی · از تطبیق‌ها", "{نام} عزیز، این ملک با خواسته شما همخوان است: «{فایل}» {لینک}"),
    ("contract", "ثبت قرارداد", "خودکار · پس از ثبت قرارداد", "{نام} عزیز، قرارداد «{فایل}» ثبت شد. تبریک! ویوملک"),
    ("assign", "تخصیص سرنخ به مشاور", "خودکار · به مشاور", "سرنخ جدید «{نام}» به شما تخصیص یافت. ویوملک CRM"),
]


def ensure_agency_defaults(agency):
    settings_obj, created = AgencySettings.objects.get_or_create(agency=agency)
    if not agency.stages.exists():
        PipelineStage.objects.bulk_create(
            PipelineStage(agency=agency, key=k, label=l, tone=t, order=i) for i, (k, l, t) in enumerate(DEFAULT_STAGES)
        )
    # Sources added in later versions reach existing agencies too; a source the agency deleted stays deleted.
    have = set(agency.lead_sources.values_list("key", flat=True))
    LeadSource.objects.bulk_create(
        LeadSource(agency=agency, key=k, label=l, tone=t, icon=ic, system=s) for k, l, t, ic, s in DEFAULT_SOURCES if k not in have
    )
    if not agency.activity_types.exists():
        ActivityType.objects.bulk_create(ActivityType(agency=agency, key=k, label=l, system=s) for k, l, s in DEFAULT_ACT_TYPES)
    if not agency.sms_templates.exists():
        SmsTemplate.objects.bulk_create(
            SmsTemplate(agency=agency, key=k, label=l, event=e, body=b) for k, l, e, b in DEFAULT_SMS
        )
    return settings_obj
