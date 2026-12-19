"""«ثبت با ویس»: a consultant describes the property out loud and the file form fills itself.

Two steps:

transcribe()  sends the recording to the speech-to-text service (stt/ in this
              repository: the Nava model, Whisper fine-tuned on Persian, running
              on our own server). Audio never leaves our servers and is not stored.
read()        turns the transcript into form values with explicit rules: every
              value comes with the words it was read from,
              so the consultant sees why a field was filled and can untick it.

Rules worth knowing:
- Numbers are parsed by services/spoken.py: «دو میلیارد و سیصد» = 2,300,000,000.
- A money amount belongs to the nearest keyword before it (قیمت، کف، ودیعه، اجاره،
  متری) and never reaches across another number.
- Private things (owner's number, exact address, floor price) go to private
  fields only; the public description is built from the facts, not the transcript.
- A later mention wins, so «قیمت رو بکن هفت میلیارد» corrects an earlier price.
- Anything doubtful is returned with a warning and left for the consultant.
"""
import re
from dataclasses import dataclass, field

import jdatetime
import requests
from django.conf import settings

from apps.crm import fa as F
from apps.crm.services.spoken import FA_DIGITS, basic_normalize, parse_numbers

B, M = 1_000_000_000, 1_000_000


class VoiceFailed(Exception):
    """A message the consultant can read."""


# ── speech to text ────────────────────────────────────────────────────────
def enabled():
    return bool(settings.STT.get("URL"))


def transcribe(upload):
    """The text spoken in an uploaded recording (Django UploadedFile)."""
    cfg = settings.STT
    if not cfg.get("URL"):
        raise VoiceFailed("سرویس تبدیل گفتار تنظیم نشده است")
    if upload.size > cfg["MAX_MB"] * 1024 * 1024:
        raise VoiceFailed(f"فایل صوتی بزرگ‌تر از {F.fa(cfg['MAX_MB'])} مگابایت است")
    headers = {"Authorization": f"Bearer {cfg['TOKEN']}"} if cfg.get("TOKEN") else {}
    try:
        r = requests.post(cfg["URL"].rstrip("/") + "/transcribe", headers=headers, timeout=cfg["TIMEOUT"],
                          files={"file": (upload.name or "voice.webm", upload.read(),
                                          upload.content_type or "application/octet-stream")})
    except requests.Timeout:
        raise VoiceFailed("تبدیل ویس بیش از حد طول کشید؛ ویس کوتاه‌تری بفرستید یا دوباره تلاش کنید")
    except requests.RequestException:
        raise VoiceFailed("سرویس تبدیل گفتار در دسترس نیست؛ کمی بعد دوباره تلاش کنید")
    if r.status_code == 503:
        raise VoiceFailed("سرویس تبدیل گفتار مشغول است؛ چند ثانیه دیگر دوباره بفرستید")
    if r.status_code == 413:
        raise VoiceFailed(f"ویس طولانی است؛ حداکثر {F.fa(cfg['MAX_SECONDS'] // 60)} دقیقه")
    if r.status_code in (415, 422):
        raise VoiceFailed("فایل صوتی خوانده نشد یا خیلی کوتاه است")
    if r.status_code != 200:
        raise VoiceFailed("تبدیل ویس ناموفق بود؛ دوباره تلاش کنید")
    data = r.json()
    segs = data.get("segments") or []
    conf = min((s.get("conf", 1) for s in segs), default=1)
    return {"text": (data.get("text") or "").strip(), "duration": data.get("duration"),
            "seconds": data.get("seconds"), "low_conf": conf < 0.55}


# ── reading the transcript ───────────────────────────────────────────────
FIELD_LABELS = {
    "deal": "نوع معامله", "etype": "نوع ملک", "utype": "کاربری", "size": "متراژ", "rooms": "اتاق خواب",
    "floor": "طبقه", "year": "سال ساخت", "feats": "امکانات", "feats_off": "امکاناتی که ندارد",
    "price": "قیمت اعلامی", "floor_price": "کف قیمت", "deposit": "ودیعه", "rent": "اجاره ماهانه",
    "swap": "قابل معاوضه", "pnote": "توضیح قیمت", "oname": "نام مالک", "omob": "موبایل مالک",
    "hood": "محله", "address": "آدرس", "desc": "توضیحات آگهی", "note": "یادداشت داخلی",
}
PRIVATE = {"floor_price", "pnote", "oname", "omob", "address", "note"}
STEP_OF = {"oname": 0, "omob": 0, "deal": 1, "etype": 1, "utype": 1, "size": 1, "rooms": 1, "floor": 1, "year": 1,
           "feats": 1, "feats_off": 1, "desc": 1, "hood": 2, "address": 2, "price": 3, "floor_price": 3,
           "deposit": 3, "rent": 3, "swap": 3, "pnote": 3, "note": 5}

