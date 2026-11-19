"""New rollover scenario tests for rule-driven rollover without fallbacks or defaults.

Run via docker:
    docker compose exec -T web python manage.py shell -c "from apps.leads.tests.rollover_new_scenarios import run_all_scenarios; run_all_scenarios()"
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
from apps.leads.services.rollover import RolloverService, process_rollover_leads

User = get_user_model()
RUN_PREFIX = "SCENARIO_ROLLOVER_NEW"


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


def create_agent(ctx: ScenarioContext, team: Team, grade: str = AgentProfile.Grade.G1_WFO, languages: list[AgentLanguage] | None = None) -> User:
    user = User.objects.create_user(
        email=f"{ctx.next_token('agent').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Agent {ctx.counter}",
        is_staff=True,
    )
    user.groups.add(_group("Agent"))
    ctx.created_user_ids.add(user.id)
    mobile = f"9{user.id % 10_000_000_000:09d}"[-10:]
    profile = AgentProfile.objects.create(
        user=user, agent_id=ctx.next_token("agent_id")[:64], mobile=mobile,
        grade_id=grade, team=team, is_online=True,
    )
    if languages:
        profile.languages.set(languages)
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


def create_assignment_rule(
    ctx: ScenarioContext,
    source: AgentSource,
    grade: str,
    rollover_days: int | None = None,
    rollover_grade: str | None = None,
    rollover_make_unassignable: bool = False,
    is_active: bool = True,
) -> AssignmentRule:
    """Create a rule. rollover_days=None means explicitly no rollover config."""
    rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule")[:100],
        grade_id=grade,
        priority=10,
        weight=1,
        is_active=is_active,
        use_for_new_leads=True,
        rollover_after_days=rollover_days,
        rollover_grade_id=rollover_grade,
        rollover_make_unassignable=rollover_make_unassignable,
    )
    rule.sources.set([source])
    ctx.created_rule_ids.add(rule.id)
    return rule


def create_assignment(
    ctx: ScenarioContext,
    lead: Lead,
    agent: User,
    rule: AssignmentRule | None,
    days_ago: int = 0,
    hours_ago: int = 0,
) -> LeadAssignment:
    assigned_at = timezone.now() - timedelta(days=days_ago, hours=hours_ago)
    assignment = LeadAssignment.objects.create(
        lead=lead,
        rule=rule,
        agent=agent,
        assigned_at=assigned_at,
        is_active=True,
    )
    # auto_now_add=True ignores passed values at INSERT level.
    # Force the correct timestamp via update to ensure test accuracy.
    LeadAssignment.objects.filter(pk=assignment.pk).update(assigned_at=assigned_at)
    assignment.refresh_from_db()
    ctx.created_assignment_ids.add(assignment.id)
    lead.assigned_to = agent
    lead.save(update_fields=["assigned_to", "updated_at"])
    return assignment


# ============================================================================
# ROLLOVER SCENARIOS
# ============================================================================

def rollover_05(ctx: ScenarioContext):
    """ROLLOVER_05: Rule with explicit rollover_after_days=1, assignment 25h old -> fires rollover."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    # Rule G1 with 1-day rollover -> G2
    rule_g1 = create_assignment_rule(ctx, source, AgentProfile.Grade.G1_WFO, rollover_days=1, rollover_grade=AgentProfile.Grade.G2)
    # Rule G2 to receive the rolled-over lead (must match same source)
    rule_g2 = create_assignment_rule(ctx, source, AgentProfile.Grade.G2, rollover_days=7, rollover_grade=AgentProfile.Grade.G2)
    agent_g1 = create_agent(ctx, team, AgentProfile.Grade.G1_WFO, languages=[language])
    agent_g2 = create_agent(ctx, team, AgentProfile.Grade.G2, languages=[language])

    lead = create_lead(ctx, source, language)
    create_assignment(ctx, lead, agent_g1, rule_g1, hours_ago=25)

    results = process_rollover_leads()

    lead.refresh_from_db()
    assert lead.assigned_to_id != agent_g1.id, \
        "ROLLOVER_05 FAILED: Lead should have rolled over from G1 agent after 25h (>24h threshold), but still assigned to same agent"


