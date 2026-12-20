from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from apps.accounts.models import Agency, DeviceSession, Member, User


@admin.register(User)
class CRMUserAdmin(UserAdmin):
    list_display = ("username", "display_name", "mobile", "vumelk_user_id", "is_staff")
    fieldsets = UserAdmin.fieldsets + (("ویوملک", {"fields": ("mobile", "vumelk_user_id", "display_name", "must_change_password")}),)


class MemberInline(admin.TabularInline):
    model = Member
    extra = 0
    fields = ("name", "mobile", "role", "active", "pending", "user")


@admin.register(Agency)
class AgencyAdmin(admin.ModelAdmin):
    list_display = ("name", "branch", "vumelk_agency_id", "vumelk_connected")
    inlines = [MemberInline]


@admin.register(DeviceSession)
class DeviceSessionAdmin(admin.ModelAdmin):
    list_display = ("user", "device", "ip", "last_seen")
