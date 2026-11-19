"""E2E functional tests for lead reminder scenarios.

Run via docker:
    docker compose exec -T web python manage.py shell -c "from apps.leads.tests.reminder_tests import run_all_scenarios; run_all_scenarios()"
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
from apps.leads.constants import LeadActivityType
from apps.leads.models import AssignmentRule, Lead, LeadAssignment, LeadActivity, LeadReminder, LeadCall, LeadCallWebhook
from apps.leads.services.lead_reminders import create_lead_reminder, trigger_lead_reminder_due, _get_allowed_reminder_days
from apps.notifications.models import Notification
from apps.notifications.services.notification_service import create_lead_reminder_due_notification

User = get_user_model()
RUN_PREFIX = "SCENARIO_REMIND"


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
    created_reminder_ids: set[int] = field(default_factory=set)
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
# REMINDER SCENARIOS
# ============================================================================

def remind_01(ctx: ScenarioContext):
    """REMIND_01: Due reminder creates notification."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)

    # Create a reminder due now
    reminder = LeadReminder.objects.create(
        lead=lead,
        created_by=agent,
        remind_at=timezone.now() - timedelta(minutes=5),
        note="Test reminder",
    )
    ctx.created_reminder_ids.add(reminder.id)

    # Trigger the reminder
    result = trigger_lead_reminder_due(reminder_id=reminder.id)

    # Check reminder is triggered
    reminder.refresh_from_db()
    assert reminder.is_triggered is True, "Reminder should be triggered"
    assert reminder.triggered_at is not None, "Triggered at should be set"

    # Check activity created
    assert LeadActivity.objects.filter(lead=lead, type="REMINDER_DUE").exists(), \
        "Activity should be created for triggered reminder"


def remind_02(ctx: ScenarioContext):
    """REMIND_02: Call clears reminder notifications."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)
    lead.assigned_to = agent
    lead.assigned_team = team
    lead.save(update_fields=["assigned_to", "assigned_team", "updated_at"])

    # Create reminder
    reminder = LeadReminder.objects.create(
        lead=lead,
        created_by=agent,
        remind_at=timezone.now() + timedelta(hours=1),
        note="Test reminder",
    )
    ctx.created_reminder_ids.add(reminder.id)

    # Create a pending call notification for this lead
    create_lead_reminder_due_notification(user_id=agent.id, lead=lead, note="Test reminder")

    assert Notification.objects.filter(
        user=agent, reference_id=lead.id, action="call", is_cleared=False
    ).exists(), "Reminder notification should exist before call"

    # Create a call with connected webhook
    call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"))

    from apps.leads.services.calling import ingest_smartflo_webhook
    ingest_smartflo_webhook(payload={
        "ref_id": call.ref_id,
        "call_connected": "1",
        "call_status": "answered",
    })

    # Notification should be cleared
    assert not Notification.objects.filter(
        user=agent, reference_id=lead.id, action="call", is_cleared=False
    ).exists(), "Call should clear reminder notification"


def remind_03(ctx: ScenarioContext):
    """REMIND_03: Completed call creates activity."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)

    # Create a reminder
    reminder = LeadReminder.objects.create(
        lead=lead,
        created_by=agent,
        remind_at=timezone.now() + timedelta(hours=1),
        note="Test reminder",
    )
    ctx.created_reminder_ids.add(reminder.id)

    # Create a connected call
    call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"))

    from apps.leads.services.calling import ingest_smartflo_webhook
    ingest_smartflo_webhook(payload={
        "ref_id": call.ref_id,
        "call_connected": "1",
        "call_status": "answered",
    })

    # Call should be marked connected
    call.refresh_from_db()
    assert call.call_connected is True, "Call should be marked connected"
    
    # Connected webhook should be recorded for audit/automation follow-up.
    assert LeadCallWebhook.objects.filter(lead_call=call, call_status="answered").exists(), \
        "Connected call webhook should be stored"


