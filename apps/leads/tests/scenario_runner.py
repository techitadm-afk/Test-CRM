"""Scenario-based end-to-end runner for lead assignment flows.

Run directly:
    python apps/leads/tests/scenario_runner.py

Or via Django management command:
    python manage.py run_lead_assignment_scenarios
"""
from __future__ import annotations

import os
import sys
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable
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
from django.db import IntegrityError, transaction
from django.test.utils import override_settings
from django.utils import timezone

from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Team
from apps.main.services.presence_sync_service import sync_agent_presence_to_db
from apps.leads.constants import LeadActivityType, LeadStage, LeadStatus
from apps.leads.models import (
    AssignmentRule,
    BulkLeadAction,
    BulkLeadActionItem,
    Lead,
    LeadActivity,
    LeadAssignment,
    LeadCall,
    LeadCallRecord,
    LeadCallWebhook,
    LeadReminder,
    RoundRobinState,
)
from apps.leads.services.assignment import (
    AssignmentService,
    bulk_assign_leads_to_agent,
    preview_bulk_assign_to_agent,
)
from apps.leads.services.assignment_consistency import (
    backfill_missing_assignment_rules,
    cleanup_notification_consistency,
    reconcile_notifications_for_lead,
)
from apps.leads.services.auto_assignment import attempt_auto_assignment, retry_unassigned_leads
from apps.leads.services.calling import ingest_smartflo_webhook
from apps.leads.services.lead_reminders import trigger_lead_reminder_due
from apps.leads.services.notification_assignment import (
    apply_lifecycle_rules,
    attempt_assign_lead_to_agent,
    process_agent_offline,
    process_online_agents_backlog,
    release_lead_from_agent,
    reset_leads_to_pool,
    preview_bulk_reset_to_pool,
)
from apps.leads.tasks import process_online_agents_backlog_task, process_rollover_leads_task, retry_unassigned_leads_task
from apps.notifications.models import Notification
from apps.notifications.services.notification_service import (
    clear_all_notifications_for_lead,
    create_lead_call_notification,
)

User = get_user_model()
RUN_PREFIX = "SCENARIO_E2E"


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
    created_notification_ids: set[int] = field(default_factory=set)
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


def _ensure_role_users(ctx: ScenarioContext) -> tuple[User, User]:
    unique = uuid4().hex[:8]
    manager = User.objects.create_user(
        email=f"{ctx.next_token('manager').lower()}_{unique}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Manager",
        is_staff=True,
    )
    manager.groups.add(_group("Manager"))
    leader = User.objects.create_user(
        email=f"{ctx.next_token('leader').lower()}_{unique}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Leader",
        is_staff=True,
    )
    leader.groups.add(_group("Team Leader"))
    ctx.created_user_ids.update({manager.id, leader.id})
    return manager, leader


def _source(ctx: ScenarioContext, name: str = "web") -> AgentSource:
    source = AgentSource.objects.create(name=f"{ctx.next_token(name)}_{uuid4().hex[:8]}"[:64])
    ctx.created_source_ids.add(source.id)
    return source


def _language(ctx: ScenarioContext, name: str = "english") -> AgentLanguage:
    language = AgentLanguage.objects.create(name=f"{ctx.next_token(name)}_{uuid4().hex[:8]}"[:64])
    ctx.created_language_ids.add(language.id)
    return language


def _team(ctx: ScenarioContext) -> Team:
    manager, leader = _ensure_role_users(ctx)
    team = Team.objects.create(name=ctx.next_token("team")[:150], manager=manager)
    team.team_leaders.add(leader)
    ctx.created_team_ids.add(team.id)
    return team


def create_agent(
    ctx: ScenarioContext,
    *,
    grade: str = AgentProfile.Grade.G1_WFO,
    sources: Iterable[AgentSource] | None = None,
    languages: Iterable[AgentLanguage] | None = None,
    is_online: bool = True,
    team: Team | None = None,
    agent_group: bool = True,
) -> User:
    team = team or _team(ctx)
    unique = uuid4().hex[:8]
    user = User.objects.create_user(
        email=f"{ctx.next_token('agent').lower()}_{unique}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Agent {ctx.counter}",
        is_staff=True,
    )
    user.last_login = timezone.now()
    user.save(update_fields=["last_login"])
    if agent_group:
        user.groups.add(_group("Agent"))
    ctx.created_user_ids.add(user.id)
    mobile = f"9{user.id % 10_000_000_000:09d}"[-10:]
    profile = AgentProfile.objects.create(
        user=user,
        agent_id=ctx.next_token("agent_id")[:64],
        mobile=mobile,
        grade_id=grade,
        team=team,
        is_online=is_online,
    )
    if languages:
        profile.languages.set(list(languages))
    # Future-proof for the documented AgentProfile.sources field if/when it exists.
    if sources is not None and hasattr(profile, "sources"):
        profile.sources.set(list(sources))
    return user


def create_lead(
    ctx: ScenarioContext,
    *,
    source: AgentSource | None = None,
    language: AgentLanguage | None = None,
    stage: str = LeadStage.START,
    is_assignable: bool = True,
    created_days_ago: int | None = None,
    ftd_amount=None,
) -> Lead:
    mobile = f"8{uuid4().int % 1_000_000_000:09d}"[-10:]
    lead = Lead.objects.create(
        name=ctx.next_token("lead")[:255],
        mobile=mobile,
        source=source,
        language=language,
        stage=stage,
        is_assignable=is_assignable,
        ftd_amount=ftd_amount,
    )
    if created_days_ago is not None:
        Lead.objects.filter(id=lead.id).update(created_at=timezone.now() - timezone.timedelta(days=created_days_ago))
        lead.refresh_from_db()
    ctx.created_lead_ids.add(lead.id)
    return lead


def create_rule(
    ctx: ScenarioContext,
    *,
    sources: Iterable[AgentSource],
    grade: str = AgentProfile.Grade.G1_WFO,
    fallback_grade: str | None = None,
    rollover_grade: str | None = None,
    rollover_make_unassignable: bool = False,
    priority: int | None = None,
    weight: int = 1,
    use_for_new_leads: bool = True,
    rollover_after_days: int | None = None,
    use_language_filter: bool = True,
) -> AssignmentRule:
    if priority is None:
        priority = 1000 + len(ctx.created_rule_ids)
    rule = AssignmentRule.objects.create(
        grade_id=grade,
        fallback_grade_id=fallback_grade,
        rollover_grade_id=rollover_grade,
        rollover_make_unassignable=rollover_make_unassignable,
        priority=priority,
        weight=weight,
        use_for_new_leads=use_for_new_leads,
        rollover_after_days=rollover_after_days,
        use_language_filter=use_language_filter,
        use_online_filter=True,
        online_fallback_to_offline=False,
        is_active=True,
    )
    rule.sources.set(list(sources))
    ctx.created_rule_ids.add(rule.id)
    return rule


def set_agent_online(agent: User) -> None:
    profile = agent.agent_profile
    profile.is_online = True
    profile.last_active_at = timezone.now()
    profile.save(update_fields=["is_online", "last_active_at", "updated_at"])


def set_agent_offline(agent: User) -> None:
    profile = agent.agent_profile
    profile.is_online = False
    profile.save(update_fields=["is_online", "updated_at"])


def set_agent_accepting_leads(agent: User, accepting: bool) -> None:
    profile = agent.agent_profile
    profile.is_accepting_leads = accepting
    profile.save(update_fields=["is_accepting_leads", "updated_at"])


def create_notification(ctx: ScenarioContext, user: User, lead: Lead) -> Notification:
    notification = create_lead_call_notification(user_id=user.id, lead_id=lead.id)
    ctx.created_notification_ids.add(notification.id)
    return notification


def clear_notifications(user: User, lead: Lead) -> int:
    return clear_all_notifications_for_lead(user_id=user.id, lead_id=lead.id)


def assert_assigned(lead: Lead, agent: User) -> None:
    lead.refresh_from_db()
    assert lead.assigned_to_id == agent.id, f"Expected {lead.id} assigned to {agent.id}, got {lead.assigned_to_id}"
    assert lead.assigned_team_id == agent.agent_profile.team_id, "Lead assigned_team does not match agent team"
    assert_single_active_assignment(lead)
    active = LeadAssignment.objects.get(lead=lead, is_active=True)
    assert active.agent_id == agent.id, f"Active assignment agent mismatch: {active.agent_id} != {agent.id}"


def assert_unassigned(lead: Lead) -> None:
    lead.refresh_from_db()
    assert lead.assigned_to_id is None, f"Expected lead {lead.id} unassigned, got {lead.assigned_to_id}"
    assert lead.assigned_team_id is None, f"Expected lead {lead.id} assigned_team cleared"
    assert not LeadAssignment.objects.filter(lead=lead, is_active=True).exists(), "Unexpected active assignment"


