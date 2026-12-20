"""Ad lifecycle of a property file, kept in sync with vumelk.ir.

Ad:   none → draft → pending → published / rejected → inactive
      «draft» is an ad the CRM created that still waits for the user to finish
      it (tariff, payment) in the Vumelk panel; see apps/integrations/vumelk.py.
File: reserving, selling or archiving a file deactivates its ad; deleting the
      ad archives the file (never deletes it).

Every ad of the agency is mirrored in the Ad model. An ad placed directly on
the site shows up in «آگهی‌های ویوملک» until someone registers it as a file
(to_property), which asks only for what the ad cannot know: owner, exact
address, floor price.

Edits on either side carry the platform's ad version: we send it as If-Match,
and a webhook or sync result is applied only when its version is newer than
the one we hold, which also keeps our own changes from bouncing back.
"""
import logging
import uuid

from django.utils import timezone

from apps.accounts.models import Member
from apps.crm.models import Ad, Neighborhood, Notification, Property, VisitRequest
from apps.integrations import outbox
from apps.integrations.vumelk import (Conflict, NotReady, Offline, VumelkError, _num, ad_status, ad_to_fields, client,
                                      floor_number)

log = logging.getLogger("apps.ads")
CLOSING = ("reserved", "sold", "archived")
LIVE = ("draft", "pending", "published")


def _fail(prop, member, what, reason=""):
    prop.sync_error = True
    prop.save(update_fields=["sync_error"])
    prop.log.create(by=member, text=f"{what} ناموفق" + (f": {reason}" if reason else " (خطای همگام‌سازی)"))


def _queue(kind, prop, member, error, log_it=True):
    """Vumelk did not answer: mark the file and let vumelk_worker send it again."""
    log.warning("%s for %s queued: %s", kind, prop.pk, error)
    prop.sync_error = True
    prop.save(update_fields=["sync_error"])
    if log_it:
        prop.log.create(by=member, text="ویوملک در دسترس نبود · ارسال خودکار تکرار می‌شود")
    outbox.enqueue(kind, prop, error)


def _take(prop, res):
    """Copies the ad id, version and completion page the platform returned."""
    if res.get("id"):
        prop.ad_id = str(res["id"])
    if res.get("version") is not None:
        prop.ad_version = int(res["version"])
    if res.get("completePath"):
        prop.ad_complete_path = res["completePath"]
    _tie_place(prop, res)


def _tie_place(prop, res):
    """Keeps the ids of a place the platform found or registered by its name."""
    nb = prop.neighborhood
    for row, value in ((nb, res.get("zoneId")), (nb.district if nb else None, res.get("areaId"))):
        ref = _num(value)
        if row and ref and not row.vumelk_id and not type(row).objects.filter(vumelk_id=ref).exists():
            row.vumelk_id = ref
            row.save(update_fields=["vumelk_id"])


def publish(prop, member, return_url):
    """Sends the file to Vumelk as an ad.

    Returns (url, error). url is the Vumelk panel page where the user finishes
    the ad and pays for it — empty when nothing is left to do there. error is
    a message for the user when the file could not be sent.
    """
    api = client()
    try:
        if not prop.ad_id:
            if not prop.ad_request_key:
                prop.ad_request_key = uuid.uuid4().hex
                prop.save(update_fields=["ad_request_key"])
            res = api.create_draft(prop, return_url, prop.ad_request_key)
            prop.ad_request_key = ""
            _take(prop, res)
            prop.log.create(by=member, text="پیش‌نویس آگهی در ویوملک ساخته شد")
        elif prop.ad_status == "rejected":
            _take(prop, api.update_ad(prop))
            res = api.submit_ad(prop)
            _take(prop, res)
            prop.log.create(by=member, text="آگهی اصلاح و دوباره برای تأیید ارسال شد")
        elif prop.ad_status in ("inactive", "none"):
            res = api.activate_ad(prop, return_url)
            _take(prop, res)
            prop.log.create(by=member, text="درخواست انتشار دوباره آگهی")
        elif prop.ad_status == "draft":
            res = api.update_ad(prop)
            _take(prop, res)
        else:
            return "", None
    except (NotReady, Offline) as e:
        prop.log.create(by=member, text=f"ارسال آگهی ممکن نشد: {e}")
        return "", str(e)
    except Conflict as e:
        prop.ad_version = e.current.get("version") or prop.ad_version
        _fail(prop, member, "ارسال آگهی", "آگهی هم‌زمان در ویوملک ویرایش شده است")
        prop.save(update_fields=["ad_version"])
        return "", "آگهی در همین فاصله در ویوملک ویرایش شده است. «تلاش دوباره» نسخه CRM را جایگزین می‌کند."
    except VumelkError as e:
        log.warning("publish %s failed: %s", prop.code, e)
        _fail(prop, member, "ارسال آگهی")
        return "", "ارسال به ویوملک ناموفق بود · تلاش دوباره را بزنید"
    prop.sync_error = False
    prop.reject_reason = ""
    apply_status(prop, ad_status(res.get("status") or "draft"))
    if prop.ad_status != "draft":
        return "", None
    try:
        return api.sso_ticket(member, prop.ad_complete_path), None
    except VumelkError as e:
        log.warning("sso ticket for %s failed: %s", prop.code, e)
        msg = str(e) if isinstance(e, NotReady) else "ورود خودکار به پنل ویوملک ممکن نشد"
        return "", f"پیش‌نویس آگهی ساخته شد، ولی {msg}. از دکمه «تکمیل و پرداخت در ویوملک» دوباره امتحان کنید."