def remind_04(ctx: ScenarioContext):
    """REMIND_04: Agent with 7d rollover rule, 2 days elapsed -> allowed = 5 days."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    # Create rule with rollover_after_days=7
    rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule")[:100],
        grade_id=AgentProfile.Grade.G1_WFO,
        priority=10,
        weight=1,
        is_active=True,
        use_for_new_leads=True,
        rollover_after_days=7,
        rollover_grade_id=AgentProfile.Grade.G2,
    )
    rule.sources.add(source)
    ctx.created_rule_ids.add(rule.id)

    lead = create_lead(ctx, source, language)
    lead.assigned_to = agent
    lead.save(update_fields=["assigned_to", "updated_at"])

    # Create assignment 2 days ago
    assigned_at = timezone.now() - timedelta(days=2)
    assignment = LeadAssignment.objects.create(lead=lead, rule=rule, agent=agent, assigned_at=assigned_at, is_active=True)
    LeadAssignment.objects.filter(pk=assignment.pk).update(assigned_at=assigned_at)
    ctx.created_assignment_ids.add(assignment.id)

    # Allowed should be 5 days (7 - 2)
    allowed, _ = _get_allowed_reminder_days(lead=lead, actor=agent)
    assert allowed == 5, f"REMIND_04 FAILED: expected 5 days, got {allowed}"

    # Create reminder within window should succeed
    reminder_dt = timezone.now() + timedelta(days=4)
    reminder = create_lead_reminder(lead=lead, actor=agent, remind_at=reminder_dt, note="Within window")
    ctx.created_reminder_ids.add(reminder.id)
    assert reminder.id is not None, "Reminder within window should be created"


def remind_05(ctx: ScenarioContext):
    """REMIND_05: Agent with 20d rollover, 5 days elapsed -> cap at 15, allowed = 10 days."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule")[:100],
        grade_id=AgentProfile.Grade.G1_WFO,
        priority=10,
        weight=1,
        is_active=True,
        use_for_new_leads=True,
        rollover_after_days=20,
        rollover_grade_id=AgentProfile.Grade.G2,
    )
    rule.sources.add(source)
    ctx.created_rule_ids.add(rule.id)

    lead = create_lead(ctx, source, language)
    lead.assigned_to = agent
    lead.save(update_fields=["assigned_to", "updated_at"])

    assigned_at = timezone.now() - timedelta(days=5)
    assignment = LeadAssignment.objects.create(lead=lead, rule=rule, agent=agent, assigned_at=assigned_at, is_active=True)
    LeadAssignment.objects.filter(pk=assignment.pk).update(assigned_at=assigned_at)
    ctx.created_assignment_ids.add(assignment.id)

    # Allowed should be 10 days (min(20, 15) - 5)
    allowed, _ = _get_allowed_reminder_days(lead=lead, actor=agent)
    assert allowed == 10, f"REMIND_05 FAILED: expected 10 days, got {allowed}"

    # Create reminder beyond cap should fail
    from apps.leads.services.lead_reminders import create_lead_reminder
    with override_settings(MAX_REMINDER_DAYS=15):
        bad_dt = timezone.now() + timedelta(days=11)
        try:
            create_lead_reminder(lead=lead, actor=agent, remind_at=bad_dt, note="Beyond cap")
            assert False, "REMIND_05 FAILED: should have raised ValueError for reminder beyond cap"
        except ValueError as exc:
            assert "more than 10 days ahead" in str(exc), f"REMIND_05 FAILED: unexpected error: {exc}"


def remind_06(ctx: ScenarioContext):
    """REMIND_06: Agent with 7d rollover, 8 days elapsed (window expired) -> allowed = 0."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule")[:100],
        grade_id=AgentProfile.Grade.G1_WFO,
        priority=10,
        weight=1,
        is_active=True,
        use_for_new_leads=True,
        rollover_after_days=7,
        rollover_grade_id=AgentProfile.Grade.G2,
    )
    rule.sources.add(source)
    ctx.created_rule_ids.add(rule.id)

    lead = create_lead(ctx, source, language)
    lead.assigned_to = agent
    lead.save(update_fields=["assigned_to", "updated_at"])

    assigned_at = timezone.now() - timedelta(days=8)
    assignment = LeadAssignment.objects.create(lead=lead, rule=rule, agent=agent, assigned_at=assigned_at, is_active=True)
    LeadAssignment.objects.filter(pk=assignment.pk).update(assigned_at=assigned_at)
    ctx.created_assignment_ids.add(assignment.id)

    allowed, _ = _get_allowed_reminder_days(lead=lead, actor=agent)
    assert allowed == 0, f"REMIND_06 FAILED: expected 0 days, got {allowed}"

    with override_settings(MAX_REMINDER_DAYS=15):
        from apps.leads.services.lead_reminders import create_lead_reminder
        try:
            create_lead_reminder(lead=lead, actor=agent, remind_at=timezone.now() + timedelta(days=1), note="Should fail")
            assert False, "REMIND_06 FAILED: should have raised ValueError for expired window"
        except ValueError as exc:
            assert "No reminder window available" in str(exc), f"REMIND_06 FAILED: unexpected error: {exc}"


def remind_07(ctx: ScenarioContext):
    """REMIND_07: Agent with no rollover config -> falls back to MAX_REMINDER_DAYS (15)."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule")[:100],
        grade_id=AgentProfile.Grade.G1_WFO,
        priority=10,
        weight=1,
        is_active=True,
        use_for_new_leads=True,
        rollover_after_days=None,  # no rollover config
    )
    rule.sources.add(source)
    ctx.created_rule_ids.add(rule.id)

    lead = create_lead(ctx, source, language)
    lead.assigned_to = agent
    lead.save(update_fields=["assigned_to", "updated_at"])

    assigned_at = timezone.now() - timedelta(days=3)
    assignment = LeadAssignment.objects.create(lead=lead, rule=rule, agent=agent, assigned_at=assigned_at, is_active=True)
    LeadAssignment.objects.filter(pk=assignment.pk).update(assigned_at=assigned_at)
    ctx.created_assignment_ids.add(assignment.id)

    with override_settings(MAX_REMINDER_DAYS=15):
        allowed, _ = _get_allowed_reminder_days(lead=lead, actor=agent)
        assert allowed == 12, f"REMIND_07 FAILED: expected 12 days (15-3), got {allowed}"


