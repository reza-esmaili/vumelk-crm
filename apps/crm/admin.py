from django.contrib import admin

from apps.crm import models as m

for model in (m.Province, m.City, m.District, m.Neighborhood, m.AgencySettings, m.PipelineStage, m.LeadSource,
              m.County, m.Village, m.ActivityType, m.SmsTemplate, m.Contact, m.Demand, m.Case, m.Activity, m.Contract, m.Lead,
              m.AccessLog, m.Notification, m.SmsMessage):
    admin.site.register(model)


@admin.register(m.NetworkMembership)
class NetworkMembershipAdmin(admin.ModelAdmin):
    list_display = ("agency", "terms_version", "accepted_by", "accepted_at", "left_at")
    list_filter = ("terms_version",)
    readonly_fields = ("agency", "terms_version", "accepted_by", "accepted_at")


class MissFilter(admin.SimpleListFilter):
    title = "مغایرت با نشان"
    parameter_name = "misses"

    def lookups(self, request, model_admin):
        return [("yes", "دارد")]

    def queryset(self, request, qs):
        return qs.filter(misses__isnull=False).distinct() if self.value() == "yes" else qs


class MissInline(admin.TabularInline):
    model = m.BoundaryMiss
    extra = 0
    can_delete = True
    fk_name = "boundary"
    fields = readonly_fields = ("name", "zone", "neshan_city", "lat", "lng", "at")


class MissKindFilter(admin.SimpleListFilter):
    title = "نوع"
    parameter_name = "kind"

    def lookups(self, request, model_admin):
        return [("name", "نام دیگر در مرز"), ("gap", "بیرون از مرزها"), ("city", "شهر دیگر")]

    def queryset(self, request, qs):
        if self.value() == "city":
            return qs.exclude(neshan_city="")
        if self.value() in ("name", "gap"):
            return qs.filter(neshan_city="", boundary__isnull=self.value() == "gap")
        return qs


@admin.register(m.BoundaryMiss)
class BoundaryMissAdmin(admin.ModelAdmin):
    """Everything saved files have seen Neshan say otherwise than the CRM."""
    list_display = ("name", "kind_label", "zone", "neshan_city", "city", "boundary", "lat", "lng", "at")
    list_filter = (MissKindFilter, "city")
    search_fields = ("name", "neshan_city", "boundary__name")
    readonly_fields = ("city", "boundary", "name", "zone", "neshan_city", "lat", "lng", "at")

    def has_add_permission(self, request):
        return False

    @admin.display(description="نوع")
    def kind_label(self, obj):
        return obj.kind


@admin.register(m.Boundary)
class BoundaryAdmin(admin.ModelAdmin):
    list_display = ("name", "level", "city", "district", "neighborhood", "source", "review", "miss_count")
    list_filter = ("review", MissFilter, "level", "source")
    inlines = [MissInline]

    def get_queryset(self, request):
        from django.db.models import Count
        return super().get_queryset(request).annotate(n_misses=Count("misses"))

    @admin.display(description="مغایرت", ordering="n_misses")
    def miss_count(self, obj):
        return obj.n_misses
    search_fields = ("name", "note", "city__name")
    raw_id_fields = ("province", "city", "district", "neighborhood")
    readonly_fields = ("geometry", "south", "west", "north", "east")


@admin.register(m.Property)
class PropertyAdmin(admin.ModelAdmin):
    list_display = ("title", "deal", "status", "ad_status", "agent", "agency", "updated_at")
    list_filter = ("deal", "status", "ad_status", "agency")
    search_fields = ("title", "ad_id")
