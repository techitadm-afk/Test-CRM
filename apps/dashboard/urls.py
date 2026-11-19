from django.urls import path

from apps.dashboard.views import DashboardLayoutResetView, DashboardLayoutView, DashboardView, WidgetDataView

app_name = "dashboard"

urlpatterns = [
    path("", DashboardView.as_view(), name="index"),
    path("widget/<str:widget_key>/", WidgetDataView.as_view(), name="widget_data"),
    path("layout/", DashboardLayoutView.as_view(), name="layout"),
    path("layout/reset/", DashboardLayoutResetView.as_view(), name="layout_reset"),
]
