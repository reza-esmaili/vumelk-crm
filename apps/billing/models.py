"""CRM subscriptions. Independent of Vumelk: plans, prices, payments and
invoices live here; Vumelk only tells us who the agency and its members are.

Amounts are in toman, like the rest of the CRM. The bank gateway takes rials
(BILLING["RIAL_FACTOR"]) and the Vumelk wallet takes VUMELK["AMOUNT_FACTOR"].

Every numeric rule (trial, grace, reminders, VAT, plan prices and seats) is
edited in the Django admin; nothing here is hard-coded per agency.
"""
from django.db import models
from django.utils import timezone


class BillingConfig(models.Model):
    """One row (pk=1): the subscription rules, edited in the admin."""

    trial_days = models.PositiveSmallIntegerField("روزهای دوره آزمایشی", default=14, help_text="۰ یعنی بدون دوره آزمایشی")
    trial_max_agents = models.PositiveSmallIntegerField("سقف مشاور در دوره آزمایشی", default=2)
    trial_max_secretaries = models.PositiveSmallIntegerField("سقف منشی در دوره آزمایشی", default=1)
    grace_days = models.PositiveSmallIntegerField("روزهای مهلت پس از پایان اشتراک", default=7)
    reminder_days = models.CharField("یادآوری پیش از پایان (روز)", max_length=40, default="7,3,1",
                                     help_text="با ویرگول جدا کنید، مثل 7,3,1")
    vat_percent = models.DecimalField("درصد مالیات بر ارزش افزوده", max_digits=5, decimal_places=2, default=10)
    retention_days = models.PositiveIntegerField("نگه‌داری داده پس از انقضا (روز)", default=180,
                                                 help_text="پس از این مدت فقط هشدار ثبت می‌شود؛ هیچ داده‌ای خودکار حذف نمی‌شود.")
    gateway_enabled = models.BooleanField("پرداخت با درگاه بانکی", default=True)
    wallet_enabled = models.BooleanField("پرداخت از کیف پول ویوملک", default=True)
    seller_name = models.CharField("نام فروشنده در فاکتور", max_length=150, blank=True)
    seller_national_id = models.CharField("شناسه ملی فروشنده", max_length=20, blank=True)
    seller_economic_code = models.CharField("کد اقتصادی فروشنده", max_length=20, blank=True)
    seller_address = models.CharField("نشانی فروشنده", max_length=300, blank=True)
    last_invoice_no = models.PositiveIntegerField("آخرین شماره فاکتور", default=0)

    class Meta:
        verbose_name = verbose_name_plural = "تنظیمات اشتراک"

    def __str__(self):
        return "تنظیمات اشتراک"

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get(cls):
        return cls.objects.get_or_create(pk=1)[0]

    @property
    def reminders(self):
        out = []
        for part in (self.reminder_days or "").replace("،", ",").split(","):
            part = part.strip()
            if part.isdigit():
                out.append(int(part))
        return sorted(set(out), reverse=True)


class Plan(models.Model):
    name = models.CharField("نام طرح", max_length=80)
    code = models.SlugField("کد", unique=True)
    duration_days = models.PositiveSmallIntegerField("مدت (روز)", default=30, help_text="ماهانه ۳۰، سه‌ماهه ۹۰، شش‌ماهه ۱۸۰، سالانه ۳۶۵")
    price = models.PositiveBigIntegerField("قیمت (تومان، بدون مالیات)")
    max_agents = models.PositiveSmallIntegerField("سقف مشاور", default=5)
    max_secretaries = models.PositiveSmallIntegerField("سقف منشی", default=1)
    description = models.CharField("توضیح کوتاه", max_length=200, blank=True)
    features = models.TextField("ویژگی‌ها", blank=True, help_text="هر ویژگی در یک خط")
    is_active = models.BooleanField("قابل خرید", default=True)
    is_public = models.BooleanField("نمایش در فهرست طرح‌ها", default=True,
                                    help_text="طرح غیرعمومی فقط از ادمین به آژانس داده می‌شود")
    sort_order = models.PositiveSmallIntegerField("ترتیب", default=0)

    class Meta:
        verbose_name = "طرح اشتراک"
        verbose_name_plural = "طرح‌های اشتراک"
        ordering = ["sort_order", "duration_days", "price"]

    def __str__(self):
        return self.name

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.is_active and not self.price:
            raise ValidationError({"price": "طرح قابل خرید باید قیمت داشته باشد."})

    @property
    def feature_list(self):
        return [f.strip() for f in (self.features or "").splitlines() if f.strip()]

    @property
    def monthly(self):
        return round(self.price * 30 / max(self.duration_days, 1))


