"""Reads one Divar or Sheypoor ad page that a consultant pasted into the call queue.

It is a link preview, not a crawler: one page, fetched when the user asks,
from these two sites only. What it reads is what the pages publish for
search engines and display to any visitor:

- Divar: the post section of the embedded page state (title, description,
  area, year built, rooms, total price or deposit and rent, floor,
  amenities, the point on its map) plus the schema.org block (city,
  district, category, photo). The block's type depends on the kind of
  property, so nothing here relies on it;
- Sheypoor: the schema.org block (title, area, rooms, category, location,
  photos) plus the listing attributes and description in the page state.

The owner's phone number is not on either page (Divar shows it only to a
signed-in visitor, Sheypoor masks it), so it is entered after the call.

Places follow the same rule as files: when an ad has a point, Neshan names
its province, city, district and neighborhood, since a site's own district
names are not the ones the CRM and Vumelk use.
"""
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from html import unescape
from urllib.parse import urljoin, urlsplit

import requests

from apps.crm.fa import to_en
from apps.crm.models import FEATURES, Neighborhood
from apps.crm.services.photos import to_jpeg

log = logging.getLogger("apps.places")
HOSTS = {"divar.ir": "divar", "sheypoor.com": "sheypoor"}
MAX_REDIRECTS = 5
TIMEOUT = 10
MAX_BYTES = 3_000_000
MAX_IMAGES = 20  # what Vumelk takes for one ad
MAX_IMAGE_BYTES = 8_000_000
IMAGE_HOSTS = ("divarcdn.com", "sheypoor.com")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"


class ImportFailed(Exception):
    """The message is shown to the user."""


@dataclass
class AdData:
    source: str
    url: str
    title: str = ""
    description: str = ""
    deal: str = ""
    category: str = ""
    province: str = ""
    city: str = ""
    region: str = ""
    street: str = ""
    address: str = ""
    lat: float | None = None
    lng: float | None = None
    exact_point: bool = False
    prov_id: int | None = None
    city_id: int | None = None
    dist_id: int | None = None
    hood_id: int | None = None
    size: int | None = None
    rooms: int | None = None
    year: int | None = None
    floor: str = ""
    price: int | None = None
    deposit: int | None = None
    rent: int | None = None
    price_text: str = ""
    features: list = field(default_factory=list)
    images: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def as_dict(self):
        return asdict(self)


def site_of(url):
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    return HOSTS.get(host)


def _download(url):
    if urlsplit(url).scheme != "https" or not site_of(url):
        raise ImportFailed("فقط لینک آگهی دیوار (divar.ir) یا شیپور (sheypoor.com) پذیرفته می‌شود")
    # Redirects are followed one by one, and only within divar.ir / sheypoor.com:
    # the server must never be led to fetch an address of somebody's choosing.
    for _ in range(MAX_REDIRECTS + 1):
        try:
            r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "fa-IR,fa;q=0.9"}, timeout=TIMEOUT,
                             stream=True, allow_redirects=False)
        except requests.RequestException as e:
            raise ImportFailed("دسترسی به سایت آگهی ممکن نشد · اتصال اینترنت سرور را بررسی کنید") from e
        if r.status_code not in (301, 302, 303, 307, 308):
            break
        r.close()
        url = urljoin(url, r.headers.get("Location", ""))
        if urlsplit(url).scheme != "https" or not site_of(url):
            raise ImportFailed("لینک به سایت دیگری هدایت شد")
    else:
        raise ImportFailed("لینک آگهی بیش از حد هدایت شد")
    if r.status_code == 404:
        raise ImportFailed("آگهی پیدا نشد؛ ممکن است حذف شده باشد")
    if r.status_code >= 400:
        raise ImportFailed(f"سایت آگهی پاسخ نداد (کد {r.status_code})")
    body = b""
    for chunk in r.iter_content(64 * 1024):
        body += chunk
        if len(body) > MAX_BYTES:
            break
    r.close()
    return body.decode(r.encoding or "utf-8", errors="replace"), url


def amount(text):
    """«‏۴,۳۵۰,۰۰۰,۰۰۰ تومان» → 4350000000; «۲ میلیارد» → 2000000000; «توافقی» → None."""
    t = to_en(text or "").replace(",", "").replace("٬", "")
    m = re.search(r"\d+(?:\.\d+)?", t)
    if not m:
        return None
    n = float(m.group())
    if "میلیارد" in t:
        n *= 1_000_000_000
    elif "میلیون" in t:
        n *= 1_000_000
    elif "هزار" in t:
        n *= 1_000
    if "ریال" in t and "تومان" not in t:
        n /= 10
    return int(n) or None


