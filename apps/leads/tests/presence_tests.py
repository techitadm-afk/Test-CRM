"""E2E functional tests for presence and user lifecycle scenarios.

Run via docker:
    docker compose exec -T web python manage.py shell -c "from apps.leads.tests.presence_tests import run_all_scenarios; run_all_scenarios()"
"""
from __future__ import annotations

import os
import sys
import traceback
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Callable
from uuid import uuid4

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
from apps.main.services.presence_service import mark_connected, mark_disconnected
from apps.main.services.presence_sync_service import sync_agent_presence_to_db
from apps.leads.constants import LeadStage
from apps.leads.models import Lead, LeadAssignment, LeadActivity
from apps.leads.services.notification_assignment import process_agent_offline

User = get_user_model()
RUN_PREFIX = "SCENARIO_PRESENCE"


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
    source = AgentSource.objects.create(name=f"{ctx.next_token(name)}_{uuid4().hex[:8]}"[:64])
    ctx.created_source_ids.add(source.id)
    return source


def _language(ctx: ScenarioContext, name: str = "english") -> AgentLanguage:
    language = AgentLanguage.objects.create(name=f"{ctx.next_token(name)}_{uuid4().hex[:8]}"[:64])
    ctx.created_language_ids.add(language.id)
    return language


def _team(ctx: ScenarioContext) -> Team:
    unique = uuid4().hex[:8]
    manager = User.objects.create_user(
        email=f"{ctx.next_token('manager').lower()}_{unique}@example.test",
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
    unique = uuid4().hex[:8]
    user = User.objects.create_user(
        email=f"{ctx.next_token('agent').lower()}_{unique}@example.test",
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
    unique_suffix = f"{uuid4().int % 1_000_000_000:09d}"
    lead = Lead.objects.create(
        name=ctx.next_token("lead")[:255],
        mobile=f"8{unique_suffix}"[-10:],
        source=source,
        language=language,
    )
    ctx.created_lead_ids.add(lead.id)
    return lead


# ============================================================================
# PRESENCE SCENARIOS
# ============================================================================

def presence_01(ctx: ScenarioContext):
    """PRESENCE_01: Online status triggers assignment."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)

    # Verify agent starts online
    profile = AgentProfile.objects.get(user=agent)
    assert profile.is_online is True, "New agent should be online"

    # Trigger assignment via assignment service
    from apps.leads.services.assignment import AssignmentService
    from apps.leads.models import AssignmentRule

    # Create a matching rule
    rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule")[:100],
        grade_id=AgentProfile.Grade.G1_WFO,
        is_active=True,
        use_for_new_leads=True,
        use_language_filter=False,
    )
    rule.sources.set([source])
    ctx.created_rule_ids.add(rule.id)

    # Assign lead
    assignment = AssignmentService().assign_lead(lead, required_grade=AgentProfile.Grade.G1_WFO)
    ctx.created_assignment_ids.add(assignment.id)

    lead.refresh_from_db()
    assert lead.assigned_to_id is not None, "Lead should be assigned to an online agent"


def presence_02(ctx: ScenarioContext):
    """PRESENCE_02: Offline status releases unattempted leads."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)

    from apps.leads.services.assignment import AssignmentService
    from apps.leads.models import AssignmentRule

    rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule")[:100],
        grade_id=AgentProfile.Grade.G1_WFO,
        is_active=True,
    )
    rule.sources.set([source])
    ctx.created_rule_ids.add(rule.id)

    # Assign lead
    AssignmentService().assign_lead(lead, required_grade=AgentProfile.Grade.G1_WFO)

    # Make agent offline
    profile = agent.agent_profile
    profile.is_online = False
    profile.save(update_fields=["is_online"])

    # Process offline
    released = process_agent_offline(agent_id=agent.id)

    lead.refresh_from_db()
    assert lead.assigned_to_id is None, "Lead should be unassigned when agent goes offline"
    assert lead.is_assignable is True, "Non-FTD lead should remain assignable after offline unassign"


def presence_03(ctx: ScenarioContext):
    """PRESENCE_03: Redis sync updates DB is_online."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    # Set agent online in Redis
    mark_connected(agent.id)

    # Sync to DB
    sync_agent_presence_to_db()

    profile = AgentProfile.objects.get(user=agent)
    assert profile.is_online is True, "Agent should be online after sync"

    # Set agent offline in Redis
    mark_disconnected(agent.id)
    # mark_disconnected keeps last_seen fresh for a grace window; clear it to assert offline deterministically
    from apps.main.services.presence_service import _last_seen_key
    from apps.utils.redis_client import get_redis_connection
    client = get_redis_connection()
    if client is not None:
        client.delete(_last_seen_key(agent.id))
    sync_agent_presence_to_db()

    profile.refresh_from_db()
    assert profile.is_online is False, "Agent should be offline after sync"


def presence_04(ctx: ScenarioContext):
    """PRESENCE_04: Offline status retains lead if a call was placed (even call_connected=False)."""
    from apps.leads.models import LeadCall, AssignmentRule
    from apps.leads.services.assignment import AssignmentService

    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)

    rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule")[:100],
        grade_id=AgentProfile.Grade.G1_WFO,
        is_active=True,
    )
    rule.sources.set([source])
    ctx.created_rule_ids.add(rule.id)

    # Assign lead to agent
    AssignmentService().force_assign_lead(lead, agent_user=agent)
    lead.refresh_from_db()
    assert lead.assigned_to_id == agent.id, "Lead should be assigned to agent"

    # Create a placed call (call_connected=False) for the agent
    call = LeadCall.objects.create(
        lead=lead,
        agent=agent,
        ref_id=ctx.next_token("ref"),
        call_connected=False,
    )
    ctx.created_call_ids.add(call.id)

    # Process offline for the agent
    released = process_agent_offline(agent_id=agent.id)

    lead.refresh_from_db()
    assert released == 0, "Lead should NOT be released when a call was placed"
    assert lead.assigned_to_id == agent.id, "Lead should remain assigned to agent after placing call"


# ============================================================================
# USER LIFECYCLE SCENARIOS
# ============================================================================

def user_01(ctx: ScenarioContext):
    """USER_01: User deactivation releases non-FTD leads."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)

    from apps.leads.services.assignment import AssignmentService
    from apps.leads.models import AssignmentRule

    rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule")[:100],
        grade_id=AgentProfile.Grade.G1_WFO,
        is_active=True,
    )
    rule.sources.set([source])
    ctx.created_rule_ids.add(rule.id)

    AssignmentService().assign_lead(lead, required_grade=AgentProfile.Grade.G1_WFO)

    # Deactivate user
    agent.is_active = False
    agent.save(update_fields=["is_active"])

    lead.refresh_from_db()
    # Non-FTD lead should be released (STOP stage = FTD done)
    assert lead.assigned_to_id is None or lead.stage == LeadStage.STOP, "Non-FTD lead should be released"


