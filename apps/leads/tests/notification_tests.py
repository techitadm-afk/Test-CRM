"""E2E functional tests for notification and assignment scenarios.

Run via docker:
    docker compose exec -T web python manage.py shell -c "from apps.leads.tests.notification_tests import run_all_scenarios; run_all_scenarios()"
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
from apps.leads.constants import LeadActivityType, LeadStage, LeadStatus
from apps.leads.models import AssignmentRule, Lead, LeadAssignment, LeadActivity, LeadCall, LeadCallWebhook, LeadReminder
from apps.leads.services.assignment import AssignmentService
from apps.leads.services.notification_assignment import (
    attempt_assign_lead_to_agent,
    process_agent_offline,
    release_lead_from_agent,
)
from apps.notifications.models import Notification
from apps.notifications.services.notification_service import (
    clear_all_notifications_for_lead,
    create_lead_call_notification,
)

User = get_user_model()
RUN_PREFIX = "SCENARIO_NOTIF"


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
    team = Team.objects.create(name=f"{ctx.next_token('team')}_{unique}"[:150], manager=manager)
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
        user=user, agent_id=f"{ctx.next_token('agent_id')}_{unique}"[:64], mobile=mobile,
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


def _rule(ctx: ScenarioContext, source: AgentSource, grade: str = AgentProfile.Grade.G1_WFO) -> AssignmentRule:
    rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule")[:100],
        grade_id=grade,
        is_active=True,
        use_language_filter=False,
    )
    rule.sources.set([source])
    ctx.created_rule_ids.add(rule.id)
    return rule


# ============================================================================
# NOTIFICATION SCENARIOS
# ============================================================================

def notif_01(ctx: ScenarioContext):
    """NOTIF_01: Assignment creates pending call notification."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)
    _rule(ctx, source)

    # Assign lead
    assignment = AssignmentService().assign_lead(lead, required_grade=AgentProfile.Grade.G1_WFO)
    ctx.created_assignment_ids.add(assignment.id)

    # Check notification exists
    assert Notification.objects.filter(
        user=agent, reference_id=lead.id, action="call", is_cleared=False
    ).exists(), "Assignment should create pending call notification"


def notif_02(ctx: ScenarioContext):
    """NOTIF_02: Connected call clears notification."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)
    _rule(ctx, source)

    # Assign lead
    assignment = AssignmentService().assign_lead(lead, required_grade=AgentProfile.Grade.G1_WFO)
    ctx.created_assignment_ids.add(assignment.id)

    # Create call and simulate connected webhook
    call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"))
    ctx.created_call_ids.add(call.id)

    from apps.leads.services.calling import ingest_smartflo_webhook
    ingest_smartflo_webhook(payload={
        "ref_id": call.ref_id,
        "call_connected": "1",
        "call_status": "answered",
    })

    # Notification should be cleared
    assert not Notification.objects.filter(
        user=agent, reference_id=lead.id, action="call", is_cleared=False
    ).exists(), "Connected call should clear notification"


def notif_03(ctx: ScenarioContext):
    """NOTIF_03: Reassignment clears old notification, creates new."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent_a = create_agent(ctx, team)
    agent_b = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)
    _rule(ctx, source)

    # Assign to agent A
    assignment_a = AssignmentService().assign_lead(lead, required_grade=AgentProfile.Grade.G1_WFO)
    ctx.created_assignment_ids.add(assignment_a.id)

    assert Notification.objects.filter(
        user=agent_a, reference_id=lead.id, action="call", is_cleared=False
    ).exists(), "Agent A should have notification"

    # Force reassignment to agent B by making agent A ineligible.
    agent_a.agent_profile.is_online = False
    agent_a.agent_profile.save(update_fields=["is_online"])

    # Reassign to agent B
    assignment_b = AssignmentService().assign_lead(lead, required_grade=AgentProfile.Grade.G1_WFO)
    ctx.created_assignment_ids.add(assignment_b.id)

    # Agent A notification should be cleared
    assert not Notification.objects.filter(
        user=agent_a, reference_id=lead.id, action="call", is_cleared=False
    ).exists(), "Agent A notification should be cleared after reassignment"

    # Agent B should have notification
    assert Notification.objects.filter(
        user=agent_b, reference_id=lead.id, action="call", is_cleared=False
    ).exists(), "Agent B should have new notification"


