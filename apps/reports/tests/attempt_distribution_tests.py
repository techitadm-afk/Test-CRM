"""E2E functional tests for attempt distribution report scenarios.

Run via docker:
    docker compose exec -T web python manage.py shell -c "from apps.reports.tests.attempt_distribution_tests import run_all_scenarios; run_all_scenarios()"
"""
from __future__ import annotations

import os
import sys
import traceback
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Callable

if __name__ == "__main__":
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django

    django.setup()

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test.utils import override_settings
from django.utils import timezone

from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Team
from apps.leads.models import Lead, LeadAssignment, LeadActivity, LeadCall
from apps.leads.constants import LeadActivityType

User = get_user_model()
RUN_PREFIX = "SCENARIO_RPT_ATTEMPT"


def _date_window(days_back=0, days_forward=0):
    """Return (start_dt, end_dt) for a date window relative to today."""
    tz = timezone.get_current_timezone()
    today = timezone.localdate()
    start = timezone.make_aware(datetime.combine(today - timedelta(days=days_back), time.min), tz)
    end = timezone.make_aware(datetime.combine(today + timedelta(days=days_forward), time.max), tz)
    return start, end


@dataclass
class ScenarioContext:
    name: str
    prefix: str = field(init=False)
    created_user_ids: set[int] = field(default_factory=set)
    created_team_ids: set[int] = field(default_factory=set)
    created_source_ids: set[int] = field(default_factory=set)
    created_language_ids: set[int] = field(default_factory=set)
    created_lead_ids: set[int] = field(default_factory=set)
    created_call_ids: set[int] = field(default_factory=set)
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


def _source(ctx: ScenarioContext, name: str = "web") -> AgentSource:
    source = AgentSource.objects.create(name=ctx.next_token(name)[:64])
    ctx.created_source_ids.add(source.id)
    return source


def _language(ctx: ScenarioContext, name: str = "english") -> AgentLanguage:
    language = AgentLanguage.objects.create(name=ctx.next_token(name)[:64])
    ctx.created_language_ids.add(language.id)
    return language


def _team(ctx: ScenarioContext) -> Team:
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
    return team


def create_agent(ctx: ScenarioContext, team: Team, grade: str = AgentProfile.Grade.G1_WFO) -> User:
    user = User.objects.create_user(
        email=f"{ctx.next_token('agent').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Agent {ctx.counter}",
        is_staff=True,
    )
    user.groups.add(_group("Agent"))
    ctx.created_user_ids.add(user.id)
    mobile = f"9{user.id % 10_000_000_000:09d}"[-10:]
    AgentProfile.objects.create(
        user=user, agent_id=ctx.next_token("agent_id")[:64], mobile=mobile,
        grade_id=grade, team=team, is_online=True,
    )
    return user


def create_lead(ctx: ScenarioContext, source: AgentSource, language: AgentLanguage) -> Lead:
    lead = Lead.objects.create(
        name=ctx.next_token("lead")[:255],
        mobile=f"8{len(ctx.created_lead_ids) + ctx.counter:09d}"[-10:],
        source=source,
        language=language,
    )
    ctx.created_lead_ids.add(lead.id)
    return lead


# ============================================================================
# ATTEMPT DISTRIBUTION SCENARIOS
# ============================================================================

