from django.db import models
from django.utils import timezone

from apps.integrations import vault


class WebhookEvent(models.Model):
    """Every webhook the platform delivers, kept by its event id.

    Deliveries are retried by the platform, so the same id can arrive more
    than once; only the first one is applied. Events the CRM does not handle
    yet are stored too (processed=False) and can be replayed later.
    """

    event_id = models.CharField(max_length=64, unique=True)
    event = models.CharField(max_length=40, db_index=True)
    agency_ref = models.CharField(max_length=64, blank=True)
    payload = models.JSONField()
    processed = models.BooleanField(default=False)
    error = models.CharField(max_length=300, blank=True)
    received_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-received_at"]

    def __str__(self):
        return f"{self.event} · {self.event_id}"


class NeshanConfig(models.Model):
    """Neshan map keys, one row for the whole CRM, set by a superuser in /admin/.

    Keys are stored encrypted (see vault.py); read them through service_key
    and map_key.
    """
    enabled = models.BooleanField("نقشه نشان فعال است", default=True)
    service_key_enc = models.TextField(blank=True, editable=False)
    map_key_enc = models.TextField(blank=True, editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "تنظیمات نقشه نشان"
        verbose_name_plural = "تنظیمات نقشه نشان"

    def __str__(self):
        return "تنظیمات نقشه نشان"

    @classmethod
    def load(cls):
        return cls.objects.filter(pk=1).first() or cls(pk=1)

    @property
    def service_key(self):
        return vault.decrypt(self.service_key_enc) if self.enabled else ""

    @service_key.setter
    def service_key(self, value):
        self.service_key_enc = vault.encrypt(value)

    @property
    def map_key(self):
        return vault.decrypt(self.map_key_enc) if self.enabled else ""

    @map_key.setter
    def map_key(self, value):
        self.map_key_enc = vault.encrypt(value)

    def hint(self, name):
        """Only the last characters, for telling keys apart in the admin."""
        token = getattr(self, f"{name}_enc")
        if not token:
            return "ثبت نشده"
        try:
            return "ثبت شده · …" + vault.decrypt(token)[-4:]
        except vault.VaultError:
            return "ثبت شده · با کلید رمزنگاری فعلی باز نمی‌شود"


class OutboundJob(models.Model):
    """A change the CRM could not deliver to Vumelk at once.

    The change itself stays on the file; the job only says what to send.
    vumelk_worker retries it seconds later with a growing pause, so a short
    outage on vumelk.ir needs nobody to press «تلاش دوباره». One open job per
    file and kind: a newer edit rides on the job already waiting.
    """
    KINDS = [("push_ad", "به‌روزرسانی آگهی"), ("deactivate_ad", "غیرفعال‌سازی آگهی"), ("delete_ad", "حذف آگهی")]

    kind = models.CharField(max_length=20, choices=KINDS)
    property = models.ForeignKey("crm.Property", on_delete=models.CASCADE, related_name="outbound_jobs")
    attempts = models.PositiveIntegerField(default=0)
    next_at = models.DateTimeField(default=timezone.now, db_index=True)
    last_error = models.CharField(max_length=300, blank=True)
    done = models.BooleanField(default=False)
    failed = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["next_at"]
        verbose_name = "ارسال در صف به ویوملک"
        verbose_name_plural = "صف ارسال به ویوملک"
        constraints = [models.UniqueConstraint(fields=["kind", "property"], condition=models.Q(done=False),
                                               name="one_open_job_per_kind")]

    def __str__(self):
        return f"{self.get_kind_display()} · {self.property_id}"