def complete_url(prop, member):
    """A fresh sign-in link to the page where the draft is finished."""
    return client().sso_ticket(member, prop.ad_complete_path)


def refresh(prop):
    """Pulls the current ad state; returns True if the status changed."""
    if not prop.ad_id or prop.ad_status == "none":
        return False
    try:
        res = client().get_ad(prop)
    except VumelkError as e:
        log.warning("status %s failed: %s", prop.code, e)
        return False
    _take(prop, res)
    return apply_status(prop, ad_status(res.get("status") or prop.ad_status), res.get("rejectReason") or "",
                        res.get("views"), res.get("calls"))


def mirror(prop):
    """Brings the Ad row of a file's ad in line with the file."""
    if not prop.ad_id or prop.ad_status == "none":
        return
    ad, _ = Ad.objects.get_or_create(agency=prop.agency, vumelk_id=prop.ad_id)
    Ad.objects.filter(property=prop).exclude(pk=ad.pk).update(property=None)
    ad.property, ad.agent, ad.status, ad.reject_reason = prop, prop.agent, prop.ad_status, prop.reject_reason
    ad.version = prop.ad_version or ad.version
    ad.title, ad.deal, ad.size, ad.rooms = prop.title, prop.deal, prop.size, prop.rooms
    ad.price, ad.deposit, ad.rent, ad.neighborhood = prop.price, prop.deposit, prop.rent, prop.neighborhood
    ad.views, ad.calls = prop.views, prop.calls
    ad.save()


def _archive(prop, text, member=None):
    if prop.ad_id:
        Ad.objects.filter(agency=prop.agency, vumelk_id=prop.ad_id).update(status="deleted")
    prop.ad_status, prop.ad_id, prop.ad_version, prop.ad_complete_path = "none", None, None, ""
    prop.status = "archived"
    prop.touch()
    prop.save()
    prop.log.create(by=member, text=text)
    return True


def apply_status(prop, status, reason="", views=None, calls=None):
    if status == "deleted":
        return _archive(prop, "آگهی در ویوملک حذف شد · فایل آرشیو شد")
    changed = status != prop.ad_status
    if views is not None:
        prop.views = views
    if calls is not None:
        prop.calls = calls
    if changed:
        before = prop.ad_status
        prop.ad_status = status
        if status == "pending":
            prop.ad_pending_since = timezone.now()
            if before == "draft":
                prop.log.create(text="آگهی در ویوملک تکمیل و پرداخت شد · در انتظار تأیید")
        elif status == "published":
            prop.synced_at = timezone.now()
            prop.reject_reason = ""
            if prop.status in ("received", "pricing", "inspection"):
                prop.status = "active"
            prop.log.create(text="آگهی منتشر شد")
            Notification.objects.create(agency=prop.agency, member=prop.agent, tone="green",
                                        text=f"آگهی {prop.code} در ویوملک منتشر شد", url=f"/files/{prop.pk}/?tab=ad")
        elif status == "rejected":
            prop.reject_reason = reason or "دلیل از ویوملک دریافت نشد."
            prop.log.create(text=f"آگهی رد شد: {prop.reject_reason}")
            Notification.objects.create(agency=prop.agency, member=prop.agent, tone="red",
                                        text=f"آگهی {prop.code} رد شد", url=f"/files/{prop.pk}/?tab=ad")
        elif status == "inactive" and before in ("pending", "published"):
            prop.log.create(text="آگهی در ویوملک غیرفعال شد")
    prop.save()
    mirror(prop)
    return changed


def deactivate(prop, member, log_text="غیرفعال‌سازی آگهی"):
    try:
        client().deactivate_ad(prop)
    except VumelkError as e:
        _queue("deactivate_ad", prop, member, e)
    prop.ad_status = "inactive"
    prop.touch()
    prop.save()
    mirror(prop)
    prop.log.create(by=member, text=log_text)