def attempt_01(ctx: ScenarioContext):
    """RPT_ATTEMPT_01: Lead assigned in window with 0 connected calls — zero_attempt bucket removed; lead_claimed should be 0."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)
    start_dt, end_dt = _date_window(days_back=0)

    LeadAssignment.objects.create(lead=lead, agent=agent, assigned_at=timezone.now())

    connected_count = LeadCall.objects.filter(lead=lead, call_connected=True).count()
    assert connected_count == 0, f"Lead should have 0 connected calls, got {connected_count}"

    # lead_claimed for this agent should be 0 (no connected calls)
    from apps.reports.services.attempt_distribution import report_queryset
    qs = report_queryset(agent, start_dt=start_dt, end_dt=end_dt)
    row = qs.filter(id=agent.id).values("lead_claimed").first()
    assert row is not None, "Agent should be in queryset"
    assert row["lead_claimed"] == 0, f"lead_claimed should be 0 for uncontacted lead, got {row['lead_claimed']}"


def attempt_02(ctx: ScenarioContext):
    """RPT_ATTEMPT_02: Lead assigned in window with 3 connected calls — one_attempt bucket should include it."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)
    start_dt, end_dt = _date_window(days_back=0)

    assignment = LeadAssignment.objects.create(lead=lead, agent=agent, assigned_at=timezone.now())

    # Create 3 connected calls
    for i in range(3):
        call = LeadCall.objects.create(
            lead=lead, agent=agent, ref_id=ctx.next_token(f"ref{i}"),
            status=LeadCall.Status.ANSWERED, call_connected=True,
            placed_at=timezone.now(),
        )
        ctx.created_call_ids.add(call.id)

    connected_count = LeadCall.objects.filter(lead=lead, call_connected=True).count()
    assert connected_count == 3, f"Lead should have 3 connected calls, got {connected_count}"

    # lead_claimed should be 1 (has connected calls)
    # one_attempt bucket should be 0 (has 3 calls, not 1)
    # two_attempt bucket should be 0 (has 3 calls, not 2)
    # three_attempt bucket should be 1 (has exactly 3)
    from apps.reports.services.attempt_distribution import report_queryset
    qs = report_queryset(agent, start_dt=start_dt, end_dt=end_dt)
    row = qs.filter(id=agent.id).values("lead_claimed", "one_attempt", "two_attempt", "three_attempt").first()
    assert row is not None, "Agent should be in queryset"
    assert row["lead_claimed"] == 1, f"lead_claimed should be 1, got {row['lead_claimed']}"
    assert row["one_attempt"] == 0, f"one_attempt should be 0 (has 3 calls), got {row['one_attempt']}"
    assert row["two_attempt"] == 0, f"two_attempt should be 0 (has 3 calls), got {row['two_attempt']}"
    assert row["three_attempt"] == 1, f"three_attempt should be 1, got {row['three_attempt']}"


def attempt_03(ctx: ScenarioContext):
    """RPT_ATTEMPT_03: Multi-day window — calls outside window but within today count toward bucket (till-today logic)."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)
    start_dt, end_dt = _date_window(days_back=7)

    assignment = LeadAssignment.objects.create(lead=lead, agent=agent, assigned_at=timezone.now())

    # Create 2 connected calls today (within window)
    for i in range(2):
        call = LeadCall.objects.create(
            lead=lead, agent=agent, ref_id=ctx.next_token(f"ref{i}"),
            status=LeadCall.Status.ANSWERED, call_connected=True,
            placed_at=timezone.now(),
        )
        ctx.created_call_ids.add(call.id)

    # lead_claimed should be 1 (has connected calls in window)
    # two_attempt should be 1 (total 2 calls till today)
    from apps.reports.services.attempt_distribution import report_queryset
    qs = report_queryset(agent, start_dt=start_dt, end_dt=end_dt)
    row = qs.filter(id=agent.id).values("lead_claimed", "two_attempt").first()
    assert row is not None, "Agent should be in queryset"
    assert row["lead_claimed"] == 1, f"lead_claimed should be 1, got {row['lead_claimed']}"
    assert row["two_attempt"] == 1, f"two_attempt should be 1 (2 calls till today), got {row['two_attempt']}"


# ============================================================================
# SCENARIO CATALOG
# ============================================================================

SCENARIO_DESCRIPTIONS: dict[str, str] = {
    "RPT_ATTEMPT_01": "Lead assigned with 0 connected calls — lead_claimed should be 0",
    "RPT_ATTEMPT_02": "Lead assigned with 3 connected calls — three_attempt bucket should be 1",
    "RPT_ATTEMPT_03": "Multi-day window — calls within window count toward lead_claimed and till-today bucket",
}

SCENARIOS: list[tuple[str, str, Callable[[ScenarioContext], None]]] = [
    ("RPT_ATTEMPT_01", SCENARIO_DESCRIPTIONS["RPT_ATTEMPT_01"], attempt_01),
    ("RPT_ATTEMPT_02", SCENARIO_DESCRIPTIONS["RPT_ATTEMPT_02"], attempt_02),
    ("RPT_ATTEMPT_03", SCENARIO_DESCRIPTIONS["RPT_ATTEMPT_03"], attempt_03),
]


def cleanup(ctx: ScenarioContext) -> None:
    """Clean up all scenario-created data."""
    LeadCall.objects.filter(id__in=ctx.created_call_ids).delete()
    LeadActivity.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    Lead.objects.filter(id__in=ctx.created_lead_ids).delete()
    AgentProfile.objects.filter(user_id__in=ctx.created_user_ids).delete()
    Team.objects.filter(id__in=ctx.created_team_ids).delete()
    User.objects.filter(id__in=ctx.created_user_ids).delete()
    AgentSource.objects.filter(id__in=ctx.created_source_ids).delete()
    AgentLanguage.objects.filter(id__in=ctx.created_language_ids).delete()


def print_scenario_catalog() -> None:
    print("\n=== ATTEMPT DISTRIBUTION SCENARIO COVERAGE CATALOG ===", flush=True)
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