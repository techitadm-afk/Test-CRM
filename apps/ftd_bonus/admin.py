from django.contrib import admin
from django.urls import path
from unfold.admin import ModelAdmin

from .models import FtdBonusConfig, FtdDailyIncentive
from .views import FtdIncentiveHistoryApi, FtdLeaderboardApi, leaderboard_page


@admin.register(FtdBonusConfig)
class FtdBonusConfigAdmin(ModelAdmin):
    list_display = ("name", "grade", "is_active", "minimum_ftd_count", "minimum_average_ftd_amount", "conversion_ratio_threshold")
    list_filter = ("is_active", "grade")
    search_fields = ("name", "grade__code")
    fieldsets = [
        (
            "Header",
            {
                "fields": ("name", "grade", "is_active"),
                "description": "",
            },
        ),
        (
            "Thresholds",
            {"fields": ("minimum_ftd_count", "minimum_average_ftd_amount", "conversion_ratio_threshold", "above_threshold_start_count", "above_threshold_increment_amount")},
        ),
        (
            "Slabs",
            {
                "fields": ("slabs",),
                "description": '<pre>[{"minimum_ftd_count": 5, "incentive_amount": 100, "is_active": true}, '
                '{"minimum_ftd_count": 10, "incentive_amount": 500, "is_active": true}]</pre>'
                "Each slab grants the incentive when FTD count >= minimum_ftd_count and average FTD amount >= minimum_average_ftd_amount.",
            },
        ),
    ]


@admin.register(FtdDailyIncentive)
class FtdDailyIncentiveAdmin(ModelAdmin):
    list_display = ("agent", "incentive_date", "total_ftd", "average_ftd_amount", "incentive_amount", "agent_color_status")
    list_filter = ("incentive_date", "agent_color_status")


def _patch_admin_urls(original_get_urls):
    def wrapped():
        custom = [
            path("ftd-bonus/leaderboard/", admin.site.admin_view(leaderboard_page), name="ftd_bonus_leaderboard"),
            path("ftd-bonus/api/leaderboard/", admin.site.admin_view(FtdLeaderboardApi.as_view()), name="ftd_bonus_leaderboard_api"),
            path("ftd-bonus/api/incentives/", admin.site.admin_view(FtdIncentiveHistoryApi.as_view()), name="ftd_bonus_incentive_history_api"),
        ]
        return custom + original_get_urls()

    return wrapped


if not getattr(admin.site, "_ftd_bonus_url_patched", False):
    admin.site.get_urls = _patch_admin_urls(admin.site.get_urls)
    admin.site._ftd_bonus_url_patched = True