RENT_WORDS = {"اجاره", "اجارهای", "اجارش", "اجارهاش", "رهن", "رهنی", "ودیعه", "پیش", "اجارهبها", "کرایه"}
SALE_WORDS = {"فروش", "فروشی", "فروشیه", "میفروشه", "بفروشه", "فروختن"}

# (keywords, field) checked from the nearest word back; first hit wins
MONEY_KEYS = [
    ({"کف", "حداقل", "زیر", "پایینتر", "کمتر", "آخرش", "آخرین", "نهایتا", "نهایت"}, "floor_price"),
    ({"ودیعه", "رهن", "پیش", "ودیعهاش"}, "deposit"),
    ({"اجاره", "اجارش", "اجارهاش", "ماهی", "ماهیانه", "ماهانه", "کرایه", "اجارهبها"}, "rent"),
    ({"متری", "مترمربعی"}, "per_meter"),
    ({"قیمت", "قیمتش", "فروش", "میفروشه", "بفروشه", "بزنیم", "بزن", "اعلام", "آگهی", "کل", "جمعا", "مبلغ",
      "میخواد", "میخواهد", "فروشی", "فروشیه"}, "price"),
]
AREA_UNITS = {"متر", "متری", "مترمربع", "مترمربعی", "متره", "متریه"}
ROOM_UNITS = {"خواب", "خوابه", "اتاق", "اتاقه", "خوابیه"}
NO_WORDS = {"نداره", "ندارد", "نداریم", "نیست", "نداشته", "نمیخوره"}

# (words, estate type, usage type); estate types: 1 apartment, 2 villa, 3 office, 4 shop, 5 old house/land
KINDS = [
    (("کلنگی", "زمین", "قدرالسهم"), 5, 1),
    (("مغازه", "غرفه", "تجاری", "پاساژ"), 4, 2),
    (("دفتر", "اداری", "مطب", "دفترکار"), 3, 3),
    (("سوله", "کارگاه", "کارخانه", "صنعتی", "انبار"), None, 4),
    (("ویلا", "ویلایی", "خانه", "خونه", "حیاطدار", "دوبلکس", "تریپلکس"), 2, 1),
    (("آپارتمان", "آپارتمانی", "واحد", "برج", "سوئیت", "سوییت", "پنتهاوس"), 1, 1),
]
FEATURE_WORDS = {
    "آسانسور": ("آسانسور", "اسانسور", "آسانسورش"),
    "پارکینگ": ("پارکینگ", "پارکینگش", "جایپارک", "پارکینگه"),
    "انباری": ("انباری", "انباریش"),
    "بالکن": ("بالکن", "تراس", "ایوان", "بالکنش"),
    "نوساز": ("نوساز", "نوسازه", "کلیدنخورده", "تازهساز"),
}
# (words as normalized, name for the description)
OTHER_AMENITIES = [("حیاط", "حیاط"), ("استخر", "استخر"), ("سونا", "سونا"), ("جکوزی", "جکوزی"), ("لابی", "لابی"),
                   ("نگهبان", "نگهبانی"), ("نگهبانی", "نگهبانی"), ("سرایدار", "سرایدار"), ("روف گاردن", "روف‌گاردن"),
                   ("شوفاژ", "شوفاژ"), ("پکیج", "پکیج"), ("کولر", "کولر"), ("اسپلیت", "اسپلیت"), ("فن کویل", "فن‌کویل"),
                   ("تک برگ", "سند تک‌برگ"), ("شش دانگ", "سند شش‌دانگ"), ("مبله", "مبله"), ("باربیکیو", "باربیکیو"),
                   ("آیفون تصویری", "آیفون تصویری"), ("درب ریموت", "درب ریموت"), ("سالن اجتماعات", "سالن اجتماعات"),
                   ("برق سه فاز", "برق سه‌فاز"), ("سرویس فرنگی", "سرویس فرنگی"), ("کمد دیواری", "کمد دیواری")]