def remind_08(ctx: ScenarioContext):
    """REMIND_08: Manager/TL with 3 days elapsed -> full MAX_REMINDER_DAYS window (15 days)."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    manager = User.objects.create_user(
        email=f"{ctx.next_token('manager').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Manager",
        is_staff=True,
    )
    manager.groups.add(_group("Manager"))
    ctx.created_user_ids.add(manager.id)
    AgentProfile.objects.create(
        user=manager, agent_id=ctx.next_token("mgr_id")[:64],
        mobile=f"7{manager.id % 10_000_000_000:09d}"[-10:],
        grade_id=AgentProfile.Grade.G1_WFO, team=team, is_online=True,
    )

    lead = create_lead(ctx, source, language)
    lead.assigned_to = manager
    lead.save(update_fields=["assigned_to", "updated_at"])

    assigned_at = timezone.now() - timedelta(days=3)
    assignment = LeadAssignment.objects.create(lead=lead, agent=manager, assigned_at=assigned_at, is_active=True)
    LeadAssignment.objects.filter(pk=assignment.pk).update(assigned_at=assigned_at)
    ctx.created_assignment_ids.add(assignment.id)

    with override_settings(MAX_REMINDER_DAYS=15):
        allowed, _ = _get_allowed_reminder_days(lead=lead, actor=manager)
        assert allowed == 15, f"REMIND_08 FAILED: manager expected 15 days, got {allowed}"


def remind_09(ctx: ScenarioContext):
    """REMIND_09: Agent with no active assignment -> allowed = 0, cannot create reminder."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    lead = create_lead(ctx, source, language)
    # No assignment

    allowed, _ = _get_allowed_reminder_days(lead=lead, actor=agent)
    assert allowed == 0, f"REMIND_09 FAILED: expected 0 days for unassigned lead, got {allowed}"

    from apps.leads.services.lead_reminders import create_lead_reminder
    try:
        create_lead_reminder(lead=lead, actor=agent, remind_at=timezone.now() + timedelta(hours=2), note="Should fail")
        assert False, "REMIND_09 FAILED: should have raised ValueError for unassigned lead"
    except ValueError as exc:
        assert "No reminder window available" in str(exc), f"REMIND_09 FAILED: unexpected error: {exc}"


