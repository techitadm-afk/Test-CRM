from datetime import datetime, time, timedelta

from django.db.models import Min
from django.db.models.functions import TruncDate
from django.utils import timezone

from apps.dashboard.widgets.base import AbstractDashboardWidget
from apps.dashboard.widgets.mixins import RoleScopingMixin
from apps.leads.models import LeadCall


class AvgLoggedInTimeWidget(AbstractDashboardWidget, RoleScopingMixin):
    key = "avg_logged_in_time"
    label = "Average LogIn Time"
    description = "Average first connected-call time (daily avg, then overall avg)"

    @staticmethod
    def _seconds_from_midnight(dt):
        local_dt = timezone.localtime(dt)
        return (local_dt.hour * 3600) + (local_dt.minute * 60) + local_dt.second

    @staticmethod
    def _format_seconds_as_time(seconds_value):
        if seconds_value is None:
            return "-"
        base = datetime.combine(timezone.localdate(), time.min)
        value_dt = base + timedelta(seconds=int(round(seconds_value)))
        return value_dt.strftime("%I:%M %p")

    def get_data(self, filters: dict, user) -> dict:
        calls = LeadCall.objects.filter(call_connected=True)
        date_from = filters.get("date_from")
        date_to = filters.get("date_to")
        if date_from:
            start = timezone.make_aware(datetime.combine(date_from, time.min))
            calls = calls.filter(placed_at__gte=start)
        if date_to:
            end = timezone.make_aware(datetime.combine(date_to, time.max))
            calls = calls.filter(placed_at__lte=end)
        calls = self.scope_lead_queryset(calls, user, "lead__assigned_to")
        calls = self.apply_common_lead_filters(calls, filters, "lead")

        # First connected call per agent per day = login-time proxy.
        # Include grade info for grouping.
        agent_daily_first_call = (
            calls.annotate(call_date=TruncDate("placed_at"))
            .values(
                "agent_id",
                "call_date",
                "agent__agent_profile__grade__code",
            )
            .annotate(first_call_at=Min("placed_at"))
        )

        # Accumulate: agent -> grade, list of daily avg seconds
        agent_acc = {}  # agent_id -> {"grade": str, "daily_secs": [float]}
        for row in agent_daily_first_call:
            agent_id = row["agent_id"]
            grade = row["agent__agent_profile__grade__code"] or "Ungraded"
            first_call_at = row["first_call_at"]
            if not first_call_at:
                continue
            secs = self._seconds_from_midnight(first_call_at)
            if agent_id not in agent_acc:
                agent_acc[agent_id] = {"grade": grade, "daily_secs": []}
            agent_acc[agent_id]["daily_secs"].append(secs)

        # Compute per-agent overall avg (avg of their daily avgs)
        agent_overall = {}  # agent_id -> overall_avg_seconds
        for agent_id, data in agent_acc.items():
            daily_secs = data["daily_secs"]
            if daily_secs:
                agent_overall[agent_id] = sum(daily_secs) / len(daily_secs)

        # Group by grade: compute final avg across all agents in each grade
        grade_acc = {}  # grade -> {"sum": float, "count": int}
        for agent_id, avg_secs in agent_overall.items():
            grade = agent_acc[agent_id]["grade"]
            bucket = grade_acc.setdefault(grade, {"sum": 0.0, "count": 0})
            bucket["sum"] += avg_secs
            bucket["count"] += 1

        breakdown = []
        for grade in sorted(grade_acc.keys()):
            agg = grade_acc[grade]
            if agg["count"] > 0:
                final_avg = agg["sum"] / agg["count"]
                breakdown.append({
                    "grade": grade,
                    "count": self._format_seconds_as_time(final_avg),
                    "agents": agg["count"],
                })

        # Overall average across all agents
        all_avgs = [v for v in agent_overall.values() if v is not None]
        overall_avg_seconds = sum(all_avgs) / len(all_avgs) if all_avgs else None

        return {
            "total": self._format_seconds_as_time(overall_avg_seconds),
            "breakdown": breakdown,
            "label": self.label,
        }