def _int(text):
    m = re.search(r"\d+", to_en(text or ""))
    return int(m.group()) if m else None


def _ld_blocks(html):
    out = []
    for m in re.finditer(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', html, re.S):
        try:
            js = json.loads(m.group(1))
        except ValueError:
            continue
        out.extend(js if isinstance(js, list) else [js])
    return out


def _meta(html, prop):
    m = re.search(r'<meta[^>]+(?:property|name)="%s"[^>]+content="([^"]*)"' % re.escape(prop), html)
    return unescape(m.group(1)).strip() if m else ""


def _deal(*texts):
    t = " ".join(x or "" for x in texts)
    if any(w in t for w in ("اجاره", "رهن")):
        return "rent"
    if any(w in t for w in ("فروش", "خرید")):
        return "sale"
    return ""


def _features(names):
    """Keeps amenities the ad says the property has, in the CRM's own names."""
    out = []
    for f in FEATURES:
        for n in names:
            if f in n and "ندارد" not in n and "نیست" not in n:
                out.append(f)
                break
    return out


def _toman(n):
    return f"{n:,} تومان"


def _join_price(ad, text):
    text = text.replace("\u200f", "").strip()
    ad.price_text = f"{ad.price_text} · {text}" if ad.price_text else text


def _rows(ad, rows):
    """Applies «title → value» rows, the way both sites list a property's numbers."""
    for title, value in rows:
        title, value = (title or "").strip(), (value or "").strip()
        if not value:
            continue
        if title == "ودیعه و اجاره":  # «قابل تبدیل» or not, not an amount
            ad.notes.append(f"ودیعه و اجاره: {value}")
            continue
        if "متراژ" in title:
            ad.size = ad.size or _int(value)
        elif title in ("اتاق", "تعداد اتاق", "تعداد اتاق خواب") or "خواب" in title:
            ad.rooms = ad.rooms if ad.rooms is not None else _int(value)
        elif "ساخت" in title:
            ad.year = ad.year or _int(value)
        elif title.startswith("طبقه"):
            ad.floor = ad.floor or value
        elif "ودیعه" in title or title == "رهن":
            ad.deposit = amount(value) or ad.deposit
            _join_price(ad, f"ودیعه {value}")
        elif "اجاره" in title:
            if "ماه" in title or title == "اجاره":
                ad.rent = amount(value) or ad.rent
            else:
                ad.notes.append(f"{title}: {value} (اجاره کوتاه‌مدت؛ در اجاره ماهانه وارد نشد)")
            _join_price(ad, f"{title} {value}")
        elif title in ("قیمت کل", "قیمت"):
            ad.price = amount(value)
            ad.price_text = value.replace("\u200f", "").strip()


def _divar_numbers(ad, info):
    """The page's analytics block has the plain numbers, and says rent or sale.
    It fills what the rows left empty: not every kind of ad lists them."""
    def num(key):
        v = info.get(key)
        return v if isinstance(v, (int, float)) and v > 0 else None
    kind = str(info.get("cat_2") or "")
    ad.deal = "rent" if "rent" in kind else "sale" if "sell" in kind else ""
    if ad.price is None and num("price"):
        ad.price = int(num("price"))
        ad.price_text = ad.price_text or _toman(ad.price)
    if ad.deposit is None and num("credit"):
        ad.deposit = int(num("credit"))
        _join_price(ad, f"ودیعه {_toman(ad.deposit)}")
    if ad.rent is None and num("rent"):
        ad.rent = int(num("rent"))
        _join_price(ad, f"اجاره {_toman(ad.rent)}")


def _divar_point(ad, sections):
    for w in sections.get("MAP", []):
        loc = ((w.get("dto") or {}).get("data") or {}).get("location") or {}
        point = (loc.get("exact_data") or loc.get("fuzzy_data") or {}).get("point") or {}
        if point.get("latitude") and point.get("longitude"):
            ad.lat, ad.lng = float(point["latitude"]), float(point["longitude"])
            ad.exact_point = loc.get("type") == "EXACT"
            return


def _divar_images(ad, sections):
    """The ad's gallery. A video's item is only its small preview frame."""
    for w in sections.get("IMAGE", []):
        for item in ((w.get("dto") or {}).get("data") or {}).get("items") or []:
            url = (item.get("image") or {}).get("url")
            if url and not item.get("video_url") and url not in ad.images:
                ad.images.append(url)


def _divar_place_line(ad, sections):
    """«هفته پیش در تهران، سنگلج (شاپور)، خ علیخانی» under the title."""
    for w in sections.get("TITLE", []):
        text = ((w.get("dto") or {}).get("data") or {}).get("title", "")
        if " در " in text and "،" in text:
            parts = [x.strip() for x in text.split(" در ", 1)[1].split("،")]
            ad.city = ad.city or parts[0]
            ad.region = ad.region or parts[1]
            ad.street = " ".join(parts[2:])
            return


def _divar(html, ad):
    i = html.find("window.__PRELOADED_STATE__ = ")
    root = {}
    if i >= 0:
        j = html.find("</script>", i)
        try:
            root = json.loads(html[i + 29:j].strip().rstrip(";"))["currentPost"]["post"]
        except (ValueError, KeyError, TypeError):
            root = {}
    post = root.get("sections") or {}
    rows, feats = [], []
    for w in post.get("LIST_DATA", []):
        data = (w.get("dto") or {}).get("data") or {}
        kind = data.get("@type", "")
        if kind.endswith("GroupInfoRow"):
            rows += [(x.get("title"), x.get("value")) for x in data.get("items", [])]
        elif kind.endswith("UnexpandableRowData"):
            rows.append((data.get("title"), data.get("value")))
        elif kind.endswith("GroupFeatureRow"):
            feats += [x.get("title", "") for x in data.get("items", [])]
        elif kind.endswith("SelectorRowData"):
            modal = (((data.get("action") or {}).get("payload") or {}).get("modal_page") or {}).get("widget_list", [])
            for m in modal:
                md = m.get("data") or {}
                if md.get("title") and not md.get("value"):
                    feats.append(md["title"])
    _rows(ad, rows)
    _divar_numbers(ad, root.get("webengage") or {})
    _divar_point(ad, post)
    _divar_images(ad, post)
    ad.features = _features(feats)
    for w in post.get("TITLE", []):
        ad.title = ad.title or ((w.get("dto") or {}).get("data") or {}).get("title", "")
    for w in post.get("DESCRIPTION", []):
        data = (w.get("dto") or {}).get("data") or {}
        if data.get("@type", "").endswith("DescriptionRowData"):
            ad.description = ad.description or data.get("text", "")
    for block in _ld_blocks(html):
        if "web_info" in block or "geo" in block:
            info = block.get("web_info") or {}
            geo = block.get("geo") or {}
            if ad.lat is None and geo.get("latitude") and geo.get("longitude"):
                ad.lat, ad.lng = float(geo["latitude"]), float(geo["longitude"])
            ad.title = ad.title or info.get("title") or block.get("name", "")
            ad.description = ad.description or block.get("description", "")
            ad.city, ad.region = info.get("city_persian", ""), info.get("district_persian", "")
            ad.category = info.get("category_slug_persian") or block.get("accommodationCategory", "")
            if ad.size is None and isinstance(block.get("floorSize"), dict):
                ad.size = _int(block["floorSize"].get("value"))
            if block.get("image") and not ad.images:
                ad.images.append(block["image"])
    _divar_place_line(ad, post)


def _sheypoor(html, ad):
    for block in _ld_blocks(html):
        main = block.get("mainEntity")
        if not isinstance(main, dict):
            continue
        ad.title = ad.title or main.get("name", "")
        ad.category = main.get("category", "")
        ad.description = ad.description or main.get("description") or block.get("description", "")
        if isinstance(main.get("floorSize"), dict):
            ad.size = _int(main["floorSize"].get("value"))
        ad.rooms = _int(main.get("numberOfRooms"))
        address = ((main.get("geo") or {}).get("address") or "").split()
        crumbs = (((block.get("isPartOf") or {}).get("breadcrumb") or {}).get("itemListElement")) or []
        names = [((c.get("item") or {}).get("name") or c.get("name") or "") for c in crumbs]
        ad.city = names[2] if len(names) > 2 else (address[0] if address else "")
        ad.region = names[-1] if names and names[-1] not in (ad.category, ad.city, "املاک") else " ".join(address[2:])
        for im in main.get("image") or []:
            if isinstance(im, dict) and im.get("contentUrl"):
                ad.images.append(im["contentUrl"])
    state = html[html.find("window.__DEHYDRATED__STATE__"):] if "window.__DEHYDRATED__STATE__" in html else ""
    state = state.replace('\\\\\\"', '"').replace('\\"', '"')
    _rows(ad, re.findall(r'"key":"([^"]*)","value":"([^"]*)"', state))
    m = re.search(r'"descriptionContent":"(.*?)(?<!\\)"', state)
    if m:
        try:
            ad.description = json.loads('"' + m.group(1) + '"')
        except ValueError:
            ad.description = m.group(1)
    ad.description = re.sub(r"<[^>]+>", "\n", unescape(ad.description or "")).strip()
    ad.features = _features([ad.description])


# (words in the ad's category or title, estate type, usage type), first match wins
KINDS = [(("کلنگی", "زمین"), 5, 1), (("مغازه", "غرفه", "تجاری"), 4, 2), (("دفتر", "اداری", "مطب"), 3, 3),
         (("آپارتمان",), 1, 1), (("ویلا", "خانه"), 2, 1)]


def estate_type(category, title=""):
    """The CRM's (estate type, usage type) for an ad, or (None, None)."""
    for text in (category or "", title or ""):
        for words, etype, utype in KINDS:
            if any(w in text for w in words):
                return etype, utype
    return None, None


def match_neighborhood(region, city=""):
    from apps.integrations.vumelk import norm_name
    key = norm_name(region)
    if not key:
        return None
    qs = Neighborhood.objects.select_related("city")
    hits = [n for n in qs if norm_name(n.name) == key]
    if len(hits) > 1 and city:
        hits = [n for n in hits if norm_name(n.city.name) == norm_name(city)] or hits
    return hits[0].pk if hits else None


def parse(html, url):
    """The ad fields found in a page (no network)."""
    ad = AdData(source=site_of(url) or "other", url=url)
    (_divar if ad.source == "divar" else _sheypoor)(html, ad)
    ad.title = re.sub(r"\s+", " ", ad.title or _meta(html, "og:title")).strip()[:200]
    ad.description = (ad.description or _meta(html, "og:description")).strip()[:4000]
    if not ad.images and _meta(html, "og:image"):
        ad.images.append(_meta(html, "og:image"))
    ad.images = ad.images[:MAX_IMAGES]
    ad.deal = ad.deal or _deal(ad.category, ad.title) or ("rent" if ad.rent or ad.deposit else "sale")
    ad.hood_id = match_neighborhood(ad.region, ad.city)
    if not ad.title and not ad.size:
        # Divar renders the page on its server only some of the time; after a few
        # reads it may send just the empty shell, which fills in within a browser.
        raise ImportFailed("سایت آگهی الان صفحه کامل را نفرستاد؛ چند دقیقه دیگر دوباره امتحان کنید یا اطلاعات را دستی وارد کنید")
    return ad


def _image_host(url):
    host = (urlsplit(url).hostname or "").lower()
    return urlsplit(url).scheme == "https" and any(host == h or host.endswith("." + h) for h in IMAGE_HOSTS)


def _save_image(url):
    """One photo of an ad as JPEG bytes, or None. It is decoded and written
    again, so what is stored is a plain image whatever the link served."""
    if not _image_host(url):
        return None
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=(4, 10), stream=True, allow_redirects=False)
        if r.status_code != 200:
            return None
        body = b""
        for chunk in r.iter_content(64 * 1024):
            body += chunk
            if len(body) > MAX_IMAGE_BYTES:
                return None
        return to_jpeg(body)
    except requests.RequestException as e:
        log.warning("ad photo failed: %s", type(e).__name__)
        return None