def delete(prop, member):
    """True when deleted, "queued" when Vumelk was unreachable and the worker
    will retry, False when Vumelk refused."""
    try:
        client().delete_ad(prop)
    except (Conflict, NotReady):
        _fail(prop, member, "حذف آگهی")
        return False
    except VumelkError as e:
        _queue("delete_ad", prop, member, e)
        return "queued"
    return _archive(prop, "آگهی حذف شد · فایل آرشیو شد", member)


def push_update(prop, member):
    """Sends an edited file to its ad. Rejected ads wait for «ارسال دوباره»."""
    if prop.ad_status not in LIVE or not prop.ad_id:
        return
    try:
        _take(prop, client().update_ad(prop))
        prop.synced_at = timezone.now()
        prop.sync_error = False
    except Conflict as e:
        prop.ad_version = e.current.get("version") or prop.ad_version
        prop.sync_error = True
        prop.log.create(by=member, text="تعارض: آگهی هم‌زمان در ویوملک ویرایش شده است · تغییرات CRM ارسال نشد")
    except NotReady as e:
        prop.sync_error = True
        prop.log.create(by=member, text=f"به‌روزرسانی آگهی ممکن نشد: {e}")
    except VumelkError as e:
        prop.sync_error = True
        _queue("push_ad", prop, member, e, log_it=False)
    prop.save(update_fields=["synced_at", "sync_error", "ad_version"])
    mirror(prop)


def set_status(prop, status, member):
    """Changes the file status; closing statuses deactivate a live ad."""
    prop.status = status
    extra = ""
    if status in CLOSING and prop.ad_status in LIVE:
        try:
            client().deactivate_ad(prop)
        except VumelkError as e:
            prop.sync_error = True
            outbox.enqueue("deactivate_ad", prop, e)
        prop.ad_status = "inactive"
        extra = " · آگهی غیرفعال شد"
    prop.touch()
    prop.save()
    mirror(prop)
    prop.log.create(by=member, text=f"وضعیت: {prop.get_status_display()}{extra}")
    return bool(extra)


def agent_for(agency, user_ref="", mobile=""):
    """The CRM member behind a platform user, falling back to the agency manager."""
    qs = Member.objects.filter(agency=agency, active=True)
    agent = qs.filter(user__vumelk_user_id=user_ref).first() if user_ref else None
    agent = agent or (qs.filter(mobile=mobile).first() if mobile else None)
    return agent or qs.filter(role=Member.MANAGER).first()


PUBLIC_FIELDS = [("title", "عنوان"), ("description", "توضیحات"), ("deal", "نوع معامله"), ("estate_type", "نوع ملک"),
                 ("usage_type", "کاربری"), ("size", "متراژ"), ("rooms", "خواب"), ("year", "سال ساخت"),
                 ("price", "قیمت"), ("deposit", "ودیعه"), ("rent", "اجاره"), ("swap", "معاوضه"), ("features", "امکانات")]


def _apply_remote(prop, f):
    """Copies a newer public view from the platform onto the file."""
    changed = [label for name, label in PUBLIC_FIELDS if getattr(prop, name) != f[name]]
    old_price = prop.price
    for name, _ in PUBLIC_FIELDS:
        setattr(prop, name, f[name])
    if f["floor"] and floor_number(prop.floor) != floor_number(f["floor"]):
        prop.floor = f["floor"]
        changed.append("طبقه")
    nb = Neighborhood.objects.filter(vumelk_id=f["zone_ref"]).first() if f["zone_ref"] else None
    if nb and nb.pk != prop.neighborhood_id:
        prop.neighborhood = nb
        changed.append("محله")
    if prop.deal == "sale" and prop.price and prop.price != old_price:
        prop.price_history.create(value=prop.price)
        if prop.floor_price and prop.floor_price > prop.price:
            prop.floor_price = prop.price
    if changed:
        prop.version += 1
        prop.touch()
        prop.log.create(text="ویرایش آگهی در ویوملک: " + "، ".join(changed))


def _store(agency, f, raw):
    """Upserts the Ad row from a platform resource; returns (ad, created), or (None, False) for a stale one."""
    ad = Ad.objects.filter(agency=agency, vumelk_id=f["ad_id"]).first()
    created = ad is None
    if ad and f["version"] and ad.version and f["version"] < ad.version:
        return None, False
    ad = ad or Ad(agency=agency, vumelk_id=f["ad_id"])
    ad.agent = agent_for(agency, f["user_ref"], f["agent_mobile"]) or ad.agent
    ad.status = f["status"]
    ad.reject_reason, ad.version = f["reject_reason"], f["version"] or ad.version
    ad.title, ad.deal, ad.size, ad.rooms = f["title"], f["deal"], f["size"], f["rooms"]
    ad.price, ad.deposit, ad.rent = f["price"], f["deposit"], f["rent"]
    ad.neighborhood = Neighborhood.objects.filter(vumelk_id=f["zone_ref"]).first() if f["zone_ref"] else None
    ad.place = f["place"] or (ad.neighborhood.name if ad.neighborhood else "")
    ad.image, ad.public_url = f["image"] or ad.image, f["public_url"] or ad.public_url
    ad.views, ad.calls = f["views"], f["calls"]
    ad.data, ad.remote_updated_at = raw, f["updated_at"] or ad.remote_updated_at
    ad.save()
    return ad, created