POSITIVE_VERBS = {"داره", "دارد", "داریم", "هست", "هستش", "با", "داره،"}
PRICE_NOTES = ["قابل مذاکره", "قابل تبدیل", "تخفیف", "نقد", "عجله", "فوری", "زیر قیمت", "قسطی", "وام"]
ADDRESS_START = {"آدرس", "آدرسش", "خیابان", "خیابون", "کوچه", "بلوار", "میدان", "پلاک", "نبش", "بن‌بست", "بنبست",
                 "انتهای", "جنب", "روبروی"}
CORRECT_WORDS = {"بکن", "کن", "درست", "اصلاح", "تغییر", "عوض", "بشه", "بذار", "بزار", "بنویس"}


@dataclass
class Found:
    key: str
    value: object
    evidence: str = ""
    warn: str = ""
    pos: int = 0  # token position; a later mention wins

    def row(self):
        return {"key": self.key, "label": FIELD_LABELS.get(self.key, self.key), "value": self.value,
                "display": display(self.key, self.value), "evidence": self.evidence, "warn": self.warn,
                "private": self.key in PRIVATE, "step": STEP_OF.get(self.key, 0)}


@dataclass
class Reading:
    text: str
    found: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)

    def put(self, f, force=False):
        old = self.found.get(f.key)
        if force or not old or f.pos >= old.pos:
            self.found[f.key] = f

    def values(self):
        return {k: f.value for k, f in self.found.items()}

    def rows(self):
        return sorted((f.row() for f in self.found.values()), key=lambda r: (r["step"], list(FIELD_LABELS).index(r["key"])))


def fa_money(n):
    if n is None:
        return ""
    if n >= B:
        v = n / B
        s = (f"{v:.3f}".rstrip("0").rstrip(".")).replace(".", "٫")
        return F.fa(s) + " میلیارد تومان"
    if n >= M:
        v = n / M
        s = (f"{v:.1f}".rstrip("0").rstrip(".")).replace(".", "٫")
        return F.fa(s) + " میلیون تومان"
    return F.fa_num(n) + " تومان"


def display(key, v):
    from apps.crm.models import ESTATE_TYPES, USAGE_TYPES
    if key in ("price", "floor_price", "deposit", "rent"):
        if v == 0:
            return "رهن کامل (بدون اجاره)" if key == "rent" else "بدون ودیعه"
        return fa_money(v)
    if key == "deal":
        return {"sale": "فروش", "rent": "رهن و اجاره"}.get(v, v)
    if key == "etype":
        return dict(ESTATE_TYPES).get(v, "")
    if key == "utype":
        return dict(USAGE_TYPES).get(v, "")
    if key in ("feats", "feats_off"):
        return "، ".join(v)
    if key == "swap":
        return "بله" if v else "خیر"
    if key == "size":
        return F.fa(v) + " متر"
    if key == "hood":
        return v.get("label", "") if isinstance(v, dict) else str(v)
    if key in ("rooms", "year", "floor", "omob"):
        return F.fa(v)
    return str(v)


def _toks(text):
    s = basic_normalize(text)
    # «۲۵ میلیون» etc. are digits by now; words like «سه‌خوابه» are split for the number parser
    return s, s.split()


def _ev(toks, a, b, pad=2):
    return F.fa(" ".join(toks[max(0, a - pad):min(len(toks), b + pad)]))


def _jalali_year():
    return jdatetime.date.today().year


def read(text, member=None, form=None):
    """Form values spoken in `text`. `form` is the form as it stands, so a
    second recording only adds or corrects what it mentions."""
    norm, toks = _toks(text)
    r = Reading(text=text)
    spans = parse_numbers(norm)
    used = set()

    _phone(r, toks, spans, used)
    _rooms_area_floor_year(r, toks, spans, used)
    _money(r, toks, spans, used)
    _deal_kind(r, toks, norm)
    _features(r, toks, norm)
    _owner(r, toks)
    _address(r, toks)
    _price_notes(r, norm)
    _place(r, toks, member)
    _finish(r, form or {})
    return r