def notif_04(ctx: ScenarioContext):
    """NOTIF_04: Duplicate notification creation is idempotent."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)
    _rule(ctx, source)

    # Create notification twice
    notif1 = create_lead_call_notification(user_id=agent.id, lead_id=lead.id)
    notif2 = create_lead_call_notification(user_id=agent.id, lead_id=lead.id)

    # Should be same notification (idempotent)
    assert notif1.id == notif2.id, "Duplicate notification should be idempotent"

    # Should only have one pending notification
    count = Notification.objects.filter(
        user=agent, reference_id=lead.id, action="call", is_cleared=False
    ).count()
    assert count == 1, f"Should have exactly one pending notification, got {count}"


def notif_05(ctx: ScenarioContext):
    """NOTIF_05: Agent offline clears workload notifications."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)
    _rule(ctx, source)

    # Assign lead
    assignment = AssignmentService().assign_lead(lead, required_grade=AgentProfile.Grade.G1_WFO)
    ctx.created_assignment_ids.add(assignment.id)

    # Make agent offline
    profile = agent.agent_profile
    profile.is_online = False
    profile.save(update_fields=["is_online"])

    # Process offline
    released = process_agent_offline(agent_id=agent.id)

    # Lead should be released and notification cleared
    lead.refresh_from_db()
    assert lead.assigned_to_id is None, "Lead should be unassigned when agent goes offline"
    assert not Notification.objects.filter(
        user=agent, reference_id=lead.id, action="call", is_cleared=False
    ).exists(), "Notification should be cleared when agent goes offline"


def notif_06(ctx: ScenarioContext):
    """NOTIF_06: Unassign clears notifications and reminders."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)
    _rule(ctx, source)

    # Assign lead
    assignment = AssignmentService().force_assign_lead(lead, agent_user=agent)
    if assignment:
        ctx.created_assignment_ids.add(assignment.id)

    # Create a reminder
    reminder = LeadReminder.objects.create(
        lead=lead, created_by=agent, remind_at=timezone.now() + timedelta(hours=1),
        note="Test reminder"
    )

    # Release lead
    released = release_lead_from_agent(lead_id=lead.id, agent_id=agent.id, reason="test")

    assert released is True, "Release should succeed"
    assert not Notification.objects.filter(
        user=agent, reference_id=lead.id, action="call", is_cleared=False
    ).exists(), "Notifications should be cleared on unassign"

    # Future reminders should be deleted
    assert not LeadReminder.objects.filter(id=reminder.id).exists(), "Future reminders should be deleted on unassign"


def notif_07(ctx: ScenarioContext):
    """NOTIF_07: System direct assignment ignores rules disabled for new leads; rollover/manual path still works."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    g1_agent = create_agent(ctx, team, grade=AgentProfile.Grade.G1_WFH)
    g2_agent = create_agent(ctx, team, grade=AgentProfile.Grade.G2)
    g1_agent.last_login = timezone.now()
    g1_agent.save(update_fields=["last_login"])
    g2_agent.last_login = timezone.now()
    g2_agent.save(update_fields=["last_login"])

    g1_rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule_g1_new")[:100],
        grade_id=AgentProfile.Grade.G1_WFH,
        is_active=True,
        use_for_new_leads=True,
        use_language_filter=False,
    )
    g1_rule.sources.set([source])
    ctx.created_rule_ids.add(g1_rule.id)

    g2_rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule_g2_old")[:100],
        grade_id=AgentProfile.Grade.G2,
        is_active=True,
        use_for_new_leads=False,
        use_language_filter=False,
    )
    g2_rule.sources.set([source])
    ctx.created_rule_ids.add(g2_rule.id)

    lead = create_lead(ctx, source, language)

    # New lead is assignable to G1 direct/system path.
    first_pick = attempt_assign_lead_to_agent(agent_id=g1_agent.id)
    lead.refresh_from_db()
    assert first_pick is not None, "New lead should be picked by eligible new-lead-enabled rule"
    assert lead.assigned_to_id == g1_agent.id, "Lead should first assign to G1 agent"

    # Release from first agent (offline-style), then G2 direct/system path must still skip.
    released = release_lead_from_agent(lead_id=lead.id, agent_id=g1_agent.id, reason="agent_offline")
    assert released is True, "Lead release should succeed"
    second_pick = attempt_assign_lead_to_agent(agent_id=g2_agent.id)
    lead.refresh_from_db()
    assert second_pick is None, "System direct path should ignore rules with use_for_new_leads=False"
    assert lead.assigned_to_id is None, "Lead should remain unassigned in G2 direct/system path"

    # Rollover/manual service path can still target G2.
    rollover_like = AssignmentService().assign_lead(lead, required_grade=AgentProfile.Grade.G2)
    lead.refresh_from_db()
    assert rollover_like is not None, "Rollover/manual service path should still assign to G2"
    assert lead.assigned_to_id == g2_agent.id, "Lead should assign to G2 via rollover/manual path"