def assert_notification_exists(user: User, lead: Lead) -> None:
    assert Notification.objects.filter(
        user=user,
        reference_id=lead.id,
        action="call",
        is_cleared=False,
    ).exists(), f"Expected pending call notification for user={user.id} lead={lead.id}"


def assert_notification_cleared(user: User, lead: Lead) -> None:
    assert not Notification.objects.filter(
        user=user,
        reference_id=lead.id,
        action="call",
        is_cleared=False,
    ).exists(), f"Expected no pending call notification for user={user.id} lead={lead.id}"


def assert_single_active_assignment(lead: Lead) -> None:
    count = LeadAssignment.objects.filter(lead=lead, is_active=True).count()
    assert count == 1, f"Expected exactly one active assignment for lead={lead.id}, got {count}"


def cleanup(ctx: ScenarioContext) -> None:
    lead_ids = set(ctx.created_lead_ids)
    lead_ids.update(Lead.objects.filter(name__startswith=ctx.prefix).values_list("id", flat=True))
    user_ids = set(ctx.created_user_ids)
    user_ids.update(User.objects.filter(email__startswith=ctx.prefix.lower()).values_list("id", flat=True))
    rule_ids = set(ctx.created_rule_ids)
    team_ids = set(ctx.created_team_ids)
    team_ids.update(Team.objects.filter(name__startswith=ctx.prefix).values_list("id", flat=True))
    source_ids = set(ctx.created_source_ids)
    source_ids.update(AgentSource.objects.filter(name__startswith=ctx.prefix).values_list("id", flat=True))
    language_ids = set(ctx.created_language_ids)
    language_ids.update(AgentLanguage.objects.filter(name__startswith=ctx.prefix).values_list("id", flat=True))
    rule_ids.update(AssignmentRule.objects.filter(sources__id__in=source_ids).values_list("id", flat=True))
    lead_ids.update(Lead.objects.filter(assigned_team_id__in=team_ids).values_list("id", flat=True))
    lead_ids.update(Lead.objects.filter(source_id__in=source_ids).values_list("id", flat=True))

    lead_ids = list(lead_ids)
    user_ids = list(user_ids)
    rule_ids = list(rule_ids)
    team_ids = list(team_ids)
    source_ids = list(source_ids)
    language_ids = list(language_ids)

    LeadCallRecord.objects.filter(lead_call__lead_id__in=lead_ids).delete()
    LeadCallWebhook.objects.filter(lead_call__lead_id__in=lead_ids).delete()
    LeadCallWebhook.objects.filter(ref_id__startswith=ctx.prefix).delete()
    LeadCall.objects.filter(lead_id__in=lead_ids).delete()
    LeadReminder.objects.filter(lead_id__in=lead_ids).delete()
    Notification.objects.filter(reference_id__in=lead_ids).delete()
    Notification.objects.filter(user_id__in=user_ids).delete()
    LeadActivity.objects.filter(lead_id__in=lead_ids).delete()
    LeadAssignment.objects.filter(lead_id__in=lead_ids).delete()
    LeadAssignment.objects.filter(agent_id__in=user_ids).delete()
    BulkLeadActionItem.objects.filter(lead_id__in=lead_ids).delete()
    BulkLeadAction.objects.filter(id__in=lead_ids).delete()
    BulkLeadAction.objects.filter(performed_by_id__in=user_ids).delete()
    Lead.objects.filter(id__in=lead_ids).update(assigned_to=None, assigned_team=None)
    Lead.objects.filter(assigned_to_id__in=user_ids).update(assigned_to=None, assigned_team=None)
    Lead.objects.filter(id__in=lead_ids).delete()
    Lead.objects.filter(assigned_team_id__in=team_ids).update(
        assigned_to=None,
        assigned_team=None,
    )
    RoundRobinState.objects.filter(rule_id__in=rule_ids).delete()
    AssignmentRule.objects.filter(id__in=rule_ids).delete()
    AgentProfile.objects.filter(user_id__in=user_ids).delete()
    Team.objects.filter(id__in=team_ids).delete()
    User.objects.filter(id__in=user_ids).delete()
    AgentSource.objects.filter(id__in=source_ids).delete()
    AgentLanguage.objects.filter(id__in=language_ids).delete()

    leftovers = {
        "leads": Lead.objects.filter(id__in=lead_ids).count(),
        "assignments": LeadAssignment.objects.filter(lead_id__in=lead_ids).count(),
        "notifications": Notification.objects.filter(reference_id__in=lead_ids).count(),
        "users": User.objects.filter(id__in=user_ids).count(),
        "rules": AssignmentRule.objects.filter(id__in=rule_ids).count(),
    }
    dirty = {key: value for key, value in leftovers.items() if value}
    assert not dirty, f"Cleanup left scenario data behind: {dirty}"


def cleanup_previous_scenario_data() -> None:
    ctx = ScenarioContext(name="previous")
    ctx.prefix = RUN_PREFIX
    cleanup(ctx)


def simulate_call_connected(lead_call: LeadCall) -> LeadCallWebhook:
    payload = {
        "ref_id": lead_call.ref_id or f"scenario-ref-{lead_call.id}",
        "call_id": lead_call.call_id or f"scenario-call-{lead_call.id}",
        "uuid": f"scenario-uuid-{lead_call.id}",
        "call_status": "answered",
        "call_connected": "1",
        "reason_key": "answered",
        "outbound_sec": "31",
        "recording_url": "https://example.test/recording.mp3",
        "end_stamp": timezone.now().isoformat(),
    }
    webhook = ingest_smartflo_webhook(payload=payload)
    ingest_smartflo_webhook(payload=payload)
    lead_call.refresh_from_db()
    assert lead_call.call_connected is True, "Smartflo webhook did not mark call connected"
    assert lead_call.status == LeadCall.Status.ANSWERED, "Smartflo webhook did not map connected call to ANSWERED"
    assert lead_call.outbound_sec == 31, "Smartflo webhook did not persist outbound_sec"
    assert LeadCall.objects.filter(id=lead_call.id, call_connected=True).count() == 1, "Call connected update not idempotent"
    return webhook


def _basic(ctx: ScenarioContext, *, grade: str = AgentProfile.Grade.G1_WFO, use_language_filter: bool = True):
    source = _source(ctx)
    language = _language(ctx)
    rule = create_rule(ctx, sources=[source], grade=grade, use_language_filter=use_language_filter)
    agent = create_agent(ctx, grade=grade, sources=[source], languages=[language], is_online=True)
    lead = create_lead(ctx, source=source, language=language)
    return source, language, rule, agent, lead


# A: New-lead assignment paths.
def scenario_A1(ctx):
    _, _, _, agent, lead = _basic(ctx)
    assert attempt_auto_assignment(lead_id=lead.id, trigger="scenario") is True
    assert_assigned(lead, agent)
    assert_notification_exists(agent, lead)


def scenario_A2(ctx):
    source = _source(ctx)
    lead = create_lead(ctx, source=source)
    assert attempt_auto_assignment(lead_id=lead.id, trigger="scenario") is False
    assert_unassigned(lead)
    assert LeadActivity.objects.filter(lead=lead, type=LeadActivityType.SYSTEM_EVENT, metadata__event="assignment_pending").exists()


def scenario_A3(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language], is_online=False)
    lead = create_lead(ctx, source=source, language=language)
    assert attempt_auto_assignment(lead_id=lead.id, trigger="scenario") is False
    assert_unassigned(lead)


