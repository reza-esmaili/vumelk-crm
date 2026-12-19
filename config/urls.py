from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from django.views.generic import TemplateView

from apps.accounts.admin_guard import guard

admin.site.login = guard(admin.site.login)

urlpatterns = [
    path(settings.ADMIN_PATH, admin.site.urls),
    path("accounts/", include("apps.accounts.urls")),
    path("integrations/", include("apps.integrations.urls")),
    path("billing/", include("apps.billing.urls")),
    path(
        "manifest.webmanifest",
        TemplateView.as_view(template_name="pwa/manifest.webmanifest", content_type="application/manifest+json"),
        name="manifest",
    ),
    path(
        "sw.js",
        TemplateView.as_view(template_name="pwa/sw.js", content_type="application/javascript"),
        name="sw",
    ),
    path("", include("apps.crm.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

handler403 = "apps.crm.errors.handler403"
handler404 = "apps.crm.errors.handler404"
