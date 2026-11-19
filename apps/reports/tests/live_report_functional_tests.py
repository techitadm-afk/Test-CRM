"""Functional scenarios for live report behavior around talktime and refresh optimizations.

Run via docker:
    docker compose exec -T web python manage.py run_live_report_functional_tests
"""
from __future__ import annotations

import json
import traceback
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Callable

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import RequestFactory
from django.test.utils import override_settings

from apps.leads.models import Lead, LeadAssignment, LeadCall, LeadReminder
from apps.main.models import AgentProfile, Team
from apps.reports.admin import reports_view
from apps.reports.services.agent_summary import report_queryset, utc_today_bounds

User = get_user_model()
RUN_PREFIX = "SCENARIO_RPT_LIVE"


@dataclass
class ScenarioContext:
    name: str
    prefix: str = field(init=False)
    created_user_ids: set[int] = field(default_factory=set)
    created_team_ids: set[int] = field(default_factory=set)
    created_lead_ids: set[int] = field(default_factory=set)
    created_assignment_ids: set[int] = field(default_factory=set)
    created_call_ids: set[int] = field(default_factory=set)
    created_reminder_ids: set[int] = field(default_factory=set)
    counter: int = 0

    def __post_init__(self) -> None:
        safe = "".join(ch if ch.isalnum() else "_" for ch in self.name)
        self.prefix = f"{RUN_PREFIX}_{safe}"

    def next_token(self, label: str) -> str:
        self.counter += 1
        return f"{self.prefix}_{label}_{self.counter}"


def _group(name: str) -> Group:
    group, _ = Group.objects.get_or_create(name=name)
    return group


def create_manager_and_agent(ctx: ScenarioContext) -> tuple[User, User, Team]:
    manager = User.objects.create_user(
        email=f"{ctx.next_token('manager').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Manager",
        is_staff=True,
    )
    manager.groups.add(_group("Manager"))
    ctx.created_user_ids.add(manager.id)

    team = Team.objects.create(name=ctx.next_token("team")[:150], manager=manager)
    ctx.created_team_ids.add(team.id)

    agent = User.objects.create_user(
        email=f"{ctx.next_token('agent').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Agent",
        is_staff=True,
    )
    agent.groups.add(_group("Agent"))
    ctx.created_user_ids.add(agent.id)

    mobile = f"9{agent.id % 10_000_000_000:09d}"[-10:]
    AgentProfile.objects.create(
        user=agent,
        agent_id=ctx.next_token("agent_id")[:64],
        mobile=mobile,
        grade_id=AgentProfile.Grade.G1_WFO,
        team=team,
        is_online=True,
    )
    return manager, agent, team


def create_lead(ctx: ScenarioContext, agent: User, team: Team, suffix: str) -> Lead:
    lead = Lead.objects.create(
        name=f"{ctx.prefix} Lead {suffix}",
        mobile=f"8{ctx.counter + len(ctx.created_lead_ids) + 1:09d}"[-10:],
        assigned_to=agent,
        assigned_team=team,
    )
    ctx.created_lead_ids.add(lead.id)
    return lead


def set_call_placed_at(call: LeadCall, dt) -> None:
    LeadCall.objects.filter(id=call.id).update(placed_at=dt)


def live_01_talktime_sum_today(ctx: ScenarioContext) -> None:
    manager, agent, team = create_manager_and_agent(ctx)
    start, _, _ = utc_today_bounds()
    lead_1 = create_lead(ctx, agent, team, "A")
    lead_2 = create_lead(ctx, agent, team, "B")

    call_1 = LeadCall.objects.create(lead=lead_1, agent=agent, ref_id=ctx.next_token("ref"), call_connected=True, outbound_sec=80)
    call_2 = LeadCall.objects.create(lead=lead_2, agent=agent, ref_id=ctx.next_token("ref"), call_connected=True, outbound_sec=20)
    ctx.created_call_ids.update({call_1.id, call_2.id})

    set_call_placed_at(call_1, start + timedelta(hours=1))
    set_call_placed_at(call_2, start + timedelta(hours=2))

    row = report_queryset(manager).get(id=agent.id)
    assert row.talktime_sec == 100, f"Expected talktime 100, got {row.talktime_sec}"


def live_02_talktime_ignores_outside_window_and_unconnected(ctx: ScenarioContext) -> None:
    manager, agent, team = create_manager_and_agent(ctx)
    start, end, _ = utc_today_bounds()
    lead = create_lead(ctx, agent, team, "C")

    in_call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"), call_connected=True, outbound_sec=30)
    old_call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"), call_connected=True, outbound_sec=70)
    nc_call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"), call_connected=False, outbound_sec=40)
    ctx.created_call_ids.update({in_call.id, old_call.id, nc_call.id})

    set_call_placed_at(in_call, start + timedelta(minutes=15))
    set_call_placed_at(old_call, end - timedelta(days=1))
    set_call_placed_at(nc_call, start + timedelta(minutes=20))

    row = report_queryset(manager).get(id=agent.id)
    assert row.talktime_sec == 30, f"Expected talktime 30, got {row.talktime_sec}"
    assert row.total_calls == 1, f"Expected total_calls 1, got {row.total_calls}"


