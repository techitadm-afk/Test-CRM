from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
import math

from django.contrib import admin
from django.contrib.admin.views.decorators import staff_member_required
from django.db.models import Max, Sum
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views import View
from django.conf import settings

from apps.ftd_bonus.models import FtdDailyIncentive
from apps.main.services.permissions import is_other_role


def can_access_leaderboard(user) -> bool:
    if not user or not user.is_authenticated or not user.is_staff:
        return False
    if user.is_superuser or is_other_role(user):
        return True
    return user.has_perm("dashboard.view_ftdleaderboardpage")


@staff_member_required
def leaderboard_page(request):
    if not can_access_leaderboard(request.user):
        return HttpResponseForbidden("Forbidden")
    return render(request, "admin/ftd_bonus/leaderboard.html", {**admin.site.each_context(request), "title": "FTD Leaderboard"})


def _leaderboard_rows(*, scope: str, user):
    today = timezone.localdate()
    qs = FtdDailyIncentive.objects.select_related("agent")
    if scope == "weekly":
        qs = qs.filter(incentive_date__gte=today - timedelta(days=6))
    elif scope == "monthly":
        qs = qs.filter(incentive_date__gte=today - timedelta(days=29))
    else:
        qs = qs.filter(incentive_date=today)

    rows = (
        qs.values("agent_id", "agent__name", "agent__email")
        .annotate(total_ftd=Sum("total_ftd"), total_ftd_amount=Sum("total_ftd_amount"), incentive=Sum("incentive_amount"))
        .order_by("-incentive", "-total_ftd", "-total_ftd_amount", "agent__name")
    )
    limit = settings.FTD_LEADERBOARD_WEEKLY_LIMIT if scope == "weekly" else settings.FTD_LEADERBOARD_MONTHLY_LIMIT if scope == "monthly" else settings.FTD_LEADERBOARD_DAILY_LIMIT
    results = []
    for row in rows[:limit]:
        agent_rows = qs.filter(agent_id=row["agent_id"])
        results.append(
            {
                "agent_id": row["agent_id"],
                "agent_name": row["agent__name"] or row["agent__email"],
                "total_ftd": row["total_ftd"] or 0,
                "total_ftd_amount": int(math.ceil(float(row["total_ftd_amount"] or 0))),
                "incentive": int(math.ceil(float(row["incentive"] or 0))),
                "average_ftd_amount": int(
                    math.ceil(
                        float(
                            agent_rows.aggregate(
                                v=Sum("total_ftd_amount") / Sum("total_ftd")
                            )["v"] or 0
                        )
                    )
                ),
            }
        )
    return results


def _all_leaderboard_payload() -> dict:
    return {
        "daily": _leaderboard_rows(scope="daily", user=None),
        "weekly": _leaderboard_rows(scope="weekly", user=None),
        "monthly": _leaderboard_rows(scope="monthly", user=None),
    }


def _parse_date_param(raw: str, *, default: date) -> date:
    raw = (raw or "").strip()
    if not raw:
        return default
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return default


class FtdLeaderboardApi(View):
    def get(self, request):
        if not can_access_leaderboard(request.user):
            return JsonResponse({"ok": False, "error": "Forbidden"}, status=403)
        scope = (request.GET.get("scope") or "").strip()
        if scope in {"daily", "weekly", "monthly"}:
            return JsonResponse({"ok": True, "scope": scope, "results": _leaderboard_rows(scope=scope, user=request.user)})
        return JsonResponse(
            {
                "ok": True,
                "daily": _leaderboard_rows(scope="daily", user=request.user),
                "weekly": _leaderboard_rows(scope="weekly", user=request.user),
                "monthly": _leaderboard_rows(scope="monthly", user=request.user),
            }
        )


class FtdIncentiveHistoryApi(View):
    def get(self, request):
        if not can_access_leaderboard(request.user):
            return JsonResponse({"ok": False, "error": "Forbidden"}, status=403)
        today = timezone.localdate()
        start = _parse_date_param(request.GET.get("from"), default=today - timedelta(days=6))
        end = _parse_date_param(request.GET.get("to"), default=today)
        if start > end:
            start, end = end, start
        max_span = timedelta(days=90)
        if end - start > max_span:
            start = end - max_span

        rows = (
            FtdDailyIncentive.objects.filter(incentive_date__gte=start, incentive_date__lte=end)
            .select_related("agent")
            .order_by("-incentive_date", "-incentive_amount", "agent__name")
        )
        results = [
            {
                "date": row.incentive_date.isoformat(),
                "agent_id": row.agent_id,
                "agent_name": row.agent.name or row.agent.email,
                "total_ftd": row.total_ftd,
                "total_ftd_amount": float(row.total_ftd_amount),
                "average_ftd_amount": float(row.average_ftd_amount),
                "conversion_ratio": float(row.conversion_ratio),
                "incentive_amount": float(row.incentive_amount),
                "agent_color_status": row.agent_color_status,
            }
            for row in rows
        ]
        weekly_total = sum(r["incentive_amount"] for r in results)
        return JsonResponse(
            {
                "ok": True,
                "from": start.isoformat(),
                "to": end.isoformat(),
                "total": weekly_total,
                "count": len(results),
                "results": results,
            }
        )
