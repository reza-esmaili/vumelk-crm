from django import forms
from django.contrib import admin, messages

from apps.integrations import neshan, vault
from apps.integrations.models import NeshanConfig, OutboundJob
from apps.integrations.vault import VaultError


class NeshanConfigForm(forms.ModelForm):
    """Keys can be written here but never read back: the inputs always start empty."""
    service_key = forms.CharField(
        label="کلید سرویس (Service API Key)", required=False, strip=True,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password", "dir": "ltr", "size": 60}),
        help_text="برای سرویس‌های تبدیل نقطه به آدرس و آدرس به نقطه. فقط روی سرور استفاده می‌شود. خالی بگذارید تا کلید فعلی بماند.")
    map_key = forms.CharField(
        label="کلید نقشه وب (Web Map Key)", required=False, strip=True,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password", "dir": "ltr", "size": 60}),
        help_text="برای نمایش نقشه در مرورگر. این کلید به مرورگر کاربران واردشده می‌رسد؛ حتماً در پنل نشان آن را به دامنه CRM محدود کنید. "
                  "خالی بگذارید تا کلید فعلی بماند.")
    clear_service_key = forms.BooleanField(label="حذف کلید سرویس", required=False)
    clear_map_key = forms.BooleanField(label="حذف کلید نقشه", required=False)

    class Meta:
        model = NeshanConfig
        fields = ["enabled"]

    def clean(self):
        d = super().clean()
        if d.get("service_key") or d.get("map_key"):
            try:
                vault.encrypt("check")
            except vault.VaultError as e:
                raise forms.ValidationError("برای ذخیره کلید، متغیر CRM_SECRETS_KEY باید روی سرور تنظیم شود.") from e
        return d


@admin.register(NeshanConfig)
class NeshanConfigAdmin(admin.ModelAdmin):
    form = NeshanConfigForm
    list_display = ("__str__", "enabled", "service_key_state", "map_key_state", "updated_at")
    readonly_fields = ("service_key_state", "map_key_state", "updated_at")
    fields = ("enabled", "service_key_state", "service_key", "clear_service_key", "map_key_state", "map_key",
              "clear_map_key", "updated_at")

    @admin.display(description="کلید سرویس فعلی")
    def service_key_state(self, obj):
        return obj.hint("service_key")

    @admin.display(description="کلید نقشه فعلی")
    def map_key_state(self, obj):
        return obj.hint("map_key")

    # Credentials are for superusers only, whatever staff permissions say.
    def has_module_permission(self, request):
        return request.user.is_superuser

    def has_view_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser

    def has_add_permission(self, request):
        return request.user.is_superuser and not NeshanConfig.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        d = form.cleaned_data
        if d.get("clear_service_key"):
            obj.service_key = ""
        elif d.get("service_key"):
            obj.service_key = d["service_key"]
        if d.get("clear_map_key"):
            obj.map_key = ""
        elif d.get("map_key"):
            obj.map_key = d["map_key"]
        obj.pk = 1
        super().save_model(request, obj, form, change)
        self._check(request, obj)

    def _check(self, request, obj):
        """Tries the service key on a known point, so a wrong key shows up right away."""
        try:
            has_key = bool(obj.service_key)
        except VaultError:
            self.message_user(request, "کلید ذخیره‌شده با CRM_SECRETS_KEY فعلی باز نمی‌شود؛ آن را دوباره ثبت کنید.", messages.ERROR)
            return
        if not has_key:
            return
        try:
            neshan.reverse(35.6997, 51.3380)
        except neshan.NeshanError as e:
            self.message_user(request, f"کلید ذخیره شد، ولی آزمایش سرویس نشان ناموفق بود: {e}", messages.WARNING)
        else:
            self.message_user(request, "کلید سرویس نشان آزمایش شد و کار می‌کند.", messages.SUCCESS)


@admin.register(OutboundJob)
class OutboundJobAdmin(admin.ModelAdmin):
    """The outbound queue, for a look when vumelk.ir was down; jobs run by themselves."""
    list_display = ["kind", "property", "attempts", "next_at", "done", "failed", "last_error"]
    list_filter = ["kind", "done", "failed"]
    readonly_fields = [f.name for f in OutboundJob._meta.fields]
    actions = ["retry_now"]

    def has_add_permission(self, request):
        return False

    @admin.action(description="ارسال دوباره همین حالا")
    def retry_now(self, request, queryset):
        from django.utils import timezone
        n = queryset.filter(done=False).update(next_at=timezone.now())
        self.message_user(request, f"{n} مورد برای ارسال فوری آماده شد", messages.SUCCESS)