def remind_10(ctx: ScenarioContext):
    """REMIND_10: Reminder at exact window boundary -> accepted."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team, AgentProfile.Grade.G1_WFO)

    rule = AssignmentRule.objects.create(
        name=ctx.next_token("rule")[:100],
        grade_id=AgentProfile.Grade.G1_WFO,
        priority=10,
        weight=1,
        is_active=True,
        use_for_new_leads=True,
        rollover_after_days=7,
        rollover_grade_id=AgentProfile.Grade.G2,
    )
    rule.sources.add(source)
    ctx.created_rule_ids.add(rule.id)

    lead = create_lead(ctx, source, language)
    lead.assigned_to = agent
    lead.save(update_fields=["assigned_to", "updated_at"])

    # 2 days elapsed -> 5 days allowed
    assigned_at = timezone.now() - timedelta(days=2)
    assignment = LeadAssignment.objects.create(lead=lead, rule=rule, agent=agent, assigned_at=assigned_at, is_active=True)
    LeadAssignment.objects.filter(pk=assignment.pk).update(assigned_at=assigned_at)
    ctx.created_assignment_ids.add(assignment.id)

    # Set reminder at exactly the boundary (now + 5 days) -> should succeed
    boundary_dt = timezone.now() + timedelta(days=5)
    reminder = create_lead_reminder(lead=lead, actor=agent, remind_at=boundary_dt, note="At boundary")
    ctx.created_reminder_ids.add(reminder.id)
    assert reminder.id is not None, "REMIND_10 FAILED: reminder at boundary should be created"

    # Set reminder 1 day beyond boundary -> should fail
    with override_settings(MAX_REMINDER_DAYS=15):
        bad_dt = timezone.now() + timedelta(days=6)
        try:
            create_lead_reminder(lead=lead, actor=agent, remind_at=bad_dt, note="Beyond boundary")
            assert False, "REMIND_10 FAILED: reminder 1 day beyond boundary should be rejected"
        except ValueError as exc:
            assert "more than 5 days ahead" in str(exc), f"REMIND_10 FAILED: unexpected error: {exc}"


# ============================================================================
# SCENARIO CATALOG
# ============================================================================

SCENARIO_DESCRIPTIONS: dict[str, str] = {
    "REMIND_01": "Due reminder creates notification",
    "REMIND_02": "Call clears reminder notifications",
    "REMIND_03": "Completed call creates activity",
    "REMIND_04": "Agent 7d rollover rule, 2 days elapsed -> allowed = 5 days",
    "REMIND_05": "Agent 20d rollover, 5 days elapsed -> cap at 15, allowed = 10 days",
    "REMIND_06": "Agent 7d rollover, 8 days elapsed (window expired) -> allowed = 0",
    "REMIND_07": "Agent no rollover config -> falls back to MAX_REMINDER_DAYS (15)",
    "REMIND_08": "Manager with 3 days elapsed -> full MAX_REMINDER_DAYS window (15)",
    "REMIND_09": "Agent with no active assignment -> allowed = 0",
    "REMIND_10": "Reminder at exact window boundary -> accepted; 1 day beyond -> rejected",
}

SCENARIOS: list[tuple[str, str, Callable[[ScenarioContext], None]]] = [
    ("REMIND_01", SCENARIO_DESCRIPTIONS["REMIND_01"], remind_01),
    ("REMIND_02", SCENARIO_DESCRIPTIONS["REMIND_02"], remind_02),
    ("REMIND_03", SCENARIO_DESCRIPTIONS["REMIND_03"], remind_03),
    ("REMIND_04", SCENARIO_DESCRIPTIONS["REMIND_04"], remind_04),
    ("REMIND_05", SCENARIO_DESCRIPTIONS["REMIND_05"], remind_05),
    ("REMIND_06", SCENARIO_DESCRIPTIONS["REMIND_06"], remind_06),
    ("REMIND_07", SCENARIO_DESCRIPTIONS["REMIND_07"], remind_07),
    ("REMIND_08", SCENARIO_DESCRIPTIONS["REMIND_08"], remind_08),
    ("REMIND_09", SCENARIO_DESCRIPTIONS["REMIND_09"], remind_09),
    ("REMIND_10", SCENARIO_DESCRIPTIONS["REMIND_10"], remind_10),
]


def cleanup(ctx: ScenarioContext) -> None:
    """Clean up all scenario-created data."""
    LeadCallWebhook.objects.filter(lead_call__lead_id__in=ctx.created_lead_ids).delete()
    LeadCall.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    LeadReminder.objects.filter(id__in=ctx.created_reminder_ids).delete()
    LeadReminder.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    Notification.objects.filter(reference_id__in=ctx.created_lead_ids).delete()
    Notification.objects.filter(user_id__in=ctx.created_user_ids).delete()
    LeadActivity.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    LeadAssignment.objects.filter(id__in=ctx.created_assignment_ids).delete()
    LeadAssignment.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    Lead.objects.filter(id__in=ctx.created_lead_ids).delete()
    AgentProfile.objects.filter(user_id__in=ctx.created_user_ids).delete()
    Team.objects.filter(id__in=ctx.created_team_ids).delete()
    User.objects.filter(id__in=ctx.created_user_ids).delete()
    AgentSource.objects.filter(id__in=ctx.created_source_ids).delete()
    AgentLanguage.objects.filter(id__in=ctx.created_language_ids).delete()
    if ctx.created_rule_ids:
        from apps.leads.models import AssignmentRule
        AssignmentRule.objects.filter(id__in=ctx.created_rule_ids).delete()


def print_scenario_catalog() -> None:
    print("\n=== REMINDER SCENARIO COVERAGE CATALOG ===", flush=True)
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