def user_02(ctx: ScenarioContext):
    """USER_02: User removal from Agent group releases leads."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)

    from apps.leads.services.assignment import AssignmentService
    from apps.leads.models import AssignmentRule

    rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule")[:100],
        grade_id=AgentProfile.Grade.G1_WFO,
        is_active=True,
    )
    rule.sources.set([source])
    ctx.created_rule_ids.add(rule.id)

    AssignmentService().assign_lead(lead, required_grade=AgentProfile.Grade.G1_WFO)

    # Remove from Agent group
    agent.groups.remove(_group("Agent"))

    lead.refresh_from_db()
    assert lead.assigned_to_id is None or lead.stage == LeadStage.STOP, "Non-FTD lead should be released"


# ============================================================================
# SCENARIO CATALOG
# ============================================================================

SCENARIO_DESCRIPTIONS: dict[str, str] = {
    "PRESENCE_01": "Online status triggers assignment",
    "PRESENCE_02": "Offline status releases unattempted leads",
    "PRESENCE_03": "Redis sync updates DB is_online",
    "PRESENCE_04": "Offline status retains lead if call placed",
    "USER_01": "User deactivation releases non-FTD leads",
    "USER_02": "User removal from Agent group releases leads",
}

SCENARIOS: list[tuple[str, str, Callable[[ScenarioContext], None]]] = [
    ("PRESENCE_01", SCENARIO_DESCRIPTIONS["PRESENCE_01"], presence_01),
    ("PRESENCE_02", SCENARIO_DESCRIPTIONS["PRESENCE_02"], presence_02),
    ("PRESENCE_03", SCENARIO_DESCRIPTIONS["PRESENCE_03"], presence_03),
    ("PRESENCE_04", SCENARIO_DESCRIPTIONS["PRESENCE_04"], presence_04),
    ("USER_01", SCENARIO_DESCRIPTIONS["USER_01"], user_01),
    ("USER_02", SCENARIO_DESCRIPTIONS["USER_02"], user_02),
]


def cleanup(ctx: ScenarioContext) -> None:
    """Clean up all scenario-created data."""
    from apps.leads.models import AssignmentRule, LeadCall
    LeadCall.objects.filter(id__in=ctx.created_call_ids).delete()
    LeadActivity.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    LeadAssignment.objects.filter(id__in=ctx.created_assignment_ids).delete()
    LeadAssignment.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    Lead.objects.filter(assigned_team_id__in=ctx.created_team_ids).update(assigned_team=None, assigned_to=None)
    Lead.objects.filter(assigned_team_id__in=ctx.created_team_ids).delete()
    Lead.objects.filter(id__in=ctx.created_lead_ids).delete()
    AssignmentRule.objects.filter(id__in=ctx.created_rule_ids).delete()
    AgentProfile.objects.filter(user_id__in=ctx.created_user_ids).delete()
    Team.objects.filter(id__in=ctx.created_team_ids).delete()
    User.objects.filter(id__in=ctx.created_user_ids).delete()
    AgentSource.objects.filter(id__in=ctx.created_source_ids).delete()
    AgentLanguage.objects.filter(id__in=ctx.created_language_ids).delete()


def print_scenario_catalog() -> None:
    print("\n=== PRESENCE/USER LIFECYCLE SCENARIO COVERAGE CATALOG ===", flush=True)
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