def rollover_06(ctx: ScenarioContext):
    """ROLLOVER_06: Rule with rollover_after_days=None (explicit no rollover) -> no rollover."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    # Rule with NO rollover config (null) - explicit no-rollover intent
    rule = create_assignment_rule(ctx, source, AgentProfile.Grade.G1_WFO, rollover_days=None, rollover_grade=AgentProfile.Grade.G2)
    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    lead = create_lead(ctx, source, language)
    create_assignment(ctx, lead, agent, rule, days_ago=10)

    process_rollover_leads()

    lead.refresh_from_db()
    assert lead.assigned_to_id == agent.id, \
        "ROLLOVER_06 FAILED: Lead with rule.rollover_after_days=None should NOT roll over, but was reassigned"


def rollover_07(ctx: ScenarioContext):
    """ROLLOVER_07: Assignment with NO rule (rule=None) -> no rollover."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    lead = create_lead(ctx, source, language)
    # Assignment with no rule - simulates leads assigned outside rule flow
    create_assignment(ctx, lead, agent, rule=None, days_ago=10)

    process_rollover_leads()

    lead.refresh_from_db()
    assert lead.assigned_to_id == agent.id, \
        "ROLLOVER_07 FAILED: Lead with no rule should NOT roll over, but was reassigned"


def rollover_08(ctx: ScenarioContext):
    """ROLLOVER_08: FTD/stop lead with rollover rule -> no rollover (FTD untouched)."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    rule = create_assignment_rule(ctx, source, AgentProfile.Grade.G1_WFO, rollover_days=1, rollover_grade=AgentProfile.Grade.G2)
    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    lead = create_lead(ctx, source, language, status=LeadStatus.FTD)
    lead.stage = LeadStage.STOP  # FTD leads
    lead.save()
    ctx.created_lead_ids.add(lead.id)

    create_assignment(ctx, lead, agent, rule, days_ago=10)

    process_rollover_leads()

    lead.refresh_from_db()
    assert lead.assigned_to_id == agent.id, \
        "ROLLOVER_08 FAILED: FTD/stop lead should NOT be touched by rollover, but was reassigned"
    assert lead.stage == LeadStage.STOP, \
        "ROLLOVER_08 FAILED: FTD/stop lead stage must remain STOP"


def rollover_09(ctx: ScenarioContext):
    """ROLLOVER_09: Rule rollover_after_days=1, assignment 23h old -> below threshold, no rollover."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    rule = create_assignment_rule(ctx, source, AgentProfile.Grade.G1_WFO, rollover_days=1, rollover_grade=AgentProfile.Grade.G2)
    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    lead = create_lead(ctx, source, language)
    create_assignment(ctx, lead, agent, rule, hours_ago=23)  # 23h < 24h threshold

    process_rollover_leads()

    lead.refresh_from_db()
    assert lead.assigned_to_id == agent.id, \
        "ROLLOVER_09 FAILED: Lead with 23h age and 1-day threshold should NOT roll over yet, but was reassigned"