def _phone(r, toks, spans, used):
    """«صفر نهصد و دوازده سیصد و چهل و پنج ...» or «۰۹۱۲...» -> 09123456789."""
    i = 0
    while i < len(spans):
        digits, j = "", i
        while j < len(spans) and len(digits) < 11:
            v, a, b = spans[j]
            if j > i and a != spans[j - 1][2]:
                break  # words in between: not one number
            if isinstance(v, float):
                break
            tok = toks[a]
            piece = tok if tok.isdigit() and a + 1 == b else str(v)  # keeps leading zeros of «0912…»
            digits += piece
            j += 1
        if re.fullmatch(r"09\d{9}", digits):
            a, b = spans[i][1], spans[j - 1][2]
            r.put(Found("omob", digits, _ev(toks, a, b, 2), pos=a))
            used.update(range(i, j))
            i = j
        else:
            i += 1


def _rooms_area_floor_year(r, toks, spans, used):
    floor = total = None
    floor_pos = 0
    land = built = None
    for k, (v, a, b) in enumerate(spans):
        if k in used:
            continue
        nxt = toks[b] if b < len(toks) else ""
        nxt2 = toks[b + 1] if b + 1 < len(toks) else ""
        prev = toks[a - 1] if a else ""
        before = toks[max(0, a - 4):a]
        if prev in ("متری", "مترمربعی") or "هر" in before[-2:] and prev == "متر":
            continue  # «متری ۱۸۰ میلیون»: price per meter, read with the money
        if nxt in AREA_UNITS or (nxt == "متر" and nxt2 == "مربع") or prev in ("متراژ", "متراژش"):
            if isinstance(v, float) or v > 100_000:
                continue
            ctx = set(toks[max(0, a - 3):a])
            after = toks[b + 1] if b + 1 < len(toks) and toks[b] in AREA_UNITS else ""
            if after in ("زمین", "زمینش", "عرصه"):
                ctx = {after}
            elif after in ("زیربنا", "بنا", "اعیان", "زیربنای", "بناش"):
                ctx = {"بنا"}
            if ctx & {"زمین", "زمینش", "عرصه"}:
                land = Found("size", int(v), _ev(toks, a, b), pos=a)
            elif ctx & {"بنا", "زیربنا", "زیربنای", "اعیان", "بناش"}:
                built = Found("size", int(v), _ev(toks, a, b), pos=a)
            else:
                f = Found("size", int(v), _ev(toks, a, b), pos=a)
                if not 10 <= v <= 5000:
                    f.warn = "متراژ غیرعادی است؛ بررسی کنید"
                r.put(f)
            used.add(k)
        elif nxt in ROOM_UNITS:
            if isinstance(v, float) or v > 20:
                continue
            f = Found("rooms", int(v), _ev(toks, a, b), pos=a)
            if v > 8:
                f.warn = "تعداد خواب غیرعادی است"
            r.put(f)
            used.add(k)
        elif prev in ("طبقه", "طبقهی") and not isinstance(v, float) and v < 200:
            floor, floor_pos = int(v), a
            used.add(k)
            if nxt == "از" and k + 1 < len(spans) and spans[k + 1][1] == b + 1:
                total = int(spans[k + 1][0])
                used.add(k + 1)
        elif nxt in ("طبقه", "طبقهاست", "طبقست", "طبقهس") and not isinstance(v, float) and v < 200 and \
                set(toks[max(0, a - 3):a]) & {"از", "ساختمون", "ساختمان", "ساختمونش", "ساختمانش", "کلا", "مجموعا", "بلوک"}:
            total = int(v)
            used.add(k)
        elif nxt in ("ساله", "سالشه", "سال") and set(toks[b:b + 3]) & {"ساله", "سالشه", "ساخت", "سن", "عمر", "بنا"} \
                and not isinstance(v, float) and v < 80 and "ساخت" not in toks[max(0, a - 2):a]:
            r.put(Found("year", _jalali_year() - int(v), _ev(toks, a, b), pos=a))
            used.add(k)
        elif {"ساخت", "ساختش", "ساخته"} & set(toks[max(0, a - 3):a]) or (isinstance(v, int) and 1300 <= v <= _jalali_year()
                                                                     and prev in ("سال", "سالِ")):
            if isinstance(v, float):
                continue
            y = int(v) + 1300 if 0 < v < 100 else int(v)
            if 1300 <= y <= _jalali_year() + 2:
                r.put(Found("year", y, _ev(toks, a, b), pos=a))
                used.add(k)
    if built or land:
        # an old house is sold for its land; anything else for what is built
        old_house = "کلنگی" in toks or ("زمین" in toks[:3] and not built)
        f = (land or built) if old_house else (built or land)
        if built and land:
            other = built if f is land else land
            f.warn = f"زمین {F.fa(land.value)} و زیربنا {F.fa(built.value)} متر گفته شد؛ " + \
                ("متراژ زمین" if f is land else "زیربنا") + " ثبت شد"
            r.notes.append(("متراژ بنا: " if other is built else "متراژ زمین: ") + F.fa(other.value) + " متر")
        r.put(f)
    if "همکف" in toks:
        floor, floor_pos = 0, toks.index("همکف")
    if floor is not None or total:
        txt = ("همکف" if floor == 0 else str(floor)) if floor is not None else ""
        if total and floor is not None:
            txt = f"{txt} از {total}"
            warn = "طبقه بالاتر از تعداد طبقات است" if floor > total else ""
        elif total:
            txt, warn = f"ساختمان {total} طبقه", ""
        else:
            warn = ""
        r.put(Found("floor", txt, _ev(toks, floor_pos, floor_pos + 2), warn=warn, pos=floor_pos))