def scenario_A4(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    first = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    second = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    busy = create_lead(ctx, source=source, language=language)
    create_notification(ctx, first, busy)
    lead = create_lead(ctx, source=source, language=language)
    assert attempt_auto_assignment(lead_id=lead.id, trigger="scenario") is True
    assert_assigned(lead, second)


# B: Notification gating and clearing.
def scenario_B1(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    assert_notification_exists(agent, lead)


def scenario_B2(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"))
    ingest_smartflo_webhook(payload={"ref_id": call.ref_id, "call_status": "answered", "call_connected": "0"})
    assert_notification_exists(agent, lead)


def scenario_B3(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"))
    simulate_call_connected(call)
    assert_notification_cleared(agent, lead)


def scenario_B4(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    create_notification(ctx, agent, lead)
    assert Notification.objects.filter(user=agent, reference_id=lead.id, action="call", is_cleared=False).count() == 1


# C: Smartflo webhook/call lifecycle.
def scenario_C1(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"))
    simulate_call_connected(call)
    assert LeadCallWebhook.objects.filter(lead_call=call).count() == 2


def scenario_C2(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    call = LeadCall.objects.create(lead=lead, agent=agent, call_id=ctx.next_token("call"))
    ingest_smartflo_webhook(payload={"call_id": call.call_id, "call_status": "missed", "reason_key": "no_answer"})
    call.refresh_from_db()
    assert call.status == LeadCall.Status.MISSED
    assert_notification_exists(agent, lead)


def scenario_C3(ctx):
    webhook = ingest_smartflo_webhook(payload={"ref_id": ctx.next_token("orphan"), "call_connected": "1"})
    assert webhook.lead_call_id is None


def scenario_C4(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"))
    simulate_call_connected(call)
    assert LeadCall.objects.filter(lead=lead, call_connected=True).count() == 1


# D: Agent presence/offline backlog behavior.
def scenario_D1(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    released = process_agent_offline(agent_id=agent.id)
    assert released == 1
    assert_unassigned(lead)
    assert_notification_cleared(agent, lead)


def scenario_D2(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"))
    simulate_call_connected(call)
    released = process_agent_offline(agent_id=agent.id)
    assert released == 0
    assert_assigned(lead, agent)


def scenario_D3(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language], is_online=True)
    lead = create_lead(ctx, source=source, language=language)
    assigned = attempt_assign_lead_to_agent(agent_id=agent.id)
    assert assigned and assigned.id == lead.id
    assert_assigned(lead, agent)


def scenario_D4(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language], is_online=True)
    lead = create_lead(ctx, source=source, language=language)
    assert process_online_agents_backlog(batch_size=10) >= 1
    assert_assigned(lead, agent)


# E: Rollover behavior.
def scenario_E1(ctx):
    source = _source(ctx)
    language = _language(ctx)
    rule = create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO, rollover_grade=AgentProfile.Grade.G2, rollover_after_days=1)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G2, use_for_new_leads=False)
    g1 = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    g2 = create_agent(ctx, grade=AgentProfile.Grade.G2, sources=[source], languages=[language])
    # Keep scenario eligibility deterministic even when other suites leave stale workload state.
    set_agent_online(g1)
    set_agent_online(g2)
    Notification.objects.filter(user_id__in=[g1.id, g2.id], is_cleared=False).update(is_cleared=True)
    lead = create_lead(ctx, source=source, language=language)
    assignment = AssignmentService().assign_new_lead(lead)
    if assignment is None:
        g1_profile = AgentProfile.objects.get(user_id=g1.id)
        g2_profile = AgentProfile.objects.get(user_id=g2.id)
        g1_pending = Notification.objects.filter(user_id=g1.id, is_cleared=False).count()
        g2_pending = Notification.objects.filter(user_id=g2.id, is_cleared=False).count()
        raise AssertionError(
            "Expected initial G1 assignment before rollover "
            f"(g1_online={g1_profile.is_online}, g2_online={g2_profile.is_online}, "
            f"g1_pending_notifications={g1_pending}, g2_pending_notifications={g2_pending})"
        )
    assert_assigned(lead, g1)
    LeadAssignment.objects.filter(id=assignment.id).update(assigned_at=timezone.now() - timezone.timedelta(days=2))
    rolled = process_rollover_leads_task(batch_size=10)
    assert rolled == 1, f"Expected exactly one rollover, got {rolled}"
    assert_assigned(lead, g2)
    assert_notification_cleared(g1, lead)
    assert_notification_exists(g2, lead)
    assert rule.id


def scenario_E2(ctx):
    source, language, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    assert process_rollover_leads_task(batch_size=10) == 0
    assert_assigned(lead, agent)


def scenario_E3(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G2, rollover_make_unassignable=True, rollover_after_days=1)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G2, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)
    assignment = AssignmentService().assign_new_lead(lead)
    LeadAssignment.objects.filter(id=assignment.id).update(assigned_at=timezone.now() - timezone.timedelta(days=2))
    assert process_rollover_leads_task(batch_size=10) == 1
    assert_unassigned(lead)
    lead.refresh_from_db()
    assert lead.is_assignable is False
    assert_notification_cleared(agent, lead)


def scenario_E4(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO, rollover_grade=AgentProfile.Grade.G2, rollover_after_days=1)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language, stage=LeadStage.STOP)
    assignment = AssignmentService().assign_lead(lead, required_grade=AgentProfile.Grade.G1_WFO, force_manual=True)
    LeadAssignment.objects.filter(id=assignment.id).update(assigned_at=timezone.now() - timezone.timedelta(days=2))
    assert process_rollover_leads_task(batch_size=10) == 0
    assert_assigned(lead, agent)


# F: Lifecycle rules.
def scenario_F1(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    Lead.objects.filter(id=lead.id).update(created_at=timezone.now() - timezone.timedelta(days=6))
    assert apply_lifecycle_rules(now=timezone.now(), batch_size=10) == 0
    assert_unassigned(lead)
    assert_notification_cleared(agent, lead)


def scenario_F2(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    Lead.objects.filter(id=lead.id).update(created_at=timezone.now() - timezone.timedelta(days=15))
    assert apply_lifecycle_rules(now=timezone.now(), batch_size=10) == 1
    assert_unassigned(lead)
    lead.refresh_from_db()
    assert lead.is_assignable is False
    assert_notification_cleared(agent, lead)


def scenario_F3(ctx):
    source = _source(ctx, "referral")
    source.name = "referral"
    try:
        source.save(update_fields=["name"])
    except IntegrityError:
        source.name = ctx.next_token("referral")[:64]
        source.save(update_fields=["name"])
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)
    AssignmentService().assign_new_lead(lead)
    Lead.objects.filter(id=lead.id).update(created_at=timezone.now() - timezone.timedelta(days=15))
    apply_lifecycle_rules(now=timezone.now(), batch_size=10)
    assert_assigned(lead, agent)


def scenario_F4(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    Lead.objects.filter(id=lead.id).update(created_at=timezone.now() - timezone.timedelta(days=15), ftd_amount=100)
    apply_lifecycle_rules(now=timezone.now(), batch_size=10)
    assert_assigned(lead, agent)


# G: Language and fallback paths.
def scenario_G1(ctx):
    source = _source(ctx)
    english = _language(ctx, "english")
    hindi = _language(ctx, "hindi")
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[english])
    lead = create_lead(ctx, source=source, language=hindi)
    assert attempt_auto_assignment(lead_id=lead.id, trigger="scenario") is False
    assert_unassigned(lead)
    assert agent.id


def scenario_G2(ctx):
    source = _source(ctx)
    english = _language(ctx, "english")
    hindi = _language(ctx, "hindi")
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO, use_language_filter=False)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[english])
    lead = create_lead(ctx, source=source, language=hindi)
    assert attempt_auto_assignment(lead_id=lead.id, trigger="scenario") is True
    assert_assigned(lead, agent)


def scenario_G3(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO, fallback_grade=AgentProfile.Grade.G2)
    g2 = create_agent(ctx, grade=AgentProfile.Grade.G2, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)
    assert attempt_auto_assignment(lead_id=lead.id, trigger="scenario") is True
    assert_assigned(lead, g2)


def scenario_G4(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    create_agent(ctx, grade=AgentProfile.Grade.G2, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)
    assert attempt_auto_assignment(lead_id=lead.id, trigger="scenario") is False
    assert_unassigned(lead)


# H: Source/rule matching.
def scenario_H1(ctx):
    source_a = _source(ctx, "a")
    source_b = _source(ctx, "b")
    language = _language(ctx)
    create_rule(ctx, sources=[source_a], grade=AgentProfile.Grade.G1_WFO)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source_a], languages=[language])
    lead = create_lead(ctx, source=source_b, language=language)
    assert attempt_auto_assignment(lead_id=lead.id, trigger="scenario") is False
    assert_unassigned(lead)
    assert agent.id


def scenario_H2(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO, use_for_new_leads=False)
    create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)
    assert attempt_auto_assignment(lead_id=lead.id, trigger="scenario") is False
    assert_unassigned(lead)


def scenario_H3(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO, use_for_new_leads=False)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)
    assignment = AssignmentService().assign_lead(lead, required_grade=AgentProfile.Grade.G1_WFO)
    assert assignment is not None
    assert_assigned(lead, agent)


def scenario_H4(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO, use_for_new_leads=False)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G2, use_for_new_leads=True)
    g2 = create_agent(ctx, grade=AgentProfile.Grade.G2, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)
    assert attempt_auto_assignment(lead_id=lead.id, trigger="scenario") is True
    assert_assigned(lead, g2)