def live_03_no_join_inflation(ctx: ScenarioContext) -> None:
    manager, agent, team = create_manager_and_agent(ctx)
    start, _, _ = utc_today_bounds()
    lead_a = create_lead(ctx, agent, team, "D")
    lead_b = create_lead(ctx, agent, team, "E")

    assignment_1 = LeadAssignment.objects.create(lead=lead_a, agent=agent, is_active=True)
    assignment_2 = LeadAssignment.objects.create(lead=lead_b, agent=agent, is_active=True)
    ctx.created_assignment_ids.update({assignment_1.id, assignment_2.id})
    LeadAssignment.objects.filter(id__in=[assignment_1.id, assignment_2.id]).update(assigned_at=start + timedelta(hours=1))

    reminder_1 = LeadReminder.objects.create(lead=lead_a, created_by=agent, remind_at=start)
    reminder_2 = LeadReminder.objects.create(lead=lead_b, created_by=agent, remind_at=start)
    ctx.created_reminder_ids.update({reminder_1.id, reminder_2.id})
    LeadReminder.objects.filter(id__in=[reminder_1.id, reminder_2.id]).update(
        is_completed=True,
        completed_at=start + timedelta(hours=2),
    )

    call = LeadCall.objects.create(lead=lead_a, agent=agent, ref_id=ctx.next_token("ref"), call_connected=True, outbound_sec=25)
    ctx.created_call_ids.add(call.id)
    set_call_placed_at(call, start + timedelta(hours=3))

    row = report_queryset(manager).get(id=agent.id)
    assert row.talktime_sec == 25, f"Expected talktime 25, got {row.talktime_sec}"
    assert row.total_calls == 1, f"Expected total_calls 1, got {row.total_calls}"


