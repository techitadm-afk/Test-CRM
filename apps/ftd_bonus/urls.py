from django.urls import path

from .views import FtdIncentiveHistoryApi, FtdLeaderboardApi, leaderboard_page

urlpatterns = [
    path("leaderboard/", leaderboard_page, name="ftd_bonus_leaderboard"),
    path("api/leaderboard/", FtdLeaderboardApi.as_view(), name="ftd_bonus_leaderboard_api"),
    path("api/incentives/", FtdIncentiveHistoryApi.as_view(), name="ftd_bonus_incentive_history_api"),
]
