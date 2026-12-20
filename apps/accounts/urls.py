from django.urls import path

from apps.accounts import views

app_name = "accounts"
urlpatterns = [
    path("login/", views.login_view, name="login"),
    path("sso/start/", views.sso_start, name="sso_start"),
    path("sso/mock/", views.sso_mock, name="sso_mock"),
    path("sso/callback/", views.sso_callback, name="sso_callback"),
    path("otp/", views.otp_view, name="otp"),
    path("password/", views.password_view, name="password"),
    path("logout/", views.logout_view, name="logout"),
    path("devices/", views.devices, name="devices"),
    path("expired/", views.state_view, {"kind": "expired"}, name="expired"),
    path("signed-out/", views.state_view, {"kind": "signed_out"}, name="signed_out"),
    path("detached/", views.state_view, {"kind": "detached"}, name="detached"),
    path("suspended/", views.state_view, {"kind": "suspended"}, name="suspended"),
    path("demo/switch/", views.demo_switch, name="demo_switch"),
]
