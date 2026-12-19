"""Codes of documents (F-2066, D-087, …), in the format each agency sets
under Settings › «کدگذاری اسناد».

A code is: prefix, separator, the Jalali year (optional), separator, number.
The number comes from a counter per agency, kind and pattern, so changing
the prefix or adding the year starts a new sequence at «start», and a code
with the year starts again from «start» each new year. Codes already given
never change. A number already taken in the agency (from an older format)
is skipped.
"""
import re

import jdatetime
from django.db import transaction
from django.db.models.signals import pre_save
from django.utils import timezone

KINDS = [("property", "فایل ملک"), ("demand", "فایل متقاضی"), ("case", "پرونده"), ("contract", "قرارداد"),
         ("contact", "مخاطب"), ("lead", "سرنخ")]
# the codes the CRM gave before they could be set, so nothing changes until a manager changes it
DEFAULTS = {
    "property": {"prefix": "F", "sep": "-", "year": "", "digits": 0, "start": 2041},
    "demand": {"prefix": "D", "sep": "-", "year": "", "digits": 3, "start": 87},
    "case": {"prefix": "C", "sep": "-", "year": "", "digits": 0, "start": 300},
    "contract": {"prefix": "K", "sep": "-", "year": "", "digits": 0, "start": 1},
    "contact": {"prefix": "P", "sep": "", "year": "", "digits": 0, "start": 101},
    "lead": {"prefix": "L", "sep": "", "year": "", "digits": 0, "start": 900},
}
SEPS = [("-", "-"), ("/", "/"), ("_", "_"), ("", "بدون")]
YEARS = [("", "بدون"), ("yy", "۰۵"), ("yyyy", "۱۴۰۵")]
DIGITS = [(0, "آزاد"), (3, "۰۰۱"), (4, "۰۰۰۱"), (5, "۰۰۰۰۱"), (6, "۰۰۰۰۰۱")]
PREFIX_RE = re.compile(r"^[A-Za-z؀-ۿ]{0,6}$")
MAX_START = 9_999_999


def _settings(agency):
    from apps.crm.models import AgencySettings
    s = AgencySettings.objects.filter(agency=agency).only("numbering").first()
    return (s.numbering if s else None) or {}


def rule(agency, kind):
    return {**DEFAULTS[kind], **(_settings(agency).get(kind) or {})}


def rules(agency):
    saved = _settings(agency)
    return {k: {**DEFAULTS[k], **(saved.get(k) or {})} for k, _ in KINDS}


def year_part(r, today=None):
    if not r.get("year"):
        return ""
    y = str(jdatetime.date.fromgregorian(date=today or timezone.localdate()).year)
    return y[-2:] if r["year"] == "yy" else y


def scope(r, today=None):
    """Everything before the number: «F-», «F-1405-», «L»."""
    y = year_part(r, today)
    return r["prefix"] + (r["sep"] if r["prefix"] else "") + (y + r["sep"] if y else "")


def render(r, n, today=None):
    return scope(r, today) + str(n).zfill(int(r.get("digits") or 0))


def preview(r, today=None):
    return render(r, int(r.get("start") or 1), today)


def _model(kind):
    from apps.crm import models as m
    return {"property": m.Property, "demand": m.Demand, "case": m.Case, "contract": m.Contract,
            "contact": m.Contact, "lead": m.Lead}[kind]


def next_code(agency, kind, today=None):
    """Takes the next number for this kind of document and returns its code."""
    from apps.crm.models import CodeCounter
    r = rule(agency, kind)
    sc = scope(r, today)
    model = _model(kind)
    with transaction.atomic():
        counter, _ = CodeCounter.objects.select_for_update().get_or_create(agency=agency, kind=kind, scope=sc)
        n = max(counter.last + 1, int(r.get("start") or 1))
        while model.objects.filter(agency=agency, code=render(r, n, today)).exists():
            n += 1
        counter.last = n
        counter.save(update_fields=["last"])
    return render(r, n, today)


def clean(post):
    """{kind: rule} from the settings form, and the problems found (kind → message)."""
    out, errors = {}, {}
    for kind, label in KINDS:
        prefix = (post.get(f"{kind}__prefix") or "").strip()
        sep = post.get(f"{kind}__sep", "")
        year = post.get(f"{kind}__year", "")
        try:
            digits = int(post.get(f"{kind}__digits") or 0)
            start = int(_en(post.get(f"{kind}__start") or "1"))
        except ValueError:
            errors[kind] = f"شماره شروع {label} باید عدد باشد"
            continue
        if not PREFIX_RE.match(prefix):
            errors[kind] = f"پیشوند {label} فقط حرف فارسی یا انگلیسی و حداکثر ۶ حرف است"
        elif sep not in dict(SEPS) or year not in dict(YEARS) or digits not in dict(DIGITS):
            errors[kind] = f"گزینه‌های {label} معتبر نیست"
        elif not 1 <= start <= MAX_START:
            errors[kind] = f"شماره شروع {label} باید بین ۱ و ۹٬۹۹۹٬۹۹۹ باشد"
        elif not prefix and not year:
            errors[kind] = f"کد {label} دست‌کم پیشوند یا سال لازم دارد تا با کد اسناد دیگر یکی نشود"
        else:
            out[kind] = {"prefix": prefix, "sep": sep, "year": year, "digits": digits, "start": start}
    return out, errors


def _en(s):
    from apps.crm.fa import to_en
    return to_en(s).replace(",", "").replace("٬", "").strip()


def _give_code(sender, instance, **kw):
    if not instance.code and instance.agency_id:
        instance.code = next_code(instance.agency, KIND_OF[sender])


KIND_OF = {}


def connect():
    for kind, _ in KINDS:
        model = _model(kind)
        KIND_OF[model] = kind
        pre_save.connect(_give_code, sender=model, dispatch_uid=f"numbering-{kind}")
