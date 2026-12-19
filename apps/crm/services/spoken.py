"""Persian transcript normalization and spoken-number parsing.

No Django here: tools/stt_eval uses the same rules, so a number the
evaluation scores as right is a number the voice form reads right.
Prices, areas and floors are read from the words by this code, never guessed.
"""
import re

FA_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
AR_DIGITS = "٠١٢٣٤٥٦٧٨٩"
ZWNJ = "‌"

_CHAR_MAP = {
    "ي": "ی", "ى": "ی", "ئ": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه", "أ": "ا", "إ": "ا",
    "ٱ": "ا", "ؤ": "و", "ـ": "",
}
_DIACRITICS = re.compile(r"[ً-ٰٟۖ-ۭ]")
_PUNCT = re.compile(r"[^\w\s‌.٫/]", re.UNICODE)


def to_en_digits(s):
    out = []
    for c in s:
        if c in FA_DIGITS:
            out.append(str(FA_DIGITS.index(c)))
        elif c in AR_DIGITS:
            out.append(str(AR_DIGITS.index(c)))
        else:
            out.append(c)
    return "".join(out)


def basic_normalize(text):
    """Unify letters/digits, drop diacritics and punctuation, ZWNJ -> nothing."""
    s = to_en_digits(str(text or ""))
    s = "".join(_CHAR_MAP.get(c, c) for c in s)
    s = _DIACRITICS.sub("", s)
    s = re.sub(r"(?<=\d)[,٬](?=\d{3})", "", s)        # 1,200 -> 1200
    s = s.replace("٫", ".")
    s = _PUNCT.sub(" ", s)
    s = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", s)          # keep only decimal points
    s = s.replace("/", " ")
    s = s.replace(ZWNJ, " ")
    s = re.sub(r"\s+", " ", s).strip()
    # Weekdays and «صد در صد» contain number words but are not numbers.
    s = re.sub(r"(یک|دو|سه|چهار|پنج) ?شنبه", r"\1شنبه", s)
    s = re.sub(r"صد ?در ?صد", "صددرصد", s)
    # «دوتا», «سه‌خوابه», «دوساله» -> «دو تا», ... so the number is seen either way.
    s = re.sub(r"(?<!\S)(یک|یه|دو|سه|چهار|پنج|شش|شیش|هفت|هشت|نه|ده|صد)(تا|تایی|خوابه|ساله|متری|طبقه|واحده)(?!\S)",
               r"\1 \2", s)
    # Spacing of «می/نمی» prefixes and «ها/های» suffixes varies between writers
    # and models; join them so it is not counted as a word error.
    s = re.sub(r"(^| )(ن?می) (?=\S)", r"\1\2", s)
    s = re.sub(r" (ها|های|هایی|هایش|هام|هات|ای|ایی)(?= |$)", r"\1", s)
    return s


# ---------------------------------------------------------------- numbers
_ONES = {
    "صفر": 0, "یک": 1, "یه": 1, "دو": 2, "سه": 3, "چهار": 4, "چار": 4, "پنج": 5, "پنچ": 5,
    "شش": 6, "شیش": 6, "هفت": 7, "هشت": 8, "نه": 9,
}
_TEENS = {
    "ده": 10, "یازده": 11, "دوازده": 12, "سیزده": 13, "چهارده": 14, "چارده": 14,
    "پانزده": 15, "پونزده": 15, "شانزده": 16, "شونزده": 16, "هفده": 17, "هیفده": 17,
    "هجده": 18, "هیجده": 18, "هژده": 18, "نوزده": 19,
}
_TENS = {"بیست": 20, "سی": 30, "چهل": 40, "پنجاه": 50, "شصت": 60, "شصد": 60,
         "هفتاد": 70, "هشتاد": 80, "نود": 90}
_HUNDREDS = {"صد": 100, "یکصد": 100, "دویست": 200, "دویس": 200, "سیصد": 300, "سیصت": 300,
             "چهارصد": 400, "چارصد": 400, "پانصد": 500, "پونصد": 500, "ششصد": 600, "شیشصد": 600,
             "هفتصد": 700, "هشتصد": 800, "نهصد": 900}
_SCALES = {"هزار": 10**3, "میلیون": 10**6, "ملیون": 10**6, "میلیارد": 10**9,
           "ملیارد": 10**9, "بیلیون": 10**9, "تریلیون": 10**12}
_ORDINALS = {"اول": 1, "یکم": 1, "دوم": 2, "سوم": 3, "چهارم": 4, "پنجم": 5, "ششم": 6,
             "هفتم": 7, "هشتم": 8, "نهم": 9, "دهم": 10}
_HALF = {"نیم", "نیمه"}

_SCALES.update({k + "ه": v for k, v in list(_SCALES.items())})  # «شش میلیارده»
_SMALL = {**_ONES, **_TEENS, **_TENS, **_HUNDREDS}
# Everyday words that are also numbers: «نه» (no), «یه» (a), «اول» (first/at first).
# They count only next to a scale, a unit or a number cue.
_AMBIGUOUS = {"نه", "یه", "اول"}
_UNITS = {"متر", "متری", "مترمربع", "تومن", "تومان", "طبقه", "طبقه‌ای", "خواب", "خوابه",
          "سال", "ساله", "واحد", "واحده", "سالشه", "تا", "درصد", "دقیقه", "روز", "ماه"}