def rollover_10(ctx: ScenarioContext):
    """ROLLOVER_10: Rule rollover_after_days=1, assignment 25h old -> exceeds threshold, fires rollover."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    # Rule G1 -> G2 with 1-day rollover
    rule_g1 = create_assignment_rule(ctx, source, AgentProfile.Grade.G1_WFO, rollover_days=1, rollover_grade=AgentProfile.Grade.G2)
    # Rule G2 to receive the rolled-over lead
    rule_g2 = create_assignment_rule(ctx, source, AgentProfile.Grade.G2, rollover_days=7, rollover_grade=AgentProfile.Grade.G2)
    agent_g1 = create_agent(ctx, team, AgentProfile.Grade.G1_WFO, languages=[language])
    agent_g2 = create_agent(ctx, team, AgentProfile.Grade.G2, languages=[language])

    lead = create_lead(ctx, source, language)
    create_assignment(ctx, lead, agent_g1, rule_g1, hours_ago=25)

    process_rollover_leads()

    lead.refresh_from_db()
    assert lead.assigned_to_id != agent_g1.id, \
        "ROLLOVER_10 FAILED: Lead with 25h age and 1-day threshold should roll over, but is still on G1 agent"


def rollover_11(ctx: ScenarioContext):
    """ROLLOVER_11: Rule with rollover_make_unassignable=True -> lead becomes unassignable."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    rule = create_assignment_rule(
        ctx, source, AgentProfile.Grade.G1_WFO,
        rollover_days=1,
        rollover_grade=None,
        rollover_make_unassignable=True,
    )
    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    lead = create_lead(ctx, source, language)
    create_assignment(ctx, lead, agent, rule, hours_ago=25)

    process_rollover_leads()

    lead.refresh_from_db()
    assert lead.is_assignable is False, \
        "ROLLOVER_11 FAILED: Lead with rollover_make_unassignable=True should be marked is_assignable=False"
    assert lead.assigned_to_id is None, \
        "ROLLOVER_11 FAILED: Lead with rollover_make_unassignable=True should be unassigned"


def rollover_12(ctx: ScenarioContext):
    """ROLLOVER_12: Inactive assignment rule -> not considered for rollover, no rollover fires."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    # Inactive rule - should be ignored
    rule_inactive = create_assignment_rule(
        ctx, source, AgentProfile.Grade.G1_WFO,
        rollover_days=1,
        rollover_grade=AgentProfile.Grade.G2,
        is_active=False,
    )
    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    lead = create_lead(ctx, source, language)
    create_assignment(ctx, lead, agent, rule_inactive, hours_ago=25)

    process_rollover_leads()

    lead.refresh_from_db()
    assert lead.assigned_to_id == agent.id, \
        "ROLLOVER_12 FAILED: Lead with inactive rule should NOT roll over, but was reassigned"


# ============================================================================
# SCENARIO CATALOG
# ============================================================================

SCENARIO_DESCRIPTIONS: dict[str, str] = {
    "ROLLOVER_05": "Explicit rollover_after_days=1, assignment 25h -> fires rollover",
    "ROLLOVER_06": "rollover_after_days=None -> no rollover (explicit no-rollover rule)",
    "ROLLOVER_07": "Assignment with no rule (rule=None) -> no rollover",
    "ROLLOVER_08": "FTD/stop lead -> no rollover (FTD untouched)",
    "ROLLOVER_09": "rollover_after_days=1, assignment 23h -> below threshold, no rollover",
    "ROLLOVER_10": "rollover_after_days=1, assignment 25h -> exceeds threshold, fires rollover",
    "ROLLOVER_11": "rollover_make_unassignable=True -> lead becomes unassignable",
    "ROLLOVER_12": "Inactive assignment rule -> not considered, no rollover",
}

SCENARIOS: list[tuple[str, str, Callable[[ScenarioContext], None]]] = [
    ("ROLLOVER_05", SCENARIO_DESCRIPTIONS["ROLLOVER_05"], rollover_05),
    ("ROLLOVER_06", SCENARIO_DESCRIPTIONS["ROLLOVER_06"], rollover_06),
    ("ROLLOVER_07", SCENARIO_DESCRIPTIONS["ROLLOVER_07"], rollover_07),
    ("ROLLOVER_08", SCENARIO_DESCRIPTIONS["ROLLOVER_08"], rollover_08),
    ("ROLLOVER_09", SCENARIO_DESCRIPTIONS["ROLLOVER_09"], rollover_09),
    ("ROLLOVER_10", SCENARIO_DESCRIPTIONS["ROLLOVER_10"], rollover_10),
    ("ROLLOVER_11", SCENARIO_DESCRIPTIONS["ROLLOVER_11"], rollover_11),
    ("ROLLOVER_12", SCENARIO_DESCRIPTIONS["ROLLOVER_12"], rollover_12),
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
    print("\n=== NEW ROLLOVER SCENARIO COVERAGE CATALOG ===", flush=True)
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