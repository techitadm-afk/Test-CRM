from collections import defaultdict

from django.db.models.functions import TruncDate
from django.utils import timezone
from datetime import datetime, date, time

from apps.dashboard.widgets.base import AbstractDashboardWidget
from apps.dashboard.widgets.mixins import RoleScopingMixin
from apps.leads.models import LeadCall
from apps.leads.services.call_metrics import call_metrics_annotation
from apps.main.models import AgentProfile, Team


class AgentCallMetricsWidget(AbstractDashboardWidget, RoleScopingMixin):
    key = "agent_call_metrics"
    label = "Call Metrics"
    description = "Average calls by agent"
    default_width = 6
    default_height = 3
    template_name = "admin/dashboard/widgets/agent_metrics_table.html"

    def get_data(self, filters: dict, user) -> dict:
        calls = LeadCall.objects.all()
        calls = self.scope_lead_queryset(calls, user, "lead__assigned_to")
        calls = self.apply_common_lead_filters(calls, filters, "lead")

        agent_rows = self._get_agent_rows(calls, filters)
        team_rows = self._build_team_rows(agent_rows)
        agent_rows.sort(key=lambda r: r["agent"])

        # Always return both views - toggle is client-side only
        return {
            "team_rows": team_rows,
            "rows": agent_rows,
            "totals": self._compute_totals(team_rows),
            "agent_totals": self._compute_agent_totals(agent_rows),
            "label": self.label,
        }

    def _get_agent_rows(self, calls, filters):
        # Align date filtering with live report (timezone‑aware range)
        date_from = filters.get("date_from")
        date_to = filters.get("date_to")
        # Convert date strings to proper timezone‑aware datetimes
        tz = timezone.get_current_timezone()
        if date_from:
            start_dt = timezone.make_aware(datetime.combine(date_from, datetime.min.time()), tz)
        else:
            start_dt = None
        if date_to:
            end_dt = timezone.make_aware(datetime.combine(date_to, datetime.max.time()), tz)
        else:
            end_dt = None

        # Apply the same range filters as the live report service
        if start_dt:
            calls = calls.filter(placed_at__gte=start_dt)
        if end_dt:
            calls = calls.filter(placed_at__lte=end_dt)

        daily_qs = (
            calls.annotate(call_date=TruncDate("placed_at"))
            .values("agent_id", "agent__name", "call_date")
            .annotate(
                **call_metrics_annotation(),
            )
            .filter(answered_calls__gt=0)
        )

        daily_rows = list(daily_qs)

        agent_acc = {}
        for row in daily_rows:
            agent_id = row["agent_id"]
            agent_name = row["agent__name"] or f"User {agent_id}"
            if agent_id not in agent_acc:
                agent_acc[agent_id] = {
                    "agent_id": agent_id,
                    "name": agent_name,
                    "total_calls_sum": 0.0,
                    "total_calls_count": 0,
                    "answered_calls_sum": 0.0,
                    "missed_calls_sum": 0.0,
                    "talktime_sum": 0.0,
                    "days": 0,
                }
            acc = agent_acc[agent_id]
            acc["total_calls_sum"] += float(row["total_calls"] or 0)
            acc["total_calls_count"] += 1
            acc["answered_calls_sum"] += float(row["answered_calls"] or 0)
            acc["missed_calls_sum"] += float(row["missed_calls"] or 0)
            acc["talktime_sum"] += float(row["talktime"] or 0) if row["talktime"] else 0.0
            acc["days"] += 1

        rows = []
        for agent_id, acc in agent_acc.items():
            days = acc["days"]
            rows.append(
                {
                    "agent_id": acc["agent_id"],
                    "agent": acc["name"],
                    "avg_total_calls": round(acc["total_calls_sum"] / days, 1) if days else 0,
                    "avg_answered_calls": round(acc["answered_calls_sum"] / days, 1) if days else 0,
                    "avg_missed_calls": round(acc["missed_calls_sum"] / days, 1) if days else 0,
                    "avg_talktime_sec": round(acc["talktime_sum"] / days, 1) if days else 0,
                }
            )
        return rows

    def _build_team_rows(self, agent_rows):
        if not agent_rows:
            return []

        agent_ids = [r["agent_id"] for r in agent_rows]
        agent_profiles = AgentProfile.objects.filter(user_id__in=agent_ids).select_related("team").all()
        agent_to_team = {ap.user_id: ap.team_id for ap in agent_profiles}

        teams = Team.objects.all()
        team_map = {t.id: t for t in teams}

        team_agents = defaultdict(list)
        for row in agent_rows:
            team_id = agent_to_team.get(row["agent_id"])
            if team_id:
                team_agents[team_id].append(row)

        team_rows = []
        for team_id in sorted(team_agents.keys()):
            team = team_map.get(team_id)
            if not team:
                continue
            agents = team_agents[team_id]
            agents.sort(key=lambda r: r["agent"])

            team_row = {
                "team_id": team_id,
                "team_name": team.name,
                "agent_count": len(agents),
                "agents": agents,
                "avg_total_calls": round(sum(a["avg_total_calls"] for a in agents) / len(agents), 1) if agents else 0,
                "avg_answered_calls": round(sum(a["avg_answered_calls"] for a in agents) / len(agents), 1) if agents else 0,
                "avg_missed_calls": round(sum(a["avg_missed_calls"] for a in agents) / len(agents), 1) if agents else 0,
                "avg_talktime_sec": round(sum(a["avg_talktime_sec"] for a in agents) / len(agents), 1) if agents else 0,
            }
            team_rows.append(team_row)

        return team_rows

    def _compute_totals(self, team_rows):
        if not team_rows:
            return {
                "avg_total_calls": 0,
                "avg_answered_calls": 0,
                "avg_missed_calls": 0,
                "avg_talktime_sec": 0,
            }
        n = len(team_rows)
        return {
            "avg_total_calls": round(sum(t["avg_total_calls"] for t in team_rows) / n, 1),
            "avg_answered_calls": round(sum(t["avg_answered_calls"] for t in team_rows) / n, 1),
            "avg_missed_calls": round(sum(t["avg_missed_calls"] for t in team_rows) / n, 1),
            "avg_talktime_sec": round(sum(t["avg_talktime_sec"] for t in team_rows) / n, 1),
        }

    def _compute_agent_totals(self, rows):
        if not rows:
            return {
                "avg_total_calls": 0,
                "avg_answered_calls": 0,
                "avg_missed_calls": 0,
                "avg_talktime_sec": 0,
            }
        n = len(rows)
        return {
            "avg_total_calls": round(sum(r["avg_total_calls"] for r in rows) / n, 1),
            "avg_answered_calls": round(sum(r["avg_answered_calls"] for r in rows) / n, 1),
            "avg_missed_calls": round(sum(r["avg_missed_calls"] for r in rows) / n, 1),
            "avg_talktime_sec": round(sum(r["avg_talktime_sec"] for r in rows) / n, 1),
        }