def import_ad(agency, raw):
    """Takes one ad resource from the platform (webhook or sync).

    The Ad row is always refreshed. If the ad belongs to a file, the file
    takes the newer public view, status and numbers. A new ad that is not a
    file yet waits in «آگهی‌های ویوملک». Returns (ad or None, created).
    """
    f = ad_to_fields(raw)
    if not f["ad_id"]:
        return None, False
    prop = Property.objects.filter(agency=agency, ad_id=f["ad_id"]).first()
    ad, created = _store(agency, f, raw)
    if prop:
        if f["status"] == "deleted":
            _archive(prop, "آگهی در ویوملک حذف شد · فایل آرشیو شد")
            return ad, False
        if f["version"] and f["version"] > (prop.ad_version or 0):
            _apply_remote(prop, f)
            prop.ad_version = f["version"]
        if f["complete_path"]:
            prop.ad_complete_path = f["complete_path"]
        prop.synced_at = timezone.now()
        apply_status(prop, f["status"], f["reject_reason"], f["views"], f["calls"])
        return ad, False
    if ad and created and ad.status not in ("deleted", "draft"):
        Notification.objects.create(agency=agency, member=ad.agent, tone="info",
                                    text=f"آگهی جدید در ویوملک: {ad.title or ad.vumelk_id} · می‌توانید آن را به‌عنوان فایل ثبت کنید",
                                    url="/ads/?q=" + ad.vumelk_id)
    return ad, created


def reassign(ad, agent):
    """The ad moved to another consultant on the platform; its file and open visits follow."""
    ad.agent = agent
    ad.save(update_fields=["agent"])
    if ad.property_id and ad.property.agent_id != agent.pk:
        prop = ad.property
        prop.agent = agent
        prop.touch()
        prop.save()
        prop.log.create(text=f"مشاور آگهی در ویوملک تغییر کرد: {agent.name}")
    for v in ad.visit_requests.filter(status__in=VisitRequest.OPEN).select_related("activity"):
        v.agent = agent
        v.save(update_fields=["agent"])
        if v.activity_id and v.activity.status == "planned":
            v.activity.agent = agent
            v.activity.save(update_fields=["agent"])


def to_property(ad, member, owner, address, floor_price=None, price_note="", status="active", note="", neighborhood=None):
    """Registers an ad as a property file. The public part comes from the ad;
    the caller supplies what only the agency knows."""
    f = ad_to_fields(ad.data) if ad.data else None
    nb = neighborhood or ad.neighborhood
    prop = Property(
        agency=ad.agency, agent=ad.agent or member, owner=owner, ad_id=ad.vumelk_id, ad_status=ad.status,
        ad_version=ad.version, reject_reason=ad.reject_reason, visibility="public", status=status,
        title=ad.title or "آگهی ویوملک", deal=ad.deal, size=ad.size, rooms=ad.rooms, price=ad.price,
        deposit=ad.deposit, rent=ad.rent, neighborhood=nb,
        address=address, note=note, price_note=price_note, views=ad.views, calls=ad.calls, synced_at=timezone.now(),
    )
    if f:
        prop.estate_type, prop.usage_type, prop.floor, prop.year = f["estate_type"], f["usage_type"], f["floor"], f["year"]
        prop.features, prop.description, prop.swap = f["features"], f["description"], f["swap"]
        prop.ad_complete_path = f["complete_path"]
    if prop.deal == "sale" and prop.price:
        prop.floor_price = min(floor_price or prop.price, prop.price)
    prop.save()
    prop.log.create(by=member, text=f"از آگهی {ad.vumelk_id} ویوملک ثبت شد")
    if prop.price:
        prop.price_history.create(value=prop.price, by=member)
    ad.property = prop
    ad.save(update_fields=["property"])
    for v in ad.visit_requests.select_related("lead", "activity"):
        if v.lead_id and not v.lead.property_id:
            v.lead.property = prop
            v.lead.save(update_fields=["property"])
        if v.activity_id and not v.activity.property_id:
            v.activity.property = prop
            v.activity.save(update_fields=["property"])
    return prop