def _money_role(toks, a, prev_end):
    """The field the amount at token a belongs to: the nearest keyword before it,
    not reaching back past the previous number."""
    lo = max(prev_end, a - 7)
    if a >= 1 and toks[a - 1] in ("کامل",) and a >= 2 and toks[a - 2] == "رهن":
        return "full_deposit"
    for i in range(a - 1, lo - 1, -1):
        t = toks[i]
        if t == "کامل" and i >= 1 and toks[i - 1] == "رهن":
            return "full_deposit"
        for words, role in MONEY_KEYS:
            if t in words:
                # «کف قیمت ...», «حداقل قیمت ...»
                if role == "price" and i >= 1 and toks[i - 1] in MONEY_KEYS[0][0]:
                    return "floor_price"
                return role
    return None


def _money(r, toks, spans, used):
    known_scale = None
    per_meter = None
    prev_end = 0
    pending = []
    for k, (v, a, b) in enumerate(spans):
        if k in used:
            prev_end = b
            continue
        has_scale = any(t.startswith(("میلیارد", "میلیون", "ملیارد", "ملیون", "هزار")) for t in toks[a:b])
        is_money = has_scale or v >= 1_000_000 or (b < len(toks) and toks[b] in ("تومن", "تومان", "تومنه"))
        role = _money_role(toks, a, prev_end)
        if not is_money and role in ("price", "floor_price", "deposit", "rent") and b - a >= 1 and v < 1000:
            # «بزنیم شش و نیم», «اجاره ۲۵»: the scale was left out
            pending.append((k, v, a, b, role))
            prev_end = b
            continue
        if not is_money:
            prev_end = b
            continue
        if has_scale:
            known_scale = B if v >= B else M
        role = role or ("deposit" if "رهن" in toks[max(0, a - 3):a] else None)
        corr = bool(CORRECT_WORDS & set(toks[b:b + 3]))
        ev = _ev(toks, a, b, 4)
        if role == "full_deposit":
            r.put(Found("deposit", int(v), ev, pos=a))
            r.put(Found("rent", 0, ev, pos=a))
        elif role == "per_meter":
            per_meter = (int(v), ev, a)
        elif role in ("price", "floor_price", "deposit", "rent"):
            r.put(Found(role, int(v), ev, pos=a), force=corr)
        else:
            r.notes.append(f"مبلغ {fa_money(v)} بدون مشخص بودن قیمت، ودیعه یا اجاره گفته شد")
            r.found.setdefault("_loose_money", Found("_loose_money", int(v), ev, pos=a))
        used.add(k)
        prev_end = b
    for k, v, a, b, role in pending:
        if role == "rent":
            amount, warn = v * M, "واحد مبلغ گفته نشد؛ میلیون تومان در نظر گرفته شد"
        elif role == "deposit" and v >= 10:
            amount, warn = v * M, "واحد مبلغ گفته نشد؛ میلیون تومان در نظر گرفته شد"
        else:
            scale = known_scale or (B if role in ("price", "floor_price") and v < 500 else M)
            amount = v * scale
            warn = f"واحد مبلغ گفته نشد؛ {'میلیارد' if scale == B else 'میلیون'} تومان در نظر گرفته شد"
        if role not in r.found or r.found[role].pos < a:
            r.put(Found(role, int(amount), _ev(toks, a, b, 4), warn=warn, pos=a))
    if per_meter:
        pm, ev, a = per_meter
        size = r.found.get("size")
        if size and "price" not in r.found:
            r.put(Found("price", pm * size.value, ev,
                        warn=f"از قیمت متری {fa_money(pm)} × {F.fa(size.value)} متر حساب شد", pos=a))
        r.notes.append(f"قیمت هر متر: {fa_money(pm)}")
    norm = " ".join(toks)
    if re.search(r"بدون (ودیعه|رهن|پول پیش)|اجاره کامل", norm) and "deposit" not in r.found:
        k = norm.split().index(next(w for w in ("بدون", "کامل") if w in norm.split()))
        r.put(Found("deposit", 0, _ev(toks, k, k + 2), pos=k))
    loose = r.found.pop("_loose_money", None)
    if loose and not ({"price", "deposit"} & set(r.found)):
        r.put(Found("price", loose.value, loose.evidence, warn="مشخص نبود این مبلغ قیمت است یا ودیعه", pos=loose.pos))