def download_images(urls):
    """The photos at these links, in the same order; None for one that failed."""
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(_save_image, urls))


def _locate(ad):
    """Asks Neshan about the ad's point. Reads only: a neighborhood new to
    the CRM is stored when a file is saved at this point."""
    from apps.crm.services import places
    from apps.integrations.neshan import NeshanError
    if ad.lat is None:
        return False
    try:
        r = places.lookup(round(ad.lat, 5), round(ad.lng, 5))
    except NeshanError as e:
        log.warning("ad place lookup failed: %s", e)
        return False
    prov, city, outside = places.find_city(r)
    dist, hood = (None, None) if outside else places.read(r, city)
    ad.prov_id, ad.city_id = (prov.pk if prov else None), (city.pk if city else None)
    ad.dist_id, ad.hood_id = (dist.pk if dist else None), (hood.pk if hood else None)
    ad.province, ad.city = (prov.name if prov else ad.province), (city.name if city else ad.city)
    ad.region = hood.name if hood else (r["neighbourhood"] or ad.region)
    ad.address = r["formatted_address"]
    if not hood and r["neighbourhood"]:
        ad.notes.append(f"محله «{r['neighbourhood']}» با ساخت فایل از روی نقطه ثبت می‌شود")
    if not ad.exact_point:
        ad.notes.append("نقطه این آگهی تقریبی است؛ محله را بررسی کنید")
    return True


def fetch(url):
    html, final = _download(url.strip())
    ad = parse(html, final)
    if not _locate(ad) and ad.region and not ad.hood_id:
        ad.notes.append(f"محله «{ad.region}» در فهرست محله‌های CRM پیدا نشد؛ دستی انتخاب کنید")
    return ad