def live_04_ajax_payload_omits_total(ctx: ScenarioContext) -> None:
    manager, _, _ = create_manager_and_agent(ctx)

    rf = RequestFactory()
    request = rf.get("/admin/reports/?report=agent_summary", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
    request.user = manager

    response = reports_view.view(request)
    payload = json.loads(response.content.decode("utf-8"))
    assert "rows" in payload, "Expected rows key in AJAX payload"
    assert "total" not in payload, "AJAX payload must omit total for refresh performance"


def live_05_refresh_interval_is_30s(ctx: ScenarioContext) -> None:
    template_path = Path(__file__).resolve().parents[1] / "templates" / "admin" / "reports" / "index.html"
    content = template_path.read_text(encoding="utf-8")
    assert 'data-refresh-ms="30000"' in content, "Expected live report refresh interval to be 30000ms"


def live_06_call_status_uses_latest_todays_call(ctx: ScenarioContext) -> None:
    manager, agent, team = create_manager_and_agent(ctx)
    start, _, _ = utc_today_bounds()
    lead_1 = create_lead(ctx, agent, team, "F")
    lead_2 = create_lead(ctx, agent, team, "G")

    older_call = LeadCall.objects.create(
        lead=lead_1,
        agent=agent,
        ref_id=ctx.next_token("ref"),
        call_connected=True,
        call_id="TERMINATED",
    )
    latest_call = LeadCall.objects.create(
        lead=lead_2,
        agent=agent,
        ref_id=ctx.next_token("ref"),
        call_connected=True,
        call_id="",
    )
    ctx.created_call_ids.update({older_call.id, latest_call.id})

    set_call_placed_at(older_call, start + timedelta(hours=1))
    set_call_placed_at(latest_call, start + timedelta(hours=2))

    row = report_queryset(manager).get(id=agent.id)
    assert row.call_status == "On Call", f"Expected On Call, got {row.call_status}"


def live_07_call_status_ignores_historical_calls(ctx: ScenarioContext) -> None:
    manager, agent, team = create_manager_and_agent(ctx)
    start, _, _ = utc_today_bounds()
    lead = create_lead(ctx, agent, team, "H")

    old_call = LeadCall.objects.create(
        lead=lead,
        agent=agent,
        ref_id=ctx.next_token("ref"),
        call_connected=True,
        call_id="",
    )
    ctx.created_call_ids.add(old_call.id)
    set_call_placed_at(old_call, start - timedelta(minutes=1))

    row = report_queryset(manager).get(id=agent.id)
    assert row.call_status == "Not on Call", f"Expected Not on Call, got {row.call_status}"


SCENARIO_DESCRIPTIONS: dict[str, str] = {
    "RPT_LIVE_01": "Talktime equals sum of today's connected outbound seconds",
    "RPT_LIVE_02": "Talktime excludes outside-window and unconnected calls",
    "RPT_LIVE_03": "Talktime is not inflated by assignment/reminder joins",
    "RPT_LIVE_04": "AJAX payload returns rows and omits total",
    "RPT_LIVE_05": "Reports template refresh interval is 30 seconds",
    "RPT_LIVE_06": "Call status uses only latest call from today",
    "RPT_LIVE_07": "Call status ignores historical calls outside today",
}

SCENARIOS: list[tuple[str, str, Callable[[ScenarioContext], None]]] = [
    ("RPT_LIVE_01", SCENARIO_DESCRIPTIONS["RPT_LIVE_01"], live_01_talktime_sum_today),
    ("RPT_LIVE_02", SCENARIO_DESCRIPTIONS["RPT_LIVE_02"], live_02_talktime_ignores_outside_window_and_unconnected),
    ("RPT_LIVE_03", SCENARIO_DESCRIPTIONS["RPT_LIVE_03"], live_03_no_join_inflation),
    ("RPT_LIVE_04", SCENARIO_DESCRIPTIONS["RPT_LIVE_04"], live_04_ajax_payload_omits_total),
    ("RPT_LIVE_05", SCENARIO_DESCRIPTIONS["RPT_LIVE_05"], live_05_refresh_interval_is_30s),
    ("RPT_LIVE_06", SCENARIO_DESCRIPTIONS["RPT_LIVE_06"], live_06_call_status_uses_latest_todays_call),
    ("RPT_LIVE_07", SCENARIO_DESCRIPTIONS["RPT_LIVE_07"], live_07_call_status_ignores_historical_calls),
]


def cleanup(ctx: ScenarioContext) -> None:
    LeadCall.objects.filter(id__in=ctx.created_call_ids).delete()
    LeadAssignment.objects.filter(id__in=ctx.created_assignment_ids).delete()
    LeadReminder.objects.filter(id__in=ctx.created_reminder_ids).delete()
    Lead.objects.filter(id__in=ctx.created_lead_ids).delete()
    AgentProfile.objects.filter(user_id__in=ctx.created_user_ids).delete()
    Team.objects.filter(id__in=ctx.created_team_ids).delete()
    User.objects.filter(id__in=ctx.created_user_ids).delete()


def print_scenario_catalog() -> None:
    print("\n=== LIVE REPORT FUNCTIONAL SCENARIO COVERAGE CATALOG ===", flush=True)
    for name, description, _ in SCENARIOS:
        print(f"{name}: {description}", flush=True)


def run_scenario(name: str, description: str, fn: Callable[[ScenarioContext], None]) -> tuple[bool, str]:
    print(f"\n=== {name}: {description} ===", flush=True)
    ctx = ScenarioContext(name=name)
    try:
        with override_settings(LEADS_USE_CELERY=False, INTEGRATIONS_USE_CELERY=False):
            fn(ctx)
            cleanup(ctx)
        print(f"PASS {name}: {description}", flush=True)
        return True, ""
    except AssertionError as exc:
        try:
            cleanup(ctx)
        except Exception as cleanup_exc:
            return False, f"{exc}\nCleanup failed: {cleanup_exc}"
        print(f"FAIL {name}: {description}\n{exc}", flush=True)
        return False, str(exc)
    except Exception as exc:
        tb = traceback.format_exc()
        try:
            cleanup(ctx)
        except Exception as cleanup_exc:
            tb = f"{tb}\nCleanup failed: {cleanup_exc}"
        print(f"ERROR {name}: {description}\n{exc}", flush=True)
        return False, tb


def run_all_scenarios() -> bool:
    print_scenario_catalog()
    failures: list[tuple[str, str, str]] = []
    for name, description, fn in SCENARIOS:
        passed, detail = run_scenario(name, description, fn)
        if not passed:
            failures.append((name, description, detail))

    total = len(SCENARIOS)
    passed = total - len(failures)
    print("\n=== SUMMARY ===", flush=True)
    print(f"total: {total}", flush=True)
    print(f"passed: {passed}", flush=True)
    print(f"failed: {len(failures)}", flush=True)
    if failures:
        print("\nSCENARIO FAILURES", flush=True)
        for name, description, detail in failures:
            print(f"\n{name}: {description}\n{detail}", flush=True)
        return False
    print("ALL SCENARIOS PASSED", flush=True)
    return True


if __name__ == "__main__":
    ok = run_all_scenarios()
    raise SystemExit(0 if ok else 1)