_CUES = {"طبقه", "پلاک", "واحد", "ساخت", "سال", "کوچه", "خیابان", "متراژ", "قیمت"}
_NUM_RE = re.compile(r"^\d+(\.\d+)?$")


def _small_value(tok):
    """Value of a sub-thousand word, digits, or ordinal (سوم، بیستم، دهمین)."""
    if tok in _SMALL:
        return _SMALL[tok]
    if tok in _ORDINALS:
        return _ORDINALS[tok]
    for suf in ("مین", "می", "م"):
        if tok.endswith(suf) and len(tok) > len(suf):
            base = tok[: -len(suf)]
            if base in _SMALL:
                return _SMALL[base]
            if base == "سو":
                return 3
    if _NUM_RE.match(tok):
        return float(tok) if "." in tok else int(tok)
    return None


def _place(v):
    """Magnitude class of a sub-thousand component: 100s, 10s or 1s."""
    if isinstance(v, float) or v >= 1000:
        return 1000
    if v >= 100:
        return 100
    if v >= 10:
        return 10 if v % 10 == 0 or v < 20 else 100
    return 1


def parse_numbers(text):
    """Return [(value, start_tok, end_tok)] for every number in normalized text.

    Handles words, digits and mixes: «دو میلیارد و سیصد میلیون», «۲ میلیارد و ۳۰۰»,
    «صد و بیست متر», «طبقه سوم», «دو و نیم میلیارد», «1200».
    Realtor shorthand: a bare sub-thousand number right after a scale
    (« دو میلیارد و سیصد ») is read one scale down (2,300,000,000).
    """
    toks = text.split()
    out = []
    i = 0
    def ambiguous_ok(k):
        nxt = toks[k + 1] if k + 1 < len(toks) else ""
        prv = toks[k - 1] if k else ""
        return nxt in _SCALES or nxt in _UNITS or prv in _CUES or _small_value(nxt) is not None

    while i < len(toks):
        if _small_value(toks[i]) is None and toks[i] not in _SCALES:
            i += 1
            continue
        if toks[i] in _AMBIGUOUS and not ambiguous_ok(i):
            i += 1
            continue
        start = i
        total, cur, last_scale, cur_place = 0, None, None, None
        half_pending = False
        split_at = None  # small number right after a scale with no «و»
        while i < len(toks):
            t = toks[i]
            v = _small_value(t)
            if t == "صد" and cur is not None and cur_place == 1 and isinstance(cur, int) and cur < 10:
                cur, cur_place = cur * 100, 100  # «چهار صد» written apart
                i += 1
                continue
            if v is not None:
                if cur is None and last_scale and toks[i - 1] != "و":
                    split_at = i
                p = _place(v)
                if cur is not None and cur_place is not None and p >= cur_place:
                    break  # «دو سه» -> two separate numbers
                cur = (cur or 0) + v
                cur_place = p if p < 1000 else 1
                i += 1
            elif t in _SCALES:
                s = _SCALES[t]
                if last_scale is not None and s >= last_scale and cur is None:
                    break
                split_at = None
                total += (cur if cur is not None else 1) * s
                if half_pending:
                    total += s // 2
                    half_pending = False
                last_scale, cur, cur_place = s, None, None
                i += 1
            elif t in _HALF and (cur is not None or last_scale):
                if cur is not None and last_scale is None:
                    cur = cur + 0.5
                    cur_place = 1
                elif last_scale:
                    total += last_scale // 2
                i += 1
            elif t == "و" and i + 1 < len(toks) and (
                _small_value(toks[i + 1]) is not None or toks[i + 1] in _HALF
            ):
                if toks[i + 1] in _HALF and cur is not None and last_scale is None:
                    half_pending = True  # «دو و نیم میلیارد»
                    i += 2
                    continue
                if cur is not None:
                    cur_place = cur_place  # «صد و بیست»: keep accumulating
                i += 1
            else:
                break
        if cur is not None and split_at is not None:
            out.append((total, start, split_at))
            out.append((cur, split_at, i))
            continue
        if cur is not None:
            if last_scale and last_scale >= 10**6 and cur < 1000 and half_pending is False:
                total += cur * (last_scale // 1000)
            else:
                total += cur
        if half_pending:
            total += 0.5
        if i == start:
            i += 1
            continue
        if isinstance(total, float) and total.is_integer():
            total = int(total)
        out.append((total, start, i))
    return out


def numbers_to_digits(text):
    """Replace every spoken/written number with its canonical digit string."""
    toks = text.split()
    spans = parse_numbers(text)
    res, j = [], 0
    for val, a, b in spans:
        res.extend(toks[j:a])
        res.append(str(val))
        j = b
    res.extend(toks[j:])
    return " ".join(res)


def normalize(text, digits=True):
    s = basic_normalize(text)
    return numbers_to_digits(s) if digits else s


def extract_numbers(text):
    return [v for v, _, _ in parse_numbers(basic_normalize(text))]
