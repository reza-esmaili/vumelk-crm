from django.contrib import admin, messages

from apps.billing import services
from apps.billing.models import BillingConfig, Coupon, Event, Order, Payment, Period, Plan


@admin.register(BillingConfig)
class BillingConfigAdmin(admin.ModelAdmin):
    fieldsets = [
        ("دوره آزمایشی", {"fields": ["trial_days", "trial_max_agents", "trial_max_secretaries"]}),
        ("پایان اشتراک", {"fields": ["grace_days", "reminder_days", "retention_days"]}),
        ("پرداخت و فاکتور", {"fields": ["gateway_enabled", "wallet_enabled", "vat_percent", "seller_name",
                                         "seller_national_id", "seller_economic_code", "seller_address", "last_invoice_no"]}),
    ]
    readonly_fields = ["last_invoice_no"]

    def has_add_permission(self, request):
        return not BillingConfig.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ["name", "code", "duration_days", "price", "max_agents", "max_secretaries", "is_active", "is_public", "sort_order"]
    list_editable = ["price", "max_agents", "max_secretaries", "is_active", "is_public", "sort_order"]
    prepopulated_fields = {"code": ["name"]}


@admin.register(Coupon)
class CouponAdmin(admin.ModelAdmin):
    list_display = ["code", "percent", "amount", "used", "max_uses", "valid_to", "active"]
    filter_horizontal = ["plans"]


@admin.register(Period)
class PeriodAdmin(admin.ModelAdmin):
    """Add a «هدیه / پشتیبانی» period here to extend an agency by hand."""
    list_display = ["agency", "kind", "plan", "starts_at", "ends_at", "max_agents", "max_secretaries", "note"]
    list_filter = ["kind"]
    search_fields = ["agency__name"]
    autocomplete_fields = []
    raw_id_fields = ["agency", "order"]

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        services.log(obj.agency, "admin_period", f"دوره «{obj.get_kind_display()}» از ادمین {'ویرایش' if change else 'افزوده'} شد: {obj.note}",
                     request.user.get_username(), period=obj.pk)


class PaymentInline(admin.TabularInline):
    model = Payment
    extra = 0
    can_delete = False
    fields = ["provider", "ref", "amount", "status", "rrn", "card", "error", "created_at"]
    readonly_fields = fields


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ["pk", "agency_name", "plan", "kind", "method", "total", "status", "invoice_no", "paid_at"]
    list_filter = ["status", "method", "kind"]
    search_fields = ["agency_name", "buyer_mobile", "invoice_no"]
    inlines = [PaymentInline]
    actions = ["mark_refunded"]

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in Order._meta.fields]

    def has_add_permission(self, request):
        return False

    @admin.action(description="ثبت بازگشت وجه (دوره سفارش همین حالا تمام می‌شود)")
    def mark_refunded(self, request, queryset):
        from apps.billing.wallet import WalletError, wallet
        n = 0
        for o in queryset.filter(status=Order.PAID):
            pay = o.payments.filter(provider=Payment.WALLET, status=Payment.CONFIRMED).first()
            if pay and pay.wallet_debit_id:
                try:
                    wallet().refund(pay.wallet_debit_id, f"crm-refund-{pay.ref}")
                except WalletError as e:
                    self.message_user(request, f"بازگشت به کیف پول سفارش {o.pk} ناموفق بود: {e}", messages.ERROR)
                    continue
            services.refund(o, request.user.get_username())
            n += 1
        self.message_user(request, f"{n} سفارش بازگشت وجه خورد. پرداخت‌های درگاه بانکی را دستی برگردانید.")


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ["ref", "order", "provider", "amount", "status", "rrn", "tries", "created_at"]
    list_filter = ["provider", "status"]
    search_fields = ["ref", "rrn", "token"]

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in Payment._meta.fields]

    def has_add_permission(self, request):
        return False


@admin.register(Event)
class EventAdmin(admin.ModelAdmin):
    list_display = ["at", "agency", "kind", "text", "actor"]
    list_filter = ["kind"]
    search_fields = ["agency__name", "text"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
