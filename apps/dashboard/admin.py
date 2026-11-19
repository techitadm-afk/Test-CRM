from django.contrib import admin
from django.contrib.admin.views.decorators import staff_member_required
from django.urls import path
from unfold.admin import ModelAdmin

from apps.dashboard.models import DashboardLayout, FtdLeaderboardPage
from apps.dashboard.views import (
    DashboardLayoutResetView,
    DashboardLayoutView,
    DashboardView,
    SavedDashboardFilterDeleteView,
    SavedDashboardFiltersView,
    WidgetDataView,
)


@admin.register(DashboardLayout)
class DashboardLayoutAdmin(ModelAdmin):
    list_display = ("user", "updated_at")
    search_fields = ("user__email", "user__name")
    readonly_fields = ("updated_at",)

    def has_module_permission(self, request):
        return request.user.is_active and request.user.is_staff

    def get_model_perms(self, request):
        if not self.has_module_permission(request):
            return {}
        return {"add": False, "change": False, "delete": False, "view": True}

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def changelist_view(self, request, extra_context=None):
        from django.shortcuts import redirect
        from django.urls import reverse

        target = reverse("admin:dashboard_index")
        query = request.META.get("QUERY_STRING", "").strip()
        if query:
            target = f"{target}?{query}"
        return redirect(target)


@admin.register(FtdLeaderboardPage)
class FtdLeaderboardPageAdmin(ModelAdmin):
    def has_module_permission(self, request):
        if not request.user.is_active or not request.user.is_staff:
            return False
        if request.user.is_superuser:
            return True
        return request.user.has_perm("dashboard.view_ftdleaderboardpage")

    def get_model_perms(self, request):
        if not self.has_module_permission(request):
            return {}
        return {"add": False, "change": False, "delete": False, "view": True}

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        from django.shortcuts import redirect
        return redirect("/admin/ftd-bonus/leaderboard/")


def _get_urls_with_dashboard(original_get_urls):
    def wrapped_get_urls():
        urls = original_get_urls()
        custom = [
            path("dashboard/", staff_member_required(DashboardView.as_view()), name="dashboard_index"),
            path("dashboard/widget/<str:widget_key>/", staff_member_required(WidgetDataView.as_view()), name="dashboard_widget_data"),
            path("dashboard/layout/", staff_member_required(DashboardLayoutView.as_view()), name="dashboard_layout"),
            path("dashboard/layout/reset/", staff_member_required(DashboardLayoutResetView.as_view()), name="dashboard_layout_reset"),
            path("dashboard/saved-filters/", staff_member_required(SavedDashboardFiltersView.as_view()), name="dashboard_saved_filters"),
            path("dashboard/saved-filters/<int:filter_id>/delete/", staff_member_required(SavedDashboardFilterDeleteView.as_view()), name="dashboard_saved_filter_delete"),
        ]
        return custom + urls


    return wrapped_get_urls


if not getattr(admin.site, "_dashboard_url_patched", False):
    admin.site.get_urls = _get_urls_with_dashboard(admin.site.get_urls)
    admin.site._dashboard_url_patched = True