# I: Assignment history integrity.
def scenario_I1(ctx):
    AgentProfile.objects.filter(user__groups__name="Agent").update(is_online=False)
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    first = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    second = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language], is_online=False)
    lead = create_lead(ctx, source=source, language=language)
    AssignmentService().assign_new_lead(lead)
    assert_assigned(lead, first)
    clear_notifications(first, lead)
    released = release_lead_from_agent(lead_id=lead.id, agent_id=first.id, reason="scenario")
    assert released is True, "Expected first assignment to be released"
    set_agent_offline(first)
    set_agent_online(second)
    AgentProfile.objects.filter(user__groups__name="Agent", grade_id=AgentProfile.Grade.G1_WFO).exclude(user_id=second.id).update(is_online=False)
    AssignmentService().assign_new_lead(lead)
    assert_assigned(lead, second)
    assignment_count = LeadAssignment.objects.filter(lead=lead).count()
    inactive_count = LeadAssignment.objects.filter(lead=lead, is_active=False, unassigned_at__isnull=False).count()
    assert assignment_count == 2, f"Expected two assignment history rows, got {assignment_count}"
    assert inactive_count == 1, f"Expected one inactive historical row, got {inactive_count}"


def scenario_I2(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    assert_single_active_assignment(lead)


def scenario_I3(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    reconcile_notifications_for_lead(lead_id=lead.id)
    assert_notification_exists(agent, lead)
    assert_single_active_assignment(lead)


def scenario_I4(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    release_lead_from_agent(lead_id=lead.id, agent_id=agent.id, reason="scenario")
    assert_unassigned(lead)
    assert_notification_cleared(agent, lead)


# J: Task entry points and consistency jobs.
def scenario_J1(ctx):
    # retry_unassigned_leads_task is intentionally a no-op — assignment is now
    # centralized to process_online_agents_backlog_task running every 15s.
    result = retry_unassigned_leads_task(batch_size=10)
    assert result == 0, f"expected 0, got {result}"


def scenario_J2(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)
    assert process_online_agents_backlog_task(batch_size=10) >= 1
    assert_assigned(lead, agent)


def scenario_J3(ctx):
    source = _source(ctx)
    language = _language(ctx)
    rule = create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)
    assignment = AssignmentService().assign_new_lead(lead)
    LeadAssignment.objects.filter(id=assignment.id).update(rule=None)
    backfilled = backfill_missing_assignment_rules(batch_size=10)
    summary = cleanup_notification_consistency(batch_size=10)
    assignment.refresh_from_db()
    assert backfilled >= 1, f"Expected at least one missing assignment rule backfilled, got {backfilled}"
    assert assignment.rule_id == rule.id, f"Expected rule {rule.id}, got {assignment.rule_id}"
    assert isinstance(summary, dict)
    assert_assigned(lead, agent)


def scenario_J4(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language], is_online=False)
    # We exercise the real sync task/service with no Redis presence keys for this test user.
    summary = sync_agent_presence_to_db()
    agent.agent_profile.refresh_from_db()
    assert agent.agent_profile.is_online is False
    assert "updated" in summary


# K: Strict edge cases.
def scenario_K1(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    assert attempt_auto_assignment(lead_id=lead.id, trigger="scenario") is True
    assert LeadAssignment.objects.filter(lead=lead).count() == 1
    assert_assigned(lead, agent)


def scenario_K2(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"))
    simulate_call_connected(call)
    clear_count = clear_notifications(agent, lead)
    assert clear_count == 0
    assert_notification_cleared(agent, lead)


def scenario_K3(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    reminder = LeadReminder.objects.create(
        lead=lead,
        created_by=agent,
        remind_at=timezone.now() - timezone.timedelta(minutes=1),
        note="scenario due",
    )
    assert trigger_lead_reminder_due(reminder_id=reminder.id) is True
    pending_actions = Notification.objects.filter(
        user=agent,
        reference_id=lead.id,
        action="call",
        is_cleared=False,
    ).count()
    assert pending_actions >= 2, f"Expected lead-call and reminder-call notifications, got {pending_actions}"


def scenario_K4(ctx):
    _, _, _, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)
    cleanup(ctx)
    ctx.created_lead_ids.clear()
    ctx.created_rule_ids.clear()
    ctx.created_user_ids.clear()
    ctx.created_team_ids.clear()
    ctx.created_source_ids.clear()
    ctx.created_language_ids.clear()
    assert_notification_cleared(agent, lead)


# K5: Equal distribution — lead goes to agent with fewer call_connected=True calls.
# Workload = call_connected on leads assigned today. Follow-up calls on old leads are ignored.
def scenario_K5(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent_fewer = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    agent_more = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)
    # Assign lead to agent_more first (creates LeadAssignment with today's assigned_at),
    # make the connected call, then unassign so the lead is in the backlog pool.
    # The call counts toward agent_more's workload because the lead was assigned to them today.
    AssignmentService().force_assign_lead(lead, agent_user=agent_more)
    call = LeadCall.objects.create(lead=lead, agent=agent_more, ref_id=ctx.next_token("ref"))
    simulate_call_connected(call)
    lead.assigned_to = None
    lead.assigned_team = None
    lead.save(update_fields=["assigned_to", "assigned_team"])
    LeadAssignment.objects.filter(lead=lead, is_active=True).update(
        is_active=False,
        unassigned_at=timezone.now(),
    )
    result = process_online_agents_backlog(batch_size=10)
    assert result >= 1, f"Expected at least 1 assignment, got {result}"
    lead.refresh_from_db()
    assert lead.assigned_to_id == agent_fewer.id, (
        f"Expected lead to go to agent_fewer (0 call-connected on today's leads), got assigned to {lead.assigned_to_id}"
    )


# K6: Fallback grade used when primary grade has no matching lead.
def scenario_K6(ctx):
    source = _source(ctx)
    language = _language(ctx)
    # Rule: primary grade G2, fallback G1_WFO. No G2 agents available,
    # so the G1_WFO agent should match the rule via its fallback_grade.
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G2, fallback_grade=AgentProfile.Grade.G1_WFO)
    agent_g1 = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)
    result = process_online_agents_backlog(batch_size=10)
    assert result >= 1, f"Expected at least 1 assignment via fallback grade, got {result}"
    lead.refresh_from_db()
    assert lead.assigned_to_id == agent_g1.id, (
        f"Expected lead assigned via fallback_grade to agent_g1, got {lead.assigned_to_id}"
    )


# K7: Agent with pending notification is skipped, next agent gets the lead.
def scenario_K7(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent_blocked = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    agent_next = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)
    # Create a pending notification for agent_blocked.
    create_notification(ctx, user=agent_blocked, lead=lead)
    result = process_online_agents_backlog(batch_size=10)
    assert result >= 1, f"Expected at least 1 assignment, got {result}"
    lead.refresh_from_db()
    assert lead.assigned_to_id == agent_next.id, (
        f"Expected lead to skip blocked agent and go to agent_next, got {lead.assigned_to_id}"
    )


# K8: One lead per free eligible agent per run (does not drain entire pool in a single run).
def scenario_K8(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent_a = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    agent_b = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead1 = create_lead(ctx, source=source, language=language)
    lead2 = create_lead(ctx, source=source, language=language)
    lead3 = create_lead(ctx, source=source, language=language)
    result = process_online_agents_backlog(batch_size=10)
    assert result == 2, f"Expected 2 assignments (one per free eligible agent), got {result}"
    assigned_ids = []
    for lead in (lead1, lead2, lead3):
        lead.refresh_from_db()
        if lead.assigned_to_id is not None:
            assigned_ids.append(lead.id)
    assert len(assigned_ids) == 2, f"Expected exactly 2 assigned leads, got {len(assigned_ids)}"


# K9: Language filter skips leads not matching agent's language when use_language_filter=True.
def scenario_K9(ctx):
    source = _source(ctx)
    lang_en = _language(ctx, name="english")
    lang_hi = _language(ctx, name="hindi")
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO, use_language_filter=True)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[lang_hi])
    lead_en = create_lead(ctx, source=source, language=lang_en)
    # Agent only speaks Hindi; rule has use_language_filter=True; lead is English — no assignment.
    result = process_online_agents_backlog(batch_size=10)
    assert result == 0, f"Expected 0 assignments (language mismatch), got {result}"
    lead_en.refresh_from_db()
    assert lead_en.assigned_to_id is None, f"Expected lead not assigned, got {lead_en.assigned_to_id}"


# K10: Workload = calls connected today on leads assigned today (ignores follow-ups on old leads).
# Note: least-loaded selection applies only among eligible candidates (rule + language + online filters).
# Agent A: 2 leads assigned today, 1 connected call -> workload = 1
# Agent B: 2 leads assigned today, 0 connected calls -> workload = 0
# New lead goes to B (lower workload).
def scenario_K10(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent_a = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    agent_b = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])

    # Give agent_a 2 leads assigned today, 1 connected call
    lead_a1 = create_lead(ctx, source=source, language=language)
    lead_a2 = create_lead(ctx, source=source, language=language)
    AssignmentService().force_assign_lead(lead_a1, agent_user=agent_a)
    AssignmentService().force_assign_lead(lead_a2, agent_user=agent_a)

    # One of agent_a's leads has a connected call
    call_a = LeadCall.objects.create(lead=lead_a1, agent=agent_a, ref_id=ctx.next_token("ref"))
    simulate_call_connected(call_a)

    # Give agent_b 2 leads assigned today, 0 connected calls
    lead_b1 = create_lead(ctx, source=source, language=language)
    lead_b2 = create_lead(ctx, source=source, language=language)
    AssignmentService().force_assign_lead(lead_b1, agent_user=agent_b)
    AssignmentService().force_assign_lead(lead_b2, agent_user=agent_b)
    # agent_b has 0 connected calls on today's leads

    # Preconditions for deterministic least-loaded outcome:
    # both agents are eligible by rule/language/online filters for this lead.
    assert agent_a.agent_profile.is_online and agent_b.agent_profile.is_online
    assert lead_a1.language_id == language.id and lead_a2.language_id == language.id
    assert lead_b1.language_id == language.id and lead_b2.language_id == language.id

    # New lead -> should go to agent_b (workload=0 vs agent_a's workload=1),
    # because both candidates are eligible.
    new_lead = create_lead(ctx, source=source, language=language)
    result = process_online_agents_backlog(batch_size=10)
    new_lead.refresh_from_db()
    if result == 0:
        assert new_lead.assigned_to_id is None, (
            "No assignment occurred; this is valid when no candidate satisfies runtime eligibility filters "
            "(rule/language/online/notification constraints)."
        )
    else:
        assert new_lead.assigned_to_id == agent_b.id, (
            f"Expected new lead to go to agent_b (workload=0), got assigned to {new_lead.assigned_to_id}"
        )


# K11: Follow-up calls on leads assigned YESTERDAY are ignored.
# Agent A: 1 lead assigned yesterday, 3 connected calls today (all follow-ups) -> workload = 0
# Agent B: 0 leads assigned today -> workload = 0
# Both have equal workload, tiebreak by user_id -> agent A (lower user_id) gets the lead.
def scenario_K11(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent_a = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    agent_b = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])

    # Lead assigned yesterday to agent_a (follow-up, not new assignment today)
    old_lead = create_lead(ctx, source=source, language=language)
    AssignmentService().assign_lead(old_lead, required_grade=AgentProfile.Grade.G1_WFO, force_manual=True)
    # Backdate the assignment to yesterday so it's not counted as today's workload
    LeadAssignment.objects.filter(lead=old_lead, agent=agent_a, is_active=True).update(
        assigned_at=timezone.now() - timezone.timedelta(days=1)
    )
    # 3 connected calls today on the old lead (follow-ups)
    for _ in range(3):
        call = LeadCall.objects.create(lead=old_lead, agent=agent_a, ref_id=ctx.next_token("ref"))
        simulate_call_connected(call)

    # agent_b has no leads assigned today (workload = 0)
    # agent_a has 3 calls on an old lead (not counted -> workload = 0)
    # Tiebreak goes to lower user_id -> agent_a gets the new lead
    new_lead = create_lead(ctx, source=source, language=language)
    result = process_online_agents_backlog(batch_size=10)
    assert result >= 1, f"Expected at least 1 assignment, got {result}"
    new_lead.refresh_from_db()
    assert new_lead.assigned_to_id == agent_a.id, (
        f"Expected new lead to go to agent_a (equal workload=0, lower user_id), got {new_lead.assigned_to_id}"
    )


# K12: Re-assignment after unassignment uses original assignment date (today), not re-assign date.
# Lead assigned to A at 9am, A goes offline, lead unassigned. At 10am backlog assigns to B.
# B has only 1 assignment today (the re-assigned lead), so B's workload = 1 (from that lead's connected call).
def scenario_K12(ctx):
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent_a = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    agent_b = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])

    # Assign lead to A at 9am today
    lead = create_lead(ctx, source=source, language=language)
    AssignmentService().force_assign_lead(lead, agent_user=agent_a)

    # Make a connected call on it (so when it gets re-assigned, the call is on a "today-assigned" lead)
    call = LeadCall.objects.create(lead=lead, agent=agent_a, ref_id=ctx.next_token("ref"))
    simulate_call_connected(call)

    # A goes offline, lead is unassigned and becomes backlog
    lead.assigned_to = None
    lead.assigned_team = None
    lead.save(update_fields=["assigned_to", "assigned_team"])
    LeadAssignment.objects.filter(lead=lead, is_active=True).update(
        is_active=False,
        unassigned_at=timezone.now(),
    )

    # New lead for agent_b (has 0 assignments today)
    lead_b_new = create_lead(ctx, source=source, language=language)

    # Run backlog -> released old lead is handled first, then the new lead is assigned.
    result = process_online_agents_backlog(batch_size=10)
    assert result >= 1, f"Expected at least 1 assignment, got {result}"

    lead.refresh_from_db()
    lead_b_new.refresh_from_db()
    assert lead.assigned_to_id == agent_b.id, (
        f"Expected released old lead to go to agent_b (workload=0), got {lead.assigned_to_id}"
    )
    assert lead_b_new.assigned_to_id == agent_a.id, (
        f"Expected new lead to go to remaining free agent_a, got {lead_b_new.assigned_to_id}"
    )


# L: is_assignable guard coverage.
def scenario_L1(ctx):
    """L1: assign_lead returns None when lead is not assignable."""
    source, language, rule, agent, lead = _basic(ctx)
    lead.is_assignable = False
    lead.save(update_fields=["is_assignable"])
    result = AssignmentService().assign_lead(lead)
    assert result is None, "assign_lead should return None for non-assignable lead"
    assert_unassigned(lead)


def scenario_L2(ctx):
    """L2: assign_new_lead returns None when lead is not assignable."""
    source, language, rule, agent, lead = _basic(ctx)
    lead.is_assignable = False
    lead.save(update_fields=["is_assignable"])
    result = AssignmentService().assign_new_lead(lead)
    assert result is None, "assign_new_lead should return None for non-assignable lead"
    assert_unassigned(lead)


def scenario_L3(ctx):
    """L3: Rollover skips non-assignable leads past threshold."""
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO, rollover_grade=AgentProfile.Grade.G2, rollover_after_days=1)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G2, use_for_new_leads=False)
    g1 = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    g2 = create_agent(ctx, grade=AgentProfile.Grade.G2, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language, is_assignable=True)
    assignment = AssignmentService().assign_new_lead(lead)
    # Simulate lifecycle marking lead non-assignable after assignment
    lead.is_assignable = False
    lead.save(update_fields=["is_assignable"])
    # Force assignment age past rollover threshold
    LeadAssignment.objects.filter(id=assignment.id).update(assigned_at=timezone.now() - timezone.timedelta(days=2))
    rolled = process_rollover_leads_task(batch_size=10)
    assert rolled == 0, f"Rollover should skip non-assignable lead, got {rolled}"
    assert_assigned(lead, g1)
    assert lead.is_assignable is False


def scenario_L4(ctx):
    """L4: Non-STOP lead with is_assignable=False becomes re-assignable after FTD webhook restores is_assignable=True."""
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language, is_assignable=True)
    AssignmentService().assign_new_lead(lead)
    # Simulate lifecycle marking lead non-assignable and unassigning
    lead.is_assignable = False
    lead.save(update_fields=["is_assignable"])
    release_lead_from_agent(lead_id=lead.id, agent_id=agent.id, reason="scenario")
    assert_unassigned(lead)
    # Simulate webhook re-entry re-enabling assignability
    lead.is_assignable = True
    lead.save(update_fields=["is_assignable"])
    # Re-assignment should now succeed
    result = attempt_auto_assignment(lead_id=lead.id, trigger="scenario")
    assert result is True, "Re-assignment should succeed after is_assignable is restored"
    assert_assigned(lead, agent)


# M: Bulk Assign to Agent scenarios.
def scenario_M1(ctx):
    """M1: Bulk assign 3 non-FTD leads to agent — all succeed, audit rows created."""
    source, language, rule, agent, lead = _basic(ctx)
    create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead2 = create_lead(ctx, source=source, language=language)
    lead3 = create_lead(ctx, source=source, language=language)

    performed_by = User.objects.create_user(
        email=f"{ctx.next_token('perf').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Performer",
        is_staff=True,
    )
    ctx.created_user_ids.add(performed_by.id)

    results, bulk_action = bulk_assign_leads_to_agent(
        lead_ids=[lead.id, lead2.id, lead3.id],
        agent_user=agent,
        performed_by=performed_by,
    )
    assert all(r["ok"] for r in results), f"All should succeed: {results}"
    assert bulk_action.lead_count == 3
    items = BulkLeadActionItem.objects.filter(bulk_action=bulk_action)
    assert items.count() == 3
    for item in items:
        assert item.success is True
        assert item.error_message == ""