def notif_08(ctx: ScenarioContext):
    """NOTIF_08: Released old leads keep latest-rule routing and final rollover action."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    g1_agent = create_agent(ctx, team, grade=AgentProfile.Grade.G1_WFO)
    g2_agent_a = create_agent(ctx, team, grade=AgentProfile.Grade.G2)
    g2_agent_b = create_agent(ctx, team, grade=AgentProfile.Grade.G2)
    for agent in (g1_agent, g2_agent_a, g2_agent_b):
        agent.last_login = timezone.now()
        agent.save(update_fields=["last_login"])

    g1_rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule_g1_new")[:100],
        grade_id=AgentProfile.Grade.G1_WFO,
        is_active=True,
        use_for_new_leads=True,
        use_language_filter=False,
    )
    g1_rule.sources.set([source])
    ctx.created_rule_ids.add(g1_rule.id)

    g2_rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule_g2_old")[:100],
        grade_id=AgentProfile.Grade.G2,
        is_active=True,
        use_for_new_leads=False,
        use_language_filter=False,
        rollover_after_days=7,
        rollover_make_unassignable=True,
    )
    g2_rule.sources.set([source])
    ctx.created_rule_ids.add(g2_rule.id)

    lead = create_lead(ctx, source, language)
    assignment = AssignmentService().assign_lead(lead, required_grade=AgentProfile.Grade.G2)
    ctx.created_assignment_ids.add(assignment.id)
    assert assignment.agent_id == g2_agent_a.id, "Setup should assign lead to first G2 agent"

    released = release_lead_from_agent(lead_id=lead.id, agent_id=g2_agent_a.id, reason="agent_offline")
    assert released is True, "Release should succeed"

    g1_pick = attempt_assign_lead_to_agent(agent_id=g1_agent.id)
    lead.refresh_from_db()
    assert g1_pick is None, "Released old lead should not fall back to new/G1 rule"
    assert lead.assigned_to_id is None, "Lead should remain available for old-rule routing"

    g2_pick = attempt_assign_lead_to_agent(agent_id=g2_agent_b.id)
    lead.refresh_from_db()
    assert g2_pick is not None, "Released old lead should reassign within latest G2 rule"
    assert lead.assigned_to_id == g2_agent_b.id, "Lead should reassign to another G2 agent"

    # Expired cumulative G2 time should execute the rule's final unassignable action.
    release_lead_from_agent(lead_id=lead.id, agent_id=g2_agent_b.id, reason="agent_offline")
    LeadAssignment.objects.filter(lead=lead, rule=g2_rule).update(
        assigned_at=timezone.now() - timedelta(days=8),
        unassigned_at=timezone.now() - timedelta(days=1),
    )

    expired_pick = attempt_assign_lead_to_agent(agent_id=g2_agent_a.id)
    lead.refresh_from_db()
    assert expired_pick is None, "Expired final-rule lead should not be reassigned"
    assert lead.is_assignable is False, "Expired final-rule lead should become unassignable"
    assert lead.assigned_to_id is None, "Expired final-rule lead should stay unassigned"


# ============================================================================
# SCENARIO CATALOG
# ============================================================================

SCENARIO_DESCRIPTIONS: dict[str, str] = {
    "NOTIF_01": "Assignment creates pending call notification",
    "NOTIF_02": "Connected call clears notification",
    "NOTIF_03": "Reassignment clears old notification, creates new",
    "NOTIF_04": "Duplicate notification creation is idempotent",
    "NOTIF_05": "Agent offline clears workload notifications",
    "NOTIF_06": "Unassign clears notifications and reminders",
    "NOTIF_07": "System direct path ignores use_for_new_leads=False while rollover/manual path remains valid",
    "NOTIF_08": "Released old leads keep latest-rule routing and final rollover action",
}

SCENARIOS: list[tuple[str, str, Callable[[ScenarioContext], None]]] = [
    ("NOTIF_01", SCENARIO_DESCRIPTIONS["NOTIF_01"], notif_01),
    ("NOTIF_02", SCENARIO_DESCRIPTIONS["NOTIF_02"], notif_02),
    ("NOTIF_03", SCENARIO_DESCRIPTIONS["NOTIF_03"], notif_03),
    ("NOTIF_04", SCENARIO_DESCRIPTIONS["NOTIF_04"], notif_04),
    ("NOTIF_05", SCENARIO_DESCRIPTIONS["NOTIF_05"], notif_05),
    ("NOTIF_06", SCENARIO_DESCRIPTIONS["NOTIF_06"], notif_06),
    ("NOTIF_07", SCENARIO_DESCRIPTIONS["NOTIF_07"], notif_07),
    ("NOTIF_08", SCENARIO_DESCRIPTIONS["NOTIF_08"], notif_08),
]


def cleanup(ctx: ScenarioContext) -> None:
    """Clean up all scenario-created data."""
    from apps.leads.models import AssignmentRule, LeadAssignment, LeadCall, LeadReminder, LeadActivity
    from apps.notifications.models import Notification
    LeadCall.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    LeadReminder.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    LeadReminder.objects.filter(created_by_id__in=ctx.created_user_ids).delete()
    Notification.objects.filter(reference_id__in=ctx.created_lead_ids).delete()
    Notification.objects.filter(user_id__in=ctx.created_user_ids).delete()
    LeadActivity.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    LeadAssignment.objects.filter(id__in=ctx.created_assignment_ids).delete()
    LeadAssignment.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    LeadAssignment.objects.filter(agent_id__in=ctx.created_user_ids).delete()
    Lead.objects.filter(assigned_to_id__in=ctx.created_user_ids).update(assigned_to=None, assigned_team=None)
    Lead.objects.filter(assigned_team_id__in=ctx.created_team_ids).update(assigned_to=None, assigned_team=None)
    Lead.objects.filter(id__in=ctx.created_lead_ids).delete()
    Lead.objects.filter(assigned_team_id__in=ctx.created_team_ids).delete()
    AssignmentRule.objects.filter(id__in=ctx.created_rule_ids).delete()
    AgentProfile.objects.filter(user_id__in=ctx.created_user_ids).delete()
    Team.objects.filter(id__in=ctx.created_team_ids).delete()
    User.objects.filter(id__in=ctx.created_user_ids).delete()
    AgentSource.objects.filter(id__in=ctx.created_source_ids).delete()
    AgentLanguage.objects.filter(id__in=ctx.created_language_ids).delete()


def print_scenario_catalog() -> None:
    print("\n=== NOTIFICATION SCENARIO COVERAGE CATALOG ===", flush=True)
    for name, description, _ in SCENARIOS:
        print(f"{name}: {description}", flush=True)


def run_scenario(name: str, description: str, fn: Callable[[ScenarioContext], None]) -> tuple[bool, str]:
    print(f"\n=== {name}: {description} ===", flush=True)
    ctx = ScenarioContext(name=name)
    try:
        with override_settings(LEADS_USE_CELERY=False, INTEGRATIONS_USE_CELERY=False):
            from apps.leads.models import AssignmentRule
            AssignmentRule.objects.all().update(is_active=False)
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