class Period(models.Model):
    """A stretch of time an agency may use the CRM. Paid periods queue one after another."""

    TRIAL, PAID, GIFT = "trial", "paid", "gift"
    KINDS = [(TRIAL, "آزمایشی"), (PAID, "پرداختی"), (GIFT, "هدیه / پشتیبانی")]

    agency = models.ForeignKey("accounts.Agency", on_delete=models.CASCADE, related_name="billing_periods", verbose_name="آژانس")
    kind = models.CharField("نوع", max_length=8, choices=KINDS, default=PAID)
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, null=True, blank=True, verbose_name="طرح")
    order = models.OneToOneField("Order", on_delete=models.SET_NULL, null=True, blank=True, related_name="period")
    starts_at = models.DateTimeField("شروع")
    ends_at = models.DateTimeField("پایان")
    max_agents = models.PositiveSmallIntegerField("سقف مشاور")
    max_secretaries = models.PositiveSmallIntegerField("سقف منشی")
    note = models.CharField("یادداشت", max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "دوره اشتراک"
        verbose_name_plural = "دوره‌های اشتراک"
        ordering = ["starts_at"]
        indexes = [models.Index(fields=["agency", "ends_at"])]

    def __str__(self):
        return f"{self.agency} · {self.get_kind_display()}"


class TrialClaim(models.Model):
    """One trial per agency and per manager mobile, so a new agency record does not earn another."""

    key = models.CharField(max_length=80, unique=True)
    agency = models.ForeignKey("accounts.Agency", on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)


class Coupon(models.Model):
    code = models.CharField("کد", max_length=40, unique=True)
    percent = models.PositiveSmallIntegerField("درصد تخفیف", default=0)
    amount = models.PositiveBigIntegerField("مبلغ تخفیف (تومان)", default=0)
    max_uses = models.PositiveIntegerField("سقف استفاده کل", default=0, help_text="۰ یعنی بی‌سقف")
    once_per_agency = models.BooleanField("یک بار برای هر آژانس", default=True)
    first_purchase_only = models.BooleanField("فقط خرید اول", default=False)
    plans = models.ManyToManyField(Plan, blank=True, verbose_name="طرح‌های مجاز", help_text="خالی یعنی همه طرح‌ها")
    valid_from = models.DateTimeField("از", null=True, blank=True)
    valid_to = models.DateTimeField("تا", null=True, blank=True)
    active = models.BooleanField("فعال", default=True)
    used = models.PositiveIntegerField("دفعات استفاده", default=0, editable=False)

    class Meta:
        verbose_name = "کد تخفیف"
        verbose_name_plural = "کدهای تخفیف"

    def __str__(self):
        return self.code


class Order(models.Model):
    NEW, RENEW, UPGRADE = "new", "renew", "upgrade"
    KINDS = [(NEW, "خرید"), (RENEW, "تمدید"), (UPGRADE, "ارتقا")]
    GATEWAY, WALLET, FREE = "gateway", "wallet", "free"
    METHODS = [(GATEWAY, "درگاه بانکی"), (WALLET, "کیف پول ویوملک"), (FREE, "بدون پرداخت")]
    PENDING, PAID, FAILED, CANCELED, REFUNDED = "pending", "paid", "failed", "canceled", "refunded"
    STATUSES = [(PENDING, "در انتظار پرداخت"), (PAID, "پرداخت‌شده"), (FAILED, "ناموفق"), (CANCELED, "لغو"), (REFUNDED, "بازگشت وجه")]

    agency = models.ForeignKey("accounts.Agency", on_delete=models.PROTECT, related_name="billing_orders", verbose_name="آژانس")
    buyer = models.ForeignKey("accounts.Member", on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="خریدار")
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, verbose_name="طرح")
    kind = models.CharField("نوع", max_length=8, choices=KINDS)
    method = models.CharField("روش پرداخت", max_length=8, choices=METHODS)
    status = models.CharField("وضعیت", max_length=9, choices=STATUSES, default=PENDING)
    # price copied at purchase time, so a later price change does not touch this order
    base = models.PositiveBigIntegerField("قیمت طرح")
    credit = models.PositiveBigIntegerField("اعتبار باقی‌مانده دوره قبل", default=0)
    discount = models.PositiveBigIntegerField("تخفیف", default=0)
    coupon = models.ForeignKey(Coupon, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="کد تخفیف")
    vat_percent = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    vat = models.PositiveBigIntegerField("مالیات", default=0)
    total = models.PositiveBigIntegerField("مبلغ نهایی (تومان)")
    invoice_no = models.PositiveIntegerField("شماره فاکتور", null=True, blank=True, unique=True)
    buyer_name = models.CharField(max_length=120, blank=True)
    buyer_mobile = models.CharField(max_length=11, blank=True)
    agency_name = models.CharField(max_length=150, blank=True)
    paid_at = models.DateTimeField("زمان پرداخت", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "سفارش"
        verbose_name_plural = "سفارش‌ها و فاکتورها"
        ordering = ["-created_at"]

    def __str__(self):
        return f"سفارش {self.pk} · {self.agency_name}"

    @property
    def subtotal(self):
        return self.base - self.credit - self.discount


class Payment(models.Model):
    PNA, WALLET = "pna", "wallet"
    PROVIDERS = [(PNA, "درگاه پرداخت نوین (PNA)"), (WALLET, "کیف پول ویوملک")]
    CREATED, REDIRECTED, CONFIRMED, FAILED, UNKNOWN = "created", "redirected", "confirmed", "failed", "unknown"
    STATUSES = [(CREATED, "ساخته شد"), (REDIRECTED, "به درگاه رفت"), (CONFIRMED, "تأیید شد"), (FAILED, "ناموفق"),
                (UNKNOWN, "نامعلوم، در انتظار پیگیری")]

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="payments")
    provider = models.CharField("روش", max_length=8, choices=PROVIDERS)
    # sent to the gateway as OrderId; unique across every payment the CRM ever made
    ref = models.PositiveBigIntegerField("شناسه سفارش در درگاه", unique=True)
    amount = models.PositiveBigIntegerField("مبلغ ارسالی (واحد درگاه)")
    token = models.CharField(max_length=200, blank=True, db_index=True)
    status = models.CharField("وضعیت", max_length=10, choices=STATUSES, default=CREATED)
    rrn = models.CharField("شماره مرجع", max_length=40, blank=True)
    card = models.CharField("کارت", max_length=30, blank=True)
    wallet_debit_id = models.CharField(max_length=64, blank=True)
    error = models.CharField(max_length=300, blank=True)
    raw = models.JSONField(default=dict, blank=True)
    tries = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "پرداخت"
        verbose_name_plural = "پرداخت‌ها"
        ordering = ["-created_at"]

    def note(self, key, value):
        self.raw = {**(self.raw or {}), key: value}


class Event(models.Model):
    """History of an agency's subscription, for support and audit."""

    agency = models.ForeignKey("accounts.Agency", on_delete=models.CASCADE, related_name="billing_events")
    kind = models.CharField(max_length=30)
    text = models.CharField(max_length=300)
    actor = models.CharField(max_length=120, blank=True)
    # set for things that must happen once (a reminder for a given end date)
    dedupe = models.CharField(max_length=120, unique=True, null=True, blank=True)
    data = models.JSONField(default=dict, blank=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "رویداد اشتراک"
        verbose_name_plural = "تاریخچه اشتراک"
        ordering = ["-at"]


def next_invoice_no():
    """Sequential invoice numbers without gaps or repeats (call inside a transaction)."""
    cfg = BillingConfig.objects.select_for_update().get_or_create(pk=1)[0]
    cfg.last_invoice_no += 1
    cfg.save(update_fields=["last_invoice_no"])
    return cfg.last_invoice_no