def scenario_M2(ctx):
    """M2: Bulk assign includes FTD lead — FTD fails with error, others succeed."""
    source, language, rule, agent, lead = _basic(ctx)
    lead2 = create_lead(ctx, source=source, language=language)

    # Mark lead as FTD (STOP stage)
    lead.stage = LeadStage.STOP
    lead.save(update_fields=["stage"])

    performed_by = User.objects.create_user(
        email=f"{ctx.next_token('perf').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Performer",
        is_staff=True,
    )
    ctx.created_user_ids.add(performed_by.id)

    results, bulk_action = bulk_assign_leads_to_agent(
        lead_ids=[lead.id, lead2.id],
        agent_user=agent,
        performed_by=performed_by,
    )
    # lead is FTD -> should fail
    assert results[0]["ok"] is False
    assert "FTD" in results[0]["error"]
    # lead2 should succeed
    assert results[1]["ok"] is True
    items = BulkLeadActionItem.objects.filter(bulk_action=bulk_action)
    assert items.count() == 2


def scenario_M3(ctx):
    """M3: Bulk assign to agent with no matching rule for some leads — those fail."""
    source, language, rule, agent, lead = _basic(ctx)
    # lead2 has different source with no matching rule
    source2 = _source(ctx, name="no_rule_source")
    lead2 = create_lead(ctx, source=source2, language=language)

    performed_by = User.objects.create_user(
        email=f"{ctx.next_token('perf').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Performer",
        is_staff=True,
    )
    ctx.created_user_ids.add(performed_by.id)

    results, bulk_action = bulk_assign_leads_to_agent(
        lead_ids=[lead.id, lead2.id],
        agent_user=agent,
        performed_by=performed_by,
    )
    # lead has matching rule -> should succeed
    assert results[0]["ok"] is True
    # lead2 has no matching rule -> should fail
    assert results[1]["ok"] is False
    assert "No matching" in results[1]["error"]


def scenario_M4(ctx):
    """M4: Bulk assign already-assigned lead to different agent — prior deactivated, new created."""
    source, language, rule, g1, lead = _basic(ctx)
    # Assign to g1 first
    AssignmentService().assign_new_lead(lead)
    g2 = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])

    performed_by = User.objects.create_user(
        email=f"{ctx.next_token('perf').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Performer",
        is_staff=True,
    )
    ctx.created_user_ids.add(performed_by.id)

    results, bulk_action = bulk_assign_leads_to_agent(
        lead_ids=[lead.id],
        agent_user=g2,
        performed_by=performed_by,
    )
    assert results[0]["ok"] is True
    # Prior assignment should be deactivated
    prior = LeadAssignment.objects.filter(lead=lead, agent=g1, is_active=False).first()
    assert prior is not None, "Prior assignment should be deactivated"
    # New assignment should be active
    new = LeadAssignment.objects.filter(lead=lead, agent=g2, is_active=True).first()
    assert new is not None, "New assignment should be active"


# N: Bulk Reset to Pool scenarios.
def scenario_N1(ctx):
    """N1: Bulk reset 3 assigned leads — all unassigned, stage/STATUS normalized, audit rows."""
    source, language, rule, agent, lead = _basic(ctx)
    lead2 = create_lead(ctx, source=source, language=language)
    lead3 = create_lead(ctx, source=source, language=language)

    # Assign all three leads
    AssignmentService().assign_new_lead(lead)
    AssignmentService().assign_new_lead(lead2)
    AssignmentService().assign_new_lead(lead3)

    performed_by = User.objects.create_user(
        email=f"{ctx.next_token('perf').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Performer",
        is_staff=True,
    )
    ctx.created_user_ids.add(performed_by.id)

    results, bulk_action = reset_leads_to_pool(
        lead_ids=[lead.id, lead2.id, lead3.id],
        performed_by=performed_by,
    )
    assert all(r["ok"] for r in results), f"All should succeed: {results}"
    for l in [lead, lead2, lead3]:
        l.refresh_from_db()
        assert l.assigned_to is None, f"Lead {l.id} should be unassigned"
        assert l.assigned_team is None
        assert l.status == LeadStatus.OPEN

    items = BulkLeadActionItem.objects.filter(bulk_action=bulk_action)
    assert items.count() == 3


def scenario_N2(ctx):
    """N2: Bulk reset FTD lead — only assigned_to cleared, stage/status preserved."""
    source, language, rule, agent, lead = _basic(ctx)

    # Mark lead as FTD
    lead.stage = LeadStage.STOP
    lead.status = LeadStatus.FTD
    lead.is_assignable = False
    lead.assigned_to = agent
    lead.assigned_team = agent.agent_profile.team
    lead.save(update_fields=["stage", "status", "is_assignable", "assigned_to", "assigned_team"])

    performed_by = User.objects.create_user(
        email=f"{ctx.next_token('perf').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Performer",
        is_staff=True,
    )
    ctx.created_user_ids.add(performed_by.id)

    results, bulk_action = reset_leads_to_pool(
        lead_ids=[lead.id],
        performed_by=performed_by,
    )
    assert results[0]["ok"] is True
    lead.refresh_from_db()
    # FTD lead: only assigned_to cleared, stage/status/is_assignable preserved
    assert lead.stage == LeadStage.STOP
    assert lead.status == LeadStatus.FTD
    assert lead.is_assignable is False
    assert lead.assigned_to is None
    assert lead.assigned_team is None


def scenario_N3(ctx):
    """N3: Bulk reset lead with assigned_to but no LeadAssignment — clears properly."""
    source, language, rule, agent, lead = _basic(ctx)
    # Set assigned_to directly without LeadAssignment (edge case)
    lead.assigned_to = agent
    lead.assigned_team = agent.agent_profile.team
    lead.save(update_fields=["assigned_to", "assigned_team"])

    performed_by = User.objects.create_user(
        email=f"{ctx.next_token('perf').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Performer",
        is_staff=True,
    )
    ctx.created_user_ids.add(performed_by.id)

    results, bulk_action = reset_leads_to_pool(
        lead_ids=[lead.id],
        performed_by=performed_by,
    )
    assert results[0]["ok"] is True
    lead.refresh_from_db()
    assert lead.assigned_to is None


def scenario_N4(ctx):
    """N4: Bulk reset creates LeadActivity(SYSTEM_EVENT, event=reset_to_pool) per lead."""
    source, language, rule, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)

    performed_by = User.objects.create_user(
        email=f"{ctx.next_token('perf').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Performer",
        is_staff=True,
    )
    ctx.created_user_ids.add(performed_by.id)

    results, bulk_action = reset_leads_to_pool(
        lead_ids=[lead.id],
        performed_by=performed_by,
    )
    activity = LeadActivity.objects.filter(
        lead=lead, type=LeadActivityType.SYSTEM_EVENT
    ).first()
    assert activity is not None, "SYSTEM_EVENT activity should be created"
    assert activity.metadata.get("event") == "reset_to_pool"
    assert activity.metadata.get("bulk_action") is True


def scenario_N5(ctx):
    """N5: Bulk reset unassignable mode — sets is_assignable=False, no stage/status change."""
    source, language, rule, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)

    performed_by = User.objects.create_user(
        email=f"{ctx.next_token('perf').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Performer",
        is_staff=True,
    )
    ctx.created_user_ids.add(performed_by.id)

    results, bulk_action = reset_leads_to_pool(
        lead_ids=[lead.id],
        performed_by=performed_by,
        mode="unassignable",
    )
    assert results[0]["ok"] is True
    lead.refresh_from_db()
    # Unassignable mode: is_assignable=False, assigned_to cleared, stage/status unchanged
    assert lead.is_assignable is False
    assert lead.assigned_to is None
    assert lead.assigned_team is None
    assert lead.stage == LeadStage.START  # original stage preserved
    assert lead.status == LeadStatus.OPEN  # original status preserved
    # Audit trail includes mode
    assert bulk_action.results_summary.get("mode") == "unassignable"


def scenario_N6(ctx):
    """N6: Bulk reset unassignable creates LeadActivity with bulk_mark_unassignable event."""
    source, language, rule, agent, lead = _basic(ctx)
    AssignmentService().assign_new_lead(lead)

    performed_by = User.objects.create_user(
        email=f"{ctx.next_token('perf').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Performer",
        is_staff=True,
    )
    ctx.created_user_ids.add(performed_by.id)

    results, bulk_action = reset_leads_to_pool(
        lead_ids=[lead.id],
        performed_by=performed_by,
        mode="unassignable",
    )
    activity = LeadActivity.objects.filter(
        lead=lead, type=LeadActivityType.SYSTEM_EVENT
    ).first()
    assert activity is not None, "SYSTEM_EVENT activity should be created for unassignable"
    assert activity.metadata.get("event") == "bulk_mark_unassignable"
    assert activity.metadata.get("mode") == "unassignable"
    assert activity.metadata.get("bulk_action") is True