def _deal_kind(r, toks, norm):
    ts = set(toks)
    rent_hit = bool(ts & RENT_WORDS) or "deposit" in r.found or "rent" in r.found
    sale_hit = bool(ts & SALE_WORDS) or "price" in r.found or "floor_price" in r.found
    if rent_hit and not ("price" in r.found and not ({"deposit", "rent"} & set(r.found))):
        hit = next((t for t in toks if t in RENT_WORDS), "")
        r.put(Found("deal", "rent", F.fa(hit)))
        if "price" in r.found and "deposit" not in r.found:
            # «رهن ... قیمت»: an amount said with «قیمت» in a rent is the deposit
            f = r.found.pop("price")
            f.key, f.warn = "deposit", "در فایل اجاره، مبلغ گفته‌شده به‌عنوان ودیعه ثبت شد"
            r.put(f)
        r.found.pop("floor_price", None)
    elif sale_hit:
        hit = next((t for t in toks if t in SALE_WORDS), "قیمت")
        r.put(Found("deal", "sale", F.fa(hit)))
    hits = []
    for words, etype, utype in KINDS:
        for i, t in enumerate(toks):
            two = t + (toks[i + 1] if i + 1 < len(toks) else "")
            w = t if t in words else two if two in words else None
            if w:
                hits.append((i, etype, utype, w))
                break
    # «۵۰۰ متر زمین» in a villa's description is the plot, not the kind of property
    if len(hits) > 1:
        hits = [h for h in hits if h[3] not in ("زمین", "واحد")] or hits
    if hits:
        i, etype, utype, w = next((h for h in hits if h[3] == "کلنگی"), None) or min(hits)
        if etype:
            r.put(Found("etype", etype, w))
        r.put(Found("utype", utype, w))


_FEAT_TOKENS = {w for ws in FEATURE_WORDS.values() for w in ws}


def _negated(toks, i, n=1):
    """«آسانسور نداره», «بدون انباری»; «پارکینگ داره انباری نداره» negates only انباری."""
    if {"بدون", "بی"} & set(toks[max(0, i - 1):i]):
        return True
    for t in toks[i + n:i + n + 3]:
        if t in NO_WORDS:
            return True
        if t in POSITIVE_VERBS or t in _FEAT_TOKENS:
            return False
    return False


def _features(r, toks, norm):
    on, off = [], []
    for feat, words in FEATURE_WORDS.items():
        for i, t in enumerate(toks):
            two = t + (toks[i + 1] if i + 1 < len(toks) else "")
            n = 1 if t in words else 2 if two in words else 0
            if not n:
                continue
            (off if _negated(toks, i, n) else on).append(feat)
            break
    on = [f for f in on if f not in off]
    if on:
        r.put(Found("feats", on, "، ".join(on)))
    if off:
        r.put(Found("feats_off", off, "، ".join(off)))
    other = []
    padded = " " + norm + " "
    for words, name in OTHER_AMENITIES:
        k = padded.find(" " + words + " ")
        if k < 0:
            continue
        i = len(padded[:k].split())
        if not _negated(toks, i, len(words.split())):
            other.append(name)
    if other:
        r.notes.append("امکانات دیگر: " + "، ".join(dict.fromkeys(other)))
    if re.search(r"(قابل|امکان) ?معاوضه|معاوضه|تهاتر", norm):
        r.put(Found("swap", True, "معاوضه"))


