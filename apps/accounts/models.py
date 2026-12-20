import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone


class User(AbstractUser):
    """A person who signs in with their Vumelk account."""

    mobile = models.CharField("موبایل", max_length=11, unique=True, null=True, blank=True)
    vumelk_user_id = models.CharField(max_length=64, unique=True, null=True, blank=True)
    display_name = models.CharField("نام نمایشی", max_length=120, blank=True)
    # Local sign-in (CRM_AUTH_MODE=local): set with a temporary password, cleared once the user picks their own.
    must_change_password = models.BooleanField("باید رمز را عوض کند", default=False)

    @property
    def name(self):
        return self.display_name or self.get_full_name() or self.username


class Agency(models.Model):
    name = models.CharField("نام آژانس", max_length=150)
    branch = models.CharField("شعبه", max_length=150, blank=True)
    vumelk_agency_id = models.CharField(max_length=64, unique=True, null=True, blank=True)
    vumelk_connected = models.BooleanField("پروفایل ویوملک متصل است", default=False)
    # set by agency.suspended / agency.approved from Vumelk; closes the CRM to every member
    suspended = models.BooleanField("تعلیق در ویوملک", default=False)
    # updatedAt of the newest ad pulled by sync_vumelk; the next run asks only for newer changes.
    vumelk_synced_at = models.DateTimeField(null=True, blank=True)
    vumelk_visits_synced_at = models.DateTimeField(null=True, blank=True)
    # bumped on every change open pages should hear about; /live/ compares it
    live_version = models.BigIntegerField(default=0, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "آژانس"
        verbose_name_plural = "آژانس‌ها"

    def __str__(self):
        return self.name


DEAL_SCOPES = [("sale", "خرید و فروش"), ("rent", "رهن و اجاره"), ("both", "هر دو")]


class Member(models.Model):
    MANAGER, AGENT, SECRETARY = "manager", "agent", "secretary"
    ROLES = [(AGENT, "مشاور"), (SECRETARY, "منشی / کارشناس فایل"), (MANAGER, "مدیر آژانس")]

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships", null=True, blank=True)
    name = models.CharField("نام", max_length=120)
    mobile = models.CharField("موبایل", max_length=11)
    role = models.CharField("نقش", max_length=12, choices=ROLES, default=AGENT)
    active = models.BooleanField(default=True)
    pending = models.BooleanField("دعوت در انتظار پذیرش", default=False)
    # What deals the consultant works on, and the neighborhoods they know best;
    # both feed the referral suggestions (apps/crm/services/routing.py).
    deal_scope = models.CharField("حوزه کاری", max_length=4, choices=DEAL_SCOPES, default="both")
    regions = models.ManyToManyField("crm.Neighborhood", blank=True, related_name="specialists", verbose_name="محله‌های تخصصی")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "عضو آژانس"
        verbose_name_plural = "اعضای آژانس"
        unique_together = [("agency", "mobile")]
        ordering = ["id"]

    def __str__(self):
        return f"{self.name} · {self.get_role_display()}"

    @property
    def initials(self):
        return (self.name or "?")[:1]

    @property
    def first_name(self):
        return (self.name or "").split(" ")[0]

    @property
    def is_manager(self):
        return self.role == self.MANAGER

    @property
    def is_agent(self):
        return self.role == self.AGENT

    @property
    def is_secretary(self):
        return self.role == self.SECRETARY

    def works_on(self, deal):
        return self.deal_scope in (deal, "both")


class OTPCode(models.Model):
    """Second factor after Vumelk SSO: a 5-digit SMS code."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="otps")
    purpose = models.CharField(max_length=20, default="login")  # login | export
    code = models.CharField(max_length=6)
    created_at = models.DateTimeField(auto_now_add=True)
    used = models.BooleanField(default=False)
    attempts = models.PositiveSmallIntegerField(default=0)

    # One code a minute and five an hour per user and purpose, and ten wrong
    # entries an hour in all: a new code must not mean five fresh guesses.
    RESEND_SECONDS = 60
    PER_HOUR = 5
    WRONG_PER_HOUR = 10

    @classmethod
    def wait_seconds(cls, user, purpose="login"):
        """Seconds until another code may be sent; 0 = now. Nothing to wait for with the fixed demo code."""
        if settings.DEMO_OTP:
            return 0
        now = timezone.now()
        recent = cls.objects.filter(user=user, purpose=purpose, created_at__gte=now - timedelta(hours=1))
        times = sorted(recent.values_list("created_at", flat=True))
        if len(times) >= cls.PER_HOUR:
            return int((times[-cls.PER_HOUR] + timedelta(hours=1) - now).total_seconds()) + 1
        if times and (now - times[-1]).total_seconds() < cls.RESEND_SECONDS:
            return int(cls.RESEND_SECONDS - (now - times[-1]).total_seconds()) + 1
        return 0

    @classmethod
    def issue(cls, user, purpose="login"):
        """A new code, or None while wait_seconds() says to wait."""
        if cls.wait_seconds(user, purpose):
            return None
        cls.objects.filter(user=user, purpose=purpose, used=False).update(used=True)
        code = settings.DEMO_OTP or f"{secrets.randbelow(100000):05d}"
        return cls.objects.create(user=user, purpose=purpose, code=code)

    @property
    def expired(self):
        return (timezone.now() - self.created_at).total_seconds() > settings.OTP_TTL_SECONDS

    @classmethod
    def verify(cls, user, code, purpose="login"):
        otp = cls.objects.filter(user=user, purpose=purpose, used=False).order_by("-created_at").first()
        if not otp:
            return False, "کد منقضی شده است؛ دوباره ارسال کنید."
        hour = cls.objects.filter(user=user, purpose=purpose, created_at__gte=timezone.now() - timedelta(hours=1))
        if sum(hour.values_list("attempts", flat=True)) >= cls.WRONG_PER_HOUR:
            return False, "تعداد تلاش‌ها زیاد بود؛ یک ساعت دیگر دوباره امتحان کنید."
        otp.attempts += 1
        if otp.expired or otp.attempts > 5:
            otp.used = True
            otp.save()
            return False, "کد منقضی شده است؛ دوباره ارسال کنید."
        if not hmac.compare_digest(otp.code, str(code)):
            otp.save()
            return False, "کد واردشده درست نیست."
        otp.used = True
        otp.save()
        return True, ""


class DeviceSession(models.Model):
    """One row per signed-in device, so a user can sign out remotely."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="device_sessions")
    session_key = models.CharField(max_length=40, unique=True)
    # the shared Vumelk session this one belongs to; closing it there closes it here
    vumelk_sid = models.CharField(max_length=100, blank=True, db_index=True)
    device = models.CharField(max_length=120)
    ip = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-last_seen"]
