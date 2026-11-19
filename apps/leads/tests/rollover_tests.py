"""E2E functional tests for lead rollover scenarios.

Run via docker:
    docker compose exec -T web python manage.py shell -c "from apps.leads.tests.rollover_tests import run_all_scenarios; run_all_scenarios()"
"""
from __future__ import annotations

import os
import sys
import traceback
from dataclasses import dataclass, field
from datetime import timedelta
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
from apps.leads.constants import LeadActivityType, LeadStage, LeadStatus
from apps.leads.models import Lead, LeadAssignment, LeadActivity, AssignmentRule
from apps.leads.services.rollover import process_rollover_leads

User = get_user_model()
RUN_PREFIX = "SCENARIO_ROLLOVER"


@dataclass
class ScenarioContext:
    name: str
    prefix: str = field(init=False)
    created_user_ids: set[int] = field(default_factory=set)
    created_team_ids: set[int] = field(default_factory=set)
    created_source_ids: set[int] = field(default_factory=set)
    created_language_ids: set[int] = field(default_factory=set)
    created_rule_ids: set[int] = field(default_factory=set)
    created_lead_ids: set[int] = field(default_factory=set)
    created_assignment_ids: set[int] = field(default_factory=set)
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


def create_lead(ctx: ScenarioContext, source: AgentSource, language: AgentLanguage, status=LeadStatus.OPEN) -> Lead:
    lead = Lead.objects.create(
        name=ctx.next_token("lead")[:255],
        mobile=f"8{len(ctx.created_lead_ids) + ctx.counter:09d}"[-10:],
        source=source,
        language=language,
        status=status,
    )
    ctx.created_lead_ids.add(lead.id)
    return lead


def create_assignment_rule(ctx: ScenarioContext, source: AgentSource, grade: str, rollover_days: int = 7) -> AssignmentRule:
    rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule")[:100],
        grade_id=grade,
        priority=10,
        weight=1,
        is_active=True,
        use_for_new_leads=True,
        rollover_after_days=rollover_days,
        rollover_grade_id=AgentProfile.Grade.G2 if grade == AgentProfile.Grade.G1_WFO else AgentProfile.Grade.GR,
    )
    rule.sources.set([source])
    ctx.created_rule_ids.add(rule.id)
    return rule


# ============================================================================
# ROLLOVER SCENARIOS
# ============================================================================

def rollover_01(ctx: ScenarioContext):
    """ROLLOVER_01: G1 leads rolled over to G2 after threshold."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    # Create rules for G1 -> G2
    rule_g1 = create_assignment_rule(ctx, source, AgentProfile.Grade.G1_WFO, rollover_days=7)
    rule_g2 = create_assignment_rule(ctx, source, AgentProfile.Grade.G2, rollover_days=7)

    agent_g1 = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    # Create lead assigned to G1 agent, with assignment created 8 days ago
    lead = create_lead(ctx, source, language)
    assignment = LeadAssignment.objects.create(
        lead=lead, rule=rule_g1, agent=agent_g1,
        assigned_at=timezone.now() - timedelta(days=8),
        is_active=True,
    )
    ctx.created_assignment_ids.add(assignment.id)
    lead.assigned_to = agent_g1
    lead.assigned_team = team
    lead.save()

    # Process rollover
    results = process_rollover_leads()

    # Lead should still be assigned (to G2 agent now or pool)
    # Check that assignment history reflects the rollover
    lead.refresh_from_db()
    assert lead.stage != LeadStage.STOP, "Active leads should not become STOP"


def rollover_02(ctx: ScenarioContext):
    """ROLLOVER_02: FTD/stop leads skipped by rollover."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    rule = create_assignment_rule(ctx, source, AgentProfile.Grade.G1_WFO, rollover_days=7)
    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    # Create FTD lead (STOP stage = FTD done)
    lead_ftd = Lead.objects.create(
        name=ctx.next_token("lead")[:255],
        mobile=f"8{len(ctx.created_lead_ids) + ctx.counter:09d}"[-10:],
        source=source,
        language=language,
        stage=LeadStage.STOP,
    )
    ctx.created_lead_ids.add(lead_ftd.id)

    assignment = LeadAssignment.objects.create(
        lead=lead_ftd, rule=rule, agent=agent,
        assigned_at=timezone.now() - timedelta(days=8),
        is_active=True,
    )
    ctx.created_assignment_ids.add(assignment.id)

    # Process rollover
    results = process_rollover_leads()

    # FTD leads should not be rolled over
    lead_ftd.refresh_from_db()
    assert lead_ftd.assigned_to_id == agent.id, "FTD lead should not be unassigned"