def _owner(r, toks):
    for i, t in enumerate(toks):
        if t in ("آقای", "آقا", "خانم", "خانوم", "جناب", "سرکار") and i + 1 < len(toks):
            if t == "آقا" and not ({"مالک", "اسم", "اسمش", "صاحب", "صاحبش"} & set(toks[max(0, i - 4):i])):
                continue
            name = []
            for w in toks[i + 1:i + 4]:
                if w in NAME_STOP or w.isdigit() or parse_numbers(w):
                    break
                name.append(w)
            if name:
                title = "خانم" if t in ("خانم", "خانوم", "سرکار") else "آقای"
                r.put(Found("oname", f"{title} {' '.join(name[:2])}", _ev(toks, i, i + 3, 1), pos=i))
                return


NAME_STOP = {"هست", "است", "هستن", "هستند", "مالک", "مالکه", "صاحب", "شماره", "موبایل", "تلفن", "و", "که", "گفته", "میگه",
             "گفت", "خونه", "واحد", "ملک", "تماس", "بگیرید", "بگیر", "اسمش", "اسم", "ه", "هستش", "شمارش", "شمارهاش",
             "تو", "در", "یه", "یک", "دارم", "داره", "داریم", "قیمت", "قیمتش", "متراژ", "آدرس", "آدرسش", "طبقه",
             *(w for words, _, _ in KINDS for w in words), *RENT_WORDS, *SALE_WORDS}


def _address(r, toks):
    for i, t in enumerate(toks):
        if t in ADDRESS_START:
            j = i + (1 if t in ("آدرس", "آدرسش") else 0)
            while j < len(toks) and toks[j] in ("دقیق", "دقیقش", "کامل", "کاملش", "ش", "هم", "اینه", "اینجاست"):
                j += 1
            words = []
            for w in toks[j:j + 18]:
                if w in {"قیمت", "قیمتش", "ودیعه", "اجاره", "شماره", "موبایل", "مالک", "متراژ", "رهن"}:
                    break
                words.append(w)
            if len(words) >= 2:
                r.put(Found("address", F.fa(" ".join(words)), F.fa(" ".join(toks[i:i + len(words) + 1])), pos=i))
            return


def _price_notes(r, norm):
    hits = [p for p in PRICE_NOTES if p in norm]
    m = re.search(r"معاوضه با ([^ ]+(?: [^ ]+)?)", norm)
    if m:
        hits.append(f"معاوضه با {m.group(1)}")
    if hits:
        r.put(Found("pnote", F.fa("، ".join(dict.fromkeys(hits))), "، ".join(hits)))


_HOODS = {"at": 0, "index": None}


def _hood_index():
    """norm_name -> [(hood id, city id, label)], rebuilt every 10 minutes."""
    import time

    from apps.crm.models import Neighborhood
    from apps.integrations.vumelk import norm_name
    if _HOODS["index"] is None or time.time() - _HOODS["at"] > 600:
        idx = {}
        for n in Neighborhood.objects.select_related("city", "district").only(
                "id", "name", "city__id", "city__name", "district__id", "district__name"):
            key = norm_name(n.name)
            if len(key) >= 3:
                idx.setdefault(key, []).append((n.id, n.city_id, n.district_id, f"{n.name}، {n.city.name}",
                                                n.city.province_id))
        _HOODS.update(at=time.time(), index=idx)
    return _HOODS["index"]


def _place(r, toks, member):
    """The neighborhood named in the transcript, preferring the agency's own cities."""
    from apps.integrations.vumelk import norm_name
    idx = _hood_index()
    if not idx:
        return
    home = set()
    if member:
        from apps.crm.models import Property
        home = set(Property.objects.filter(agency=member.agency).exclude(city=None)
                   .values_list("city_id", flat=True).distinct()[:30])
    best = None
    for n in (3, 2, 1):
        for i in range(len(toks) - n + 1):
            phrase = " ".join(toks[i:i + n])
            if parse_numbers(phrase) and n == 1:
                continue
            hits = idx.get(norm_name(phrase))
            if not hits:
                continue
            local = [h for h in hits if h[1] in home] or hits
            if best is None or n > best[0]:
                best = (n, i, phrase, local)
        if best:
            break
    if not best:
        return
    n, i, phrase, hits = best
    hid, city, dist, label, prov = hits[0]
    warn = f"«{phrase}» در {F.fa(len(hits))} شهر هست؛ شهر را بررسی کنید" if len({h[1] for h in hits}) > 1 else ""
    r.put(Found("hood", {"hood": hid, "city": city, "dist": dist or "", "prov": prov, "label": label},
                F.fa(" ".join(toks[max(0, i - 2):i + n + 1])), warn=warn, pos=i))