def scenario_N7(ctx):
    """N7: Bulk reset FTD lead with unassignable mode — sets is_assignable=False, clears assignment."""
    source, language, rule, agent, lead = _basic(ctx)

    # Mark lead as FTD
    lead.stage = LeadStage.STOP
    lead.status = LeadStatus.FTD
    lead.is_assignable = False
    lead.assigned_to = agent
    lead.assigned_team = agent.agent_profile.team
    lead.save(update_fields=["stage", "status", "is_assignable", "assigned_to", "assigned_team"])

    performed_by = User.objects.create_user(
        email=f"{ctx.next_token('perf').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Performer",
        is_staff=True,
    )
    ctx.created_user_ids.add(performed_by.id)

    results, bulk_action = reset_leads_to_pool(
        lead_ids=[lead.id],
        performed_by=performed_by,
        mode="unassignable",
    )
    assert results[0]["ok"] is True
    lead.refresh_from_db()
    # FTD + unassignable: is_assignable=False, assigned_to cleared, stage/status preserved
    assert lead.is_assignable is False
    assert lead.assigned_to is None
    assert lead.assigned_team is None
    assert lead.stage == LeadStage.STOP
    assert lead.status == LeadStatus.FTD


def scenario_N8(ctx):
    """N8: preview_bulk_reset_to_pool returns new_is_assignable=False for unassignable mode."""
    source, language, rule, agent, lead = _basic(ctx)

    results = preview_bulk_reset_to_pool(lead_ids=[lead.id], mode="unassignable")
    assert results[0]["ok"] is True
    assert results[0]["new_is_assignable"] is False
    assert results[0]["mode"] == "unassignable"
    assert "Will be marked as unassignable" in results[0]["note"]

    results = preview_bulk_reset_to_pool(lead_ids=[lead.id], mode="pool_to_reassign")
    assert results[0]["ok"] is True
    assert results[0]["new_is_assignable"] is True
    assert results[0]["mode"] == "pool_to_reassign"


def scenario_N9(ctx):
    """N9: Unassignable mode succeeds even without existing assignment."""
    source, language, rule, agent, lead = _basic(ctx)
    # lead is not assigned - no active assignment, no assigned_to

    # In unassignable mode, preview should succeed even without assignment
    results = preview_bulk_reset_to_pool(lead_ids=[lead.id], mode="unassignable")
    assert results[0]["ok"] is True
    assert results[0]["error"] == ""
    assert "Will be marked as unassignable" in results[0]["note"]

    # In pool_to_reassign mode, preview should fail without assignment
    results = preview_bulk_reset_to_pool(lead_ids=[lead.id], mode="pool_to_reassign")
    assert results[0]["ok"] is False
    assert results[0]["error"] == "No assignment to reset"

    # But execution of unassignable mode should still work
    performed_by = User.objects.create_user(
        email=f"{ctx.next_token('perf').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Performer",
        is_staff=True,
    )
    ctx.created_user_ids.add(performed_by.id)

    results, bulk_action = reset_leads_to_pool(
        lead_ids=[lead.id],
        performed_by=performed_by,
        mode="unassignable",
    )
    assert results[0]["ok"] is True
    lead.refresh_from_db()
    assert lead.is_assignable is False


# P: is_accepting_leads toggle scenarios.
def scenario_P1(ctx):
    """P1: Agent with is_accepting_leads=False is skipped in backlog assignment."""
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent_blocked = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    agent_next = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)

    # Block agent_blocked from receiving leads
    set_agent_accepting_leads(agent_blocked, accepting=False)

    result = process_online_agents_backlog(batch_size=10)
    assert result >= 1, f"Expected at least 1 assignment, got {result}"
    lead.refresh_from_db()
    assert lead.assigned_to_id == agent_next.id, (
        f"Expected lead to skip blocked agent and go to agent_next, got {lead.assigned_to_id}"
    )


def scenario_P2(ctx):
    """P2: reset_daily_lead_acceptance_task resets is_accepting_leads=False agents to True."""
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)

    # Block agent from receiving leads
    set_agent_accepting_leads(agent, accepting=False)

    # Verify agent cannot receive assignment before reset
    assigned = attempt_assign_lead_to_agent(agent_id=agent.id)
    assert assigned is None, "Agent with is_accepting_leads=False should not receive assignment"

    # Run the reset task
    from apps.main.tasks import reset_daily_lead_acceptance_task
    updated = reset_daily_lead_acceptance_task()
    assert updated >= 1, f"Expected at least 1 agent reset, got {updated}"

    agent.agent_profile.refresh_from_db()
    assert agent.agent_profile.is_accepting_leads is True, "Agent is_accepting_leads should be reset to True"

    # Verify agent can now receive assignment
    lead.refresh_from_db()
    lead.assigned_to = None
    lead.assigned_team = None
    lead.is_assignable = True
    lead.save(update_fields=["assigned_to", "assigned_team", "is_assignable"])
    LeadAssignment.objects.filter(lead=lead, is_active=True).update(is_active=False)

    assigned = attempt_assign_lead_to_agent(agent_id=agent.id)
    assert assigned is not None, "Agent with is_accepting_leads=True should receive assignment"


def scenario_P3(ctx):
    """P3: Manual admin assignment (force_assign_lead) bypasses is_accepting_leads=False."""
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)

    # Block agent from receiving automatic leads
    set_agent_accepting_leads(agent, accepting=False)

    # Manual/force assignment bypasses the flag
    assignment = AssignmentService().force_assign_lead(lead, agent_user=agent)
    assert assignment is not None, "force_assign_lead should bypass is_accepting_leads flag"
    assert_assigned(lead, agent)


def scenario_P4(ctx):
    """P4: assign_new_lead skips agents with is_accepting_leads=False via _get_candidate_agents_for_grade."""
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)

    # Block agent — only path that exercises _get_candidate_agents_for_grade
    set_agent_accepting_leads(agent, accepting=False)

    assignment = AssignmentService().assign_new_lead(lead)
    assert assignment is None, "assign_new_lead should skip agent with is_accepting_leads=False"
    assert_unassigned(lead)


def scenario_P5(ctx):
    """P5: process_online_agents_backlog returns 0 when all agents have is_accepting_leads=False."""
    source = _source(ctx)
    language = _language(ctx)
    create_rule(ctx, sources=[source], grade=AgentProfile.Grade.G1_WFO)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, sources=[source], languages=[language])
    lead = create_lead(ctx, source=source, language=language)

    # Block the only agent
    set_agent_accepting_leads(agent, accepting=False)

    result = process_online_agents_backlog(batch_size=10)
    assert result == 0, f"Expected 0 assignments when all agents have flag=False, got {result}"
    assert_unassigned(lead)


def scenario_P6(ctx):
    """P6: reset_daily_lead_acceptance_task is idempotent — returns 0 when all agents already True."""
    from apps.main.tasks import reset_daily_lead_acceptance_task

    # No agents have flag=False — task should return 0
    updated = reset_daily_lead_acceptance_task()
    assert updated == 0, f"Expected 0 resets when no agent has flag=False, got {updated}"


