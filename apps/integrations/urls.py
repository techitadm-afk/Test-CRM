from django.urls import path

from apps.integrations.views import (
    customer_login_webhook_view,
    failed_ftd_webhook_view,
    ftd_webhook_view,
    smartflo_call_details_webhook_view,
    web_signup_webhook_view,
)

urlpatterns = [
    path("web/", web_signup_webhook_view, name="webhook-web"),
    path("ftd/", ftd_webhook_view, name="webhook-ftd"),
    path("web-ftd/", ftd_webhook_view, name="webhook-web-ftd"),
    path("failed-ftd/", failed_ftd_webhook_view, name="webhook-failed-ftd"),
    path("customer-login-details/", customer_login_webhook_view, name="webhook-customer-login-details"),
    path("webhook-call-details/", smartflo_call_details_webhook_view, name="webhook-smartflo-call-details"),
]