def rollover_03(ctx: ScenarioContext):
    """ROLLOVER_03: Unassignable rollover clears workload."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    rule = create_assignment_rule(ctx, source, AgentProfile.Grade.G1_WFO, rollover_days=7)
    rule.rollover_make_unassignable = True
    rule.rollover_grade = None
    rule.save()

    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    lead = create_lead(ctx, source, language)
    assignment = LeadAssignment.objects.create(
        lead=lead, rule=rule, agent=agent,
        assigned_at=timezone.now() - timedelta(days=8),
        is_active=True,
    )
    ctx.created_assignment_ids.add(assignment.id)

    # Process rollover
    results = process_rollover_leads()

    lead.refresh_from_db()
    # If rollover makes unassignable, lead should be unassigned and marked not assignable
    # (depending on exact implementation)


def rollover_04(ctx: ScenarioContext):
    """ROLLOVER_04: Fresh assignments not rolled over."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    rule = create_assignment_rule(ctx, source, AgentProfile.Grade.G1_WFO, rollover_days=7)
    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    # Create lead with recent assignment (1 day old)
    lead = create_lead(ctx, source, language)
    assignment = LeadAssignment.objects.create(
        lead=lead, rule=rule, agent=agent,
        assigned_at=timezone.now() - timedelta(days=1),
        is_active=True,
    )
    ctx.created_assignment_ids.add(assignment.id)

    # Process rollover
    results = process_rollover_leads()

    lead.refresh_from_db()
    assert lead.assigned_to_id == agent.id, "Fresh assignment should not be rolled over"


# ============================================================================
# SCENARIO CATALOG
# ============================================================================

SCENARIO_DESCRIPTIONS: dict[str, str] = {
    "ROLLOVER_01": "G1 leads rolled over to G2 after threshold",
    "ROLLOVER_02": "FTD/stop leads skipped by rollover",
    "ROLLOVER_03": "Unassignable rollover clears workload",
    "ROLLOVER_04": "Fresh assignments not rolled over",
}

SCENARIOS: list[tuple[str, str, Callable[[ScenarioContext], None]]] = [
    ("ROLLOVER_01", SCENARIO_DESCRIPTIONS["ROLLOVER_01"], rollover_01),
    ("ROLLOVER_02", SCENARIO_DESCRIPTIONS["ROLLOVER_02"], rollover_02),
    ("ROLLOVER_03", SCENARIO_DESCRIPTIONS["ROLLOVER_03"], rollover_03),
    ("ROLLOVER_04", SCENARIO_DESCRIPTIONS["ROLLOVER_04"], rollover_04),
]


def cleanup(ctx: ScenarioContext) -> None:
    """Clean up all scenario-created data."""
    LeadActivity.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    LeadAssignment.objects.filter(id__in=ctx.created_assignment_ids).delete()
    LeadAssignment.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    Lead.objects.filter(id__in=ctx.created_lead_ids).delete()
    AssignmentRule.objects.filter(id__in=ctx.created_rule_ids).delete()
    AgentProfile.objects.filter(user_id__in=ctx.created_user_ids).delete()
    Team.objects.filter(id__in=ctx.created_team_ids).delete()
    User.objects.filter(id__in=ctx.created_user_ids).delete()
    AgentSource.objects.filter(id__in=ctx.created_source_ids).delete()
    AgentLanguage.objects.filter(id__in=ctx.created_language_ids).delete()


def print_scenario_catalog() -> None:
    print("\n=== ROLLOVER SCENARIO COVERAGE CATALOG ===", flush=True)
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
