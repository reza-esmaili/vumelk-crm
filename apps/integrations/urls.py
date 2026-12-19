from django.urls import path

from apps.integrations import views

app_name = "integrations"
urlpatterns = [
    path("vumelk/webhook/", views.webhook, name="vumelk_webhook"),
    path("vumelk/mock/complete/<str:ad_id>", views.mock_complete, name="vumelk_mock_complete"),
]
