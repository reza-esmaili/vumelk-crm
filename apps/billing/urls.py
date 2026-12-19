from django.urls import path

from apps.billing import views

urlpatterns = [
    path("", views.index, name="billing"),
    path("checkout/<slug:code>/", views.checkout),
    path("orders/<int:pk>/pay/", views.pay),
    path("orders/<int:pk>/", views.result),
    path("invoices/<int:pk>/", views.invoice),
    path("callback/pna/", views.pna_callback),
    path("mock-pay/<str:token>/", views.mock_pay),
]