def _finish(r, form):
    from apps.crm.models import ESTATE_TYPES
    f = r.found
    deal = (f.get("deal").value if f.get("deal") else form.get("deal")) or "sale"
    # sanity: price per square metre
    size = f["size"].value if "size" in f else F.parse_int(form.get("size"))
    if "price" in f and deal == "sale" and size:
        pm = f["price"].value / size
        if pm < 3 * M or pm > 2 * B:
            f["price"].warn = (f["price"].warn + " · " if f["price"].warn else "") + \
                f"قیمت هر متر {fa_money(int(pm))} می‌شود؛ صفرها را بررسی کنید"
    if "floor_price" in f and "price" in f and f["floor_price"].value > f["price"].value:
        f["floor_price"].warn = "کف قیمت از قیمت اعلامی بیشتر است"
    if "year" in f and f["year"].value > _jalali_year():
        f["year"].warn = "سال ساخت در آینده است"
    if "feats" in f and "نوساز" not in f["feats"].value and "year" in f and f["year"].value >= _jalali_year() - 1:
        f["feats"].value.append("نوساز")
    # the public description: facts only, never names, numbers or the address
    parts = []
    et = {1: "آپارتمان", 2: "خانه ویلایی", 3: "دفتر اداری", 4: "مغازه", 5: "ملک کلنگی"}.get(
        f["etype"].value) if "etype" in f else None
    feats = list(f["feats"].value) if "feats" in f else []
    new = "نوساز" in feats
    head = (et or "ملک") + (f" {F.fa(size)} متری" if size else "") + (" نوساز" if new else "")
    if "rooms" in f:
        head += f"، {F.fa(f['rooms'].value)} خوابه" if f["rooms"].value else "، بدون اتاق خواب"
    parts.append(head)
    if "floor" in f and f["floor"].value:
        parts.append("طبقه " + F.fa(f["floor"].value) if not str(f["floor"].value).startswith("ساختمان")
                     else F.fa(f["floor"].value))
    if "year" in f:
        parts.append(f"سال ساخت {F.fa(f['year'].value)}")
    feats = [x for x in feats if x != "نوساز"]
    other = next((n.split(": ", 1)[1] for n in r.notes if n.startswith("امکانات دیگر")), "")
    amen = "، ".join(x for x in [*feats, other] if x)
    text = "، ".join(parts) + "." if len(parts) > 1 or size else ""
    if amen:
        text += (" " if text else "") + f"دارای {amen}."
    if "feats_off" in f:
        text += f" بدون {' و '.join(f['feats_off'].value)}."
    if "swap" in f:
        text += " قابل معاوضه."
    if text and not (form.get("desc") or "").strip():
        r.put(Found("desc", text.strip(), "از مشخصات گفته‌شده ساخته شد"))
    note = "متن ویس: " + F.fa(r.text.strip())
    if r.notes:
        note += "\n" + "\n".join(r.notes)
    r.put(Found("note", note, ""))


def apply(d, values):
    """Merges read values (as posted back from the review panel) into the form dict d."""
    from apps.crm.models import FEATURES
    for k, v in values.items():
        if k in ("feats", "feats_off"):
            continue
        if k == "hood" and isinstance(v, dict):
            for part in ("prov", "city", "dist", "hood"):
                d[part] = str(v.get(part) or "")
        elif k == "note":
            d["note"] = (d.get("note", "").rstrip() + "\n\n" if d.get("note", "").strip() else "") + str(v)
        elif k == "swap":
            d["swap"] = bool(v)
        elif k in ("oname", "omob"):
            d[k] = str(v)
            if d.get("owner_mode") == "pick" and not d.get("owner"):
                d["owner_mode"] = "new"
        elif k in FIELD_LABELS:
            d[k] = str(v) if isinstance(v, (int, float)) else v
    feats = [x for x in d.get("feats", []) if x not in values.get("feats_off", [])]
    d["feats"] = feats + [x for x in values.get("feats", []) if x in FEATURES and x not in feats]
    return d


def fa_digits_to_en(s):
    return "".join(str(FA_DIGITS.index(c)) if c in FA_DIGITS else c for c in s)
