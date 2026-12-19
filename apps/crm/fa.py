"""Persian formatting: digits, money, Jalali dates, number words, masking."""
import datetime as dt

import jdatetime
from django.utils import timezone

FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
MONTHS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]
# jdatetime weekday(): 0 = شنبه
WEEKDAYS = ["شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه"]
WEEKDAYS_SHORT = ["ش", "ی", "د", "س", "چ", "پ", "ج"]


def fa(v):
    return "".join(FA_DIGITS[int(c)] if c.isdigit() and c.isascii() else c for c in str(v))


def to_en(s):
    s = str(s or "")
    out = []
    for c in s:
        if c in FA_DIGITS:
            out.append(str(FA_DIGITS.index(c)))
        elif "٠" <= c <= "٩":
            out.append(str(ord(c) - ord("٠")))
        else:
            out.append(c)
    return "".join(out)


def parse_int(v):
    digits = "".join(c for c in to_en(v) if c.isdigit())
    return int(digits) if digits else 0


def fa_num(n):
    if n is None:
        return "—"
    return fa(f"{round(n):,}".replace(",", "٬"))


def money(n):
    if n is None or n == "":
        return "—"
    n = float(n)
    if n >= 1e9:
        b = round(n / 1e9, 1)
        s = str(int(b)) if b == int(b) else str(b).replace(".", "٫")
        return fa(s) + " میلیارد"
    if n >= 1e6:
        return fa(round(n / 1e6)) + " میلیون"
    return fa_num(n)


_ONES = ["", "یک", "دو", "سه", "چهار", "پنج", "شش", "هفت", "هشت", "نه"]
_TEENS = ["ده", "یازده", "دوازده", "سیزده", "چهارده", "پانزده", "شانزده", "هفده", "هجده", "نوزده"]
_TENS = ["", "", "بیست", "سی", "چهل", "پنجاه", "شصت", "هفتاد", "هشتاد", "نود"]
_HUND = ["", "یکصد", "دویست", "سیصد", "چهارصد", "پانصد", "ششصد", "هفتصد", "هشتصد", "نهصد"]
_UNITS = ["", "هزار", "میلیون", "میلیارد", "هزار میلیارد"]


def _w3(n):
    parts = []
    h, r = divmod(n, 100)
    if h:
        parts.append(_HUND[h])
    if 10 <= r < 20:
        parts.append(_TEENS[r - 10])
    else:
        if r // 10:
            parts.append(_TENS[r // 10])
        if r % 10:
            parts.append(_ONES[r % 10])
    return " و ".join(parts)


def words(n):
    n = int(n or 0)
    if not n:
        return "صفر"
    parts, i = [], 0
    while n > 0 and i < len(_UNITS):
        n, c = divmod(n, 1000)
        if c:
            parts.insert(0, _w3(c) + (" " + _UNITS[i] if _UNITS[i] else ""))
        i += 1
    return " و ".join(parts)


def mask(mobile):
    return fa(mobile[:4] + "•••" + mobile[-4:]) if mobile else ""


def fmob(m):
    return fa(f"{m[:4]} {m[4:7]} {m[7:]}") if m else ""


# ── dates ────────────────────────────────────────────────────────────────
def local(t):
    if t is None:
        return None
    if isinstance(t, dt.datetime):
        return timezone.localtime(t) if timezone.is_aware(t) else t
    return t


def jalali(t):
    t = local(t)
    if isinstance(t, dt.datetime):
        return jdatetime.datetime.fromgregorian(datetime=t)
    return jdatetime.date.fromgregorian(date=t)


def d_m(t):
    j = jalali(t)
    return f"{fa(j.day)} {MONTHS[j.month - 1]}"


def weekday(t):
    return WEEKDAYS[jalali(t).weekday()]


def d_m_y(t):
    j = jalali(t)
    return f"{fa(j.day)} {MONTHS[j.month - 1]} {fa(j.year)}"


def full(t):
    return f"{weekday(t)} {d_m_y(t)}"


def month_year(t):
    j = jalali(t)
    return f"{MONTHS[j.month - 1]} {fa(j.year)}"


def hm(t):
    t = local(t)
    return fa(f"{t.hour:02d}:{t.minute:02d}")


def today():
    return timezone.localdate()


def day_diff(t):
    t = local(t)
    d = t.date() if isinstance(t, dt.datetime) else t
    return (d - today()).days


def rel(t):
    k = day_diff(t)
    if k == 0:
        return "امروز"
    if k == -1:
        return "دیروز"
    if k == 1:
        return "فردا"
    if k == 2:
        return "پس‌فردا"
    if -7 < k < 0:
        return f"{fa(-k)} روز پیش"
    return f"{weekday(t)} {d_m(t)}"


def ago(t):
    m = max(0, round((timezone.now() - t).total_seconds() / 60))
    if m < 1:
        return "همین الان"
    if m < 60:
        return f"{fa(m)} دقیقه"
    if m < 1440:
        return f"{fa(m // 60)} ساعت"
    return f"{fa(m // 1440)} روز"


def start_of_day(d=None):
    d = d or today()
    return timezone.make_aware(dt.datetime.combine(d, dt.time.min))