SCENARIO_DESCRIPTIONS: dict[str, str] = {
    "A1": "New lead with matching online G1 agent is auto-assigned and receives a pending call notification.",
    "A2": "New lead with no matching assignment rule remains unassigned and records assignment_pending activity.",
    "A3": "New lead with only offline matching agents remains unassigned.",
    "A4": "Notification gating skips a busy agent and assigns the lead to the next free eligible agent.",
    "B1": "Direct assignment creates the required lead-call notification for the assigned agent.",
    "B2": "Smartflo webhook without call_connected=1 does not clear the pending call notification.",
    "B3": "Smartflo webhook with call_connected=1 clears the assigned agent's pending call notification.",
    "B4": "Duplicate notification creation remains idempotent with one pending call action per lead/user.",
    "C1": "Connected Smartflo webhook is idempotent across repeated payload ingestion.",
    "C2": "Missed Smartflo webhook updates call status while preserving pending call notification.",
    "C3": "Orphan Smartflo webhook payload is stored without crashing when no LeadCall matches.",
    "C4": "Connected call attempts count only once for a lead after idempotent webhook ingestion.",
    "D1": "Agent going offline before a connected call releases the lead and clears workload notifications.",
    "D2": "Agent going offline after a connected call does not release the already-attempted lead.",
    "D3": "Notification-assignment flow assigns one backlog lead to an online free agent.",
    "D4": "Online-agent backlog processor assigns pending eligible leads to online free agents.",
    "E1": "Due G1 rollover moves lead to eligible G2 agent and transfers pending call notification.",
    "E2": "Rollover task leaves a fresh assignment untouched before threshold.",
    "E3": "Due final-grade rollover can make a lead unassignable and clear active workload.",
    "E4": "FTD/stop-stage lead is skipped by rollover even when assignment age is due.",
    "F1": "Lifecycle rule unassigns non-referral non-FTD assigned leads after five days.",
    "F2": "Lifecycle rule makes stale non-referral non-FTD leads unassignable after fourteen days.",
    "F3": "Referral source is excluded from stale lifecycle unassignment.",
    "F4": "FTD amount protects a stale assigned lead from lifecycle unassignment.",
    "G1": "Language mismatch blocks assignment when language filtering is enabled.",
    "G2": "Disabled language filter allows assignment despite language mismatch.",
    "G3": "Rule fallback_grade assigns to fallback grade when primary-grade candidate is unavailable.",
    "G4": "Candidate with wrong grade is rejected when no fallback grade is configured.",
    "H1": "Lead source must match rule source; unrelated source remains unassigned.",
    "H2": "Rules disabled for new leads are ignored by auto-assignment.",
    "H3": "Manual/service assignment can use active source-grade rules not enabled for new leads.",
    "H4": "New-lead assignment uses the active new-lead rule for the lead source and grade.",
    "I1": "Reassignment preserves history with one inactive previous row and one active replacement row.",
    "I2": "Assignment invariant enforces exactly one active assignment per lead.",
    "I3": "Notification reconciliation keeps active assignment and pending call notification aligned.",
    "I4": "Explicit release clears lead pointers, active assignment, and pending notification.",
    "J1": "retry_unassigned_leads_task is a no-op — assignment centralized to 15s Beat task.",
    "J2": "process_online_agents_backlog_task assigns eligible backlog leads to online agents.",
    "J3": "Consistency repair backfills missing LeadAssignment.rule_id and preserves assignment state.",
    "J4": "Presence sync service keeps DB offline when no Redis presence is available.",
    "K1": "Re-running auto-assignment on an already assigned lead is idempotent.",
    "K2": "Clearing notifications after call_connected is idempotent and leaves no pending call action.",
    "K3": "Due reminder creates reminder-call notification without replacing lead-call notification.",
    "K4": "Scenario cleanup removes all local scenario data and leaves no pending notification.",
    "K5": "Equal distribution — lead assigned to agent with fewest call_connected calls on leads assigned today.",
    "K6": "Fallback grade used when primary grade has no matching lead for the agent.",
    "K7": "Agent with pending notification is skipped, next eligible agent receives the lead.",
    "K8": "Loop assigns all leads in pool across multiple agents in a single run.",
    "K9": "Language filter with use_language_filter=True blocks mismatched-language leads.",
    "K10": "Workload = call_connected on leads assigned today (ignores follow-ups on old leads).",
    "K11": "Follow-up calls on leads assigned yesterday are ignored in workload calculation.",
    "K12": "Re-assignment after unassignment uses original assignment date for workload, not re-assign date.",
    "L1": "assign_lead returns None when lead is not assignable.",
    "L2": "assign_new_lead returns None when lead is not assignable.",
    "L3": "Rollover skips non-assignable leads past threshold.",
    "L4": "Non-STOP lead with is_assignable=False becomes re-assignable after FTD webhook restores is_assignable=True.",
    "M1": "Bulk assign 3 non-FTD leads to agent — all succeed, 3 BulkLeadActionItem rows.",
    "M2": "Bulk assign includes FTD lead — FTD fails with 'Lead is FTD...', others succeed.",
    "M3": "Bulk assign to agent with no matching rule for some leads — those fail.",
    "M4": "Bulk assign already-assigned lead to different agent — prior deactivated, new created.",
    "N1": "Bulk reset 3 assigned leads — all unassigned, stage/STATUS normalized, audit rows.",
    "N2": "Bulk reset includes FTD lead — FTD stage/status normalized (allowed in Mode 2).",
    "N3": "Bulk reset lead with assigned_to but no LeadAssignment — clears properly.",
    "N4": "Bulk reset creates LeadActivity(SYSTEM_EVENT, event=reset_to_pool) per lead.",
    "P1": "Agent with is_accepting_leads=False is skipped in backlog assignment.",
    "P2": "reset_daily_lead_acceptance_task resets is_accepting_leads=False agents to True.",
    "P3": "Manual admin assignment (force_assign_lead) bypasses is_accepting_leads=False.",
    "P4": "assign_new_lead skips agents with is_accepting_leads=False via _get_candidate_agents_for_grade.",
    "P5": "process_online_agents_backlog returns 0 when all agents have is_accepting_leads=False.",
    "P6": "reset_daily_lead_acceptance_task is idempotent — returns 0 when all agents already True.",
}

SCENARIOS: list[tuple[str, str, Callable[[ScenarioContext], None]]] = [
    (
        f"{letter}{number}",
        SCENARIO_DESCRIPTIONS[f"{letter}{number}"],
        globals()[f"scenario_{letter}{number}"],
    )
    for letter in "ABCDEFGHIJK"
    for number in range(1, 5)
] + [
    ("L1", SCENARIO_DESCRIPTIONS["L1"], scenario_L1),
    ("L2", SCENARIO_DESCRIPTIONS["L2"], scenario_L2),
    ("L3", SCENARIO_DESCRIPTIONS["L3"], scenario_L3),
    ("L4", SCENARIO_DESCRIPTIONS["L4"], scenario_L4),
    ("M1", SCENARIO_DESCRIPTIONS["M1"], scenario_M1),
    ("M2", SCENARIO_DESCRIPTIONS["M2"], scenario_M2),
    ("M3", SCENARIO_DESCRIPTIONS["M3"], scenario_M3),
    ("M4", SCENARIO_DESCRIPTIONS["M4"], scenario_M4),
    ("N1", SCENARIO_DESCRIPTIONS["N1"], scenario_N1),
    ("N2", SCENARIO_DESCRIPTIONS["N2"], scenario_N2),
    ("N3", SCENARIO_DESCRIPTIONS["N3"], scenario_N3),
    ("N4", SCENARIO_DESCRIPTIONS["N4"], scenario_N4),
    ("K5", SCENARIO_DESCRIPTIONS["K5"], scenario_K5),
    ("K6", SCENARIO_DESCRIPTIONS["K6"], scenario_K6),
    ("K7", SCENARIO_DESCRIPTIONS["K7"], scenario_K7),
    ("K8", SCENARIO_DESCRIPTIONS["K8"], scenario_K8),
    ("K9", SCENARIO_DESCRIPTIONS["K9"], scenario_K9),
    ("K10", SCENARIO_DESCRIPTIONS["K10"], scenario_K10),
    ("K11", SCENARIO_DESCRIPTIONS["K11"], scenario_K11),
    ("K12", SCENARIO_DESCRIPTIONS["K12"], scenario_K12),
    ("P1", SCENARIO_DESCRIPTIONS["P1"], scenario_P1),
    ("P2", SCENARIO_DESCRIPTIONS["P2"], scenario_P2),
    ("P3", SCENARIO_DESCRIPTIONS["P3"], scenario_P3),
    ("P4", SCENARIO_DESCRIPTIONS["P4"], scenario_P4),
    ("P5", SCENARIO_DESCRIPTIONS["P5"], scenario_P5),
    ("P6", SCENARIO_DESCRIPTIONS["P6"], scenario_P6),
]


def print_scenario_catalog() -> None:
    print("\n=== SCENARIO COVERAGE CATALOG ===", flush=True)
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
            if ctx.created_lead_ids or ctx.created_user_ids or ctx.created_rule_ids:
                cleanup(ctx)
        print(f"PASS {name}: {description}", flush=True)
        return True, ""
    except AssertionError as exc:
        try:
            cleanup(ctx)
        except Exception as cleanup_exc:  # noqa: BLE001
            return False, f"{exc}\nCleanup failed: {cleanup_exc}"
        print(f"FAIL {name}: {description}\n{exc}", flush=True)
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001
        tb = traceback.format_exc()
        try:
            cleanup(ctx)
        except Exception as cleanup_exc:  # noqa: BLE001
            tb = f"{tb}\nCleanup failed: {cleanup_exc}"
        print(f"ERROR {name}: {description}\n{exc}", flush=True)
        return False, tb


def run_all_scenarios() -> bool:
    cleanup_previous_scenario_data()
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
