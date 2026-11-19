"""E2E functional tests for FTD report scenarios.

Run directly:
    python apps/reports/tests/test_ftd_report.py

Or via Django test:
    python manage.py test apps.reports.tests.test_ftd_report

Or via docker:
    docker compose exec -T web python manage.py run_ftd_report_scenarios
"""
from __future__ import annotations

import os
import sys
import traceback
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Callable

if __name__ == "__main__":
    repo_root = Path(__file__).resolve().parents[4]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django

    django.setup()

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import transaction
from django.test.utils import override_settings
from django.utils import timezone

from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Team
from apps.leads.models import Lead, LeadAssignment, LeadCall, LeadCallWebhook, LeadReminder
from apps.leads.constants import LeadStage, LeadStatus
from apps.notifications.models import Notification

User = get_user_model()
RUN_PREFIX = "SCENARIO_RPT_FTD"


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


def _ensure_role_users(ctx: ScenarioContext) -> tuple[User, User]:
    manager = User.objects.create_user(
        email=f"{ctx.next_token('manager').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Manager",
        is_staff=True,
    )
    manager.groups.add(_group("Manager"))
    ctx.created_user_ids.add(manager.id)

    leader = User.objects.create_user(
        email=f"{ctx.next_token('leader').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Leader",
        is_staff=True,
    )
    leader.groups.add(_group("Team Leader"))
    ctx.created_user_ids.add(leader.id)
    return manager, leader


def _source(ctx: ScenarioContext, name: str = "web") -> AgentSource:
    source = AgentSource.objects.create(name=ctx.next_token(name)[:64])
    ctx.created_source_ids.add(source.id)
    return source


def _language(ctx: ScenarioContext, name: str = "english") -> AgentLanguage:
    language = AgentLanguage.objects.create(name=ctx.next_token(name)[:64])
    ctx.created_language_ids.add(language.id)
    return language


def _team(ctx: ScenarioContext, manager: User | None = None) -> Team:
    if manager is None:
        manager, _ = _ensure_role_users(ctx)
    team = Team.objects.create(name=ctx.next_token("team")[:150], manager=manager)
    ctx.created_team_ids.add(team.id)
    return team


def create_agent(
    ctx: ScenarioContext,
    *,
    grade: str = AgentProfile.Grade.G1_WFO,
    languages: list[AgentLanguage] | None = None,
    is_online: bool = True,
    team: Team | None = None,
    agent_group: bool = True,
) -> User:
    team = team or _team(ctx)
    user = User.objects.create_user(
        email=f"{ctx.next_token('agent').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Agent {ctx.counter}",
        is_staff=True,
    )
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
        profile.languages.set(languages)
    return user


def create_lead(
    ctx: ScenarioContext,
    *,
    source: AgentSource | None = None,
    language: AgentLanguage | None = None,
    stage: str = LeadStage.PROGRESS,
    ftd_amount: Decimal | float | None = None,
    ftd_date: date | datetime | None = None,
    assigned_to: User | None = None,
    assigned_team: Team | None = None,
    assignment_rule=None,
    assigned_at: datetime | None = None,
) -> Lead:
    mobile = f"8{len(ctx.created_lead_ids) + ctx.counter + 1:09d}"[-10:]
    lead = Lead.objects.create(
        name=ctx.next_token("lead")[:255],
        mobile=mobile,
        source=source,
        language=language,
        stage=stage,
        status=LeadStatus.OPEN,
        ftd_amount=Decimal(str(ftd_amount)) if ftd_amount is not None else None,
        ftd_date=ftd_date,
        assigned_to=assigned_to,
        assigned_team=assigned_team,
    )
    ctx.created_lead_ids.add(lead.id)

    if assigned_to is not None:
        assignment = LeadAssignment.objects.create(
            lead=lead,
            agent=assigned_to,
            rule=assignment_rule,
            is_active=True,
        )
        ctx.created_assignment_ids.add(assignment.id)
        if assigned_at is not None:
            LeadAssignment.objects.filter(id=assignment.id).update(assigned_at=assigned_at)

    return lead


def create_lead_call(
    ctx: ScenarioContext,
    *,
    lead: Lead,
    agent: User,
    call_connected: bool = True,
    outbound_sec: int = 30,
) -> LeadCall:
    call = LeadCall.objects.create(
        lead=lead,
        agent=agent,
        ref_id=ctx.next_token("ref"),
        status=LeadCall.Status.ANSWERED if call_connected else LeadCall.Status.MISSED,
        call_connected=call_connected,
        outbound_sec=outbound_sec,
    )
    ctx.created_call_ids.add(call.id)
    return call


def utc_today_bounds():
    tz = timezone.get_current_timezone()
    today = timezone.localdate()
    today_dt = timezone.make_aware(datetime.combine(today, time.min), tz)
    start = timezone.make_aware(datetime.combine(today, time.min), tz)
    end = timezone.make_aware(datetime.combine(today, time.max), tz)
    return start, end, today, today_dt


def get_agent_summary_values(user: User) -> dict:
    """Get agent summary report values for a user."""
    from apps.reports.services.agent_summary import report_queryset

    qs = report_queryset(user)
    row = qs.filter(id=user.id).first()
    if not row:
        return {}
    return {
        "todays_total_ftd": row.todays_total_ftd or 0,
        "todays_total_ftd_amount": float(row.todays_total_ftd_amount or 0),
        "ftd_from_todays_assigned": row.ftd_from_todays_assigned or 0,
        "ftd_amount_from_todays_assigned": float(row.ftd_amount_from_todays_assigned or 0),
        "todays_lead_assigned": row.todays_lead_assigned or 0,
        "total_calls": row.total_calls or 0,
    }


def get_visible_agent_ids(request_user: User) -> list[int]:
    """Get visible agent IDs for a request user."""
    from apps.reports.services.agent_summary import visible_agents_queryset

    return list(visible_agents_queryset(request_user).values_list("id", flat=True))


# ============================================================================
# FTD SCENARIOS
# ============================================================================

def rpt_ftd_01(ctx: ScenarioContext):
    """RPT_FTD_01: Agent with 1 FTD lead today - todays_total_ftd_amount equals lead ftd_amount."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team)

    start, end, today, today_dt = utc_today_bounds()
    assigned_at = start + timedelta(hours=1)

    lead = create_lead(
        ctx,
        source=source,
        language=language,
        stage=LeadStage.STOP,
        ftd_amount=Decimal("150.00"),
        ftd_date=today_dt,
        assigned_to=agent,
        assigned_team=team,
        assigned_at=assigned_at,
    )

    values = get_agent_summary_values(agent)
    assert values["todays_total_ftd_amount"] == 150.0, \
        f"Expected todays_total_ftd_amount=150.0, got {values['todays_total_ftd_amount']}"
    assert values["todays_total_ftd"] == 1, \
        f"Expected todays_total_ftd=1, got {values['todays_total_ftd']}"


def rpt_ftd_02(ctx: ScenarioContext):
    """RPT_FTD_02: Reassigned lead exclusion - Inactive assignment should NOT count in FTD metrics."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent_a = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team)
    agent_b = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team)

    start, end, today, today_dt = utc_today_bounds()

    # Agent A gets assigned first, then reassigned to Agent B
    lead = Lead.objects.create(
        name=ctx.next_token("lead")[:255],
        mobile=f"8{len(ctx.created_lead_ids) + ctx.counter + 1:09d}"[-10:],
        source=source,
        language=language,
        stage=LeadStage.STOP,
        status=LeadStatus.OPEN,
        ftd_amount=Decimal("200.00"),
        ftd_date=today_dt,
        assigned_to=agent_b,
        assigned_team=team,
    )
    ctx.created_lead_ids.add(lead.id)

    # Create inactive assignment for agent A (yesterday)
    assignment_a = LeadAssignment.objects.create(
        lead=lead,
        agent=agent_a,
        is_active=False,
        assigned_at=timezone.now() - timedelta(days=1),
        unassigned_at=timezone.now() - timedelta(hours=2),
    )
    ctx.created_assignment_ids.add(assignment_a.id)

    # Create active assignment for agent B (today)
    assignment_b = LeadAssignment.objects.create(
        lead=lead,
        agent=agent_b,
        is_active=True,
        assigned_at=start + timedelta(hours=1),
    )
    ctx.created_assignment_ids.add(assignment_b.id)

    # Agent A should NOT see this FTD (inactive assignment)
    values_a = get_agent_summary_values(agent_a)
    assert values_a["todays_total_ftd_amount"] == 0.0, \
        f"Agent A should NOT see FTD from inactive assignment, got {values_a['todays_total_ftd_amount']}"

    # Agent B should see this FTD (active assignment)
    values_b = get_agent_summary_values(agent_b)
    assert values_b["todays_total_ftd_amount"] == 200.0, \
        f"Agent B should see FTD from active assignment, got {values_b['todays_total_ftd_amount']}"


def rpt_ftd_03(ctx: ScenarioContext):
    """RPT_FTD_03: Cartesian product fix - Multiple call rows should NOT inflate SUM."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team)

    start, end, today, today_dt = utc_today_bounds()
    assigned_at = start + timedelta(hours=1)

    # Lead with FTD
    lead = create_lead(
        ctx,
        source=source,
        language=language,
        stage=LeadStage.STOP,
        ftd_amount=Decimal("100.00"),
        ftd_date=today_dt,
        assigned_to=agent,
        assigned_team=team,
        assigned_at=assigned_at,
    )

    # Create multiple call records for the same lead
    create_lead_call(ctx, lead=lead, agent=agent, call_connected=True, outbound_sec=30)
    create_lead_call(ctx, lead=lead, agent=agent, call_connected=True, outbound_sec=45)
    create_lead_call(ctx, lead=lead, agent=agent, call_connected=True, outbound_sec=20)

    values = get_agent_summary_values(agent)
    # Should NOT be inflated by multiple calls - should be 100.00 not 300.00
    assert values["todays_total_ftd_amount"] == 100.0, \
        f"Expected todays_total_ftd_amount=100.0 (no cartesian inflation), got {values['todays_total_ftd_amount']}"


def rpt_ftd_04(ctx: ScenarioContext):
    """RPT_FTD_04: FTD amount matches assigned_leads - todays_total_ftd_amount equals actual assigned FTD leads."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team)

    start, end, today, today_dt = utc_today_bounds()
    assigned_at = start + timedelta(hours=1)

    # Create 3 FTD leads assigned today
    lead1 = create_lead(
        ctx, source=source, language=language, stage=LeadStage.STOP,
        ftd_amount=Decimal("50.00"), ftd_date=today_dt,
        assigned_to=agent, assigned_team=team, assigned_at=assigned_at,
    )
    lead2 = create_lead(
        ctx, source=source, language=language, stage=LeadStage.STOP,
        ftd_amount=Decimal("75.00"), ftd_date=today_dt,
        assigned_to=agent, assigned_team=team, assigned_at=assigned_at + timedelta(hours=1),
    )
    lead3 = create_lead(
        ctx, source=source, language=language, stage=LeadStage.STOP,
        ftd_amount=Decimal("125.00"), ftd_date=today_dt,
        assigned_to=agent, assigned_team=team, assigned_at=assigned_at + timedelta(hours=2),
    )

    values = get_agent_summary_values(agent)
    # Total should be 50 + 75 + 125 = 250
    assert values["todays_total_ftd_amount"] == 250.0, \
        f"Expected todays_total_ftd_amount=250.0, got {values['todays_total_ftd_amount']}"
    assert values["todays_total_ftd"] == 3, \
        f"Expected todays_total_ftd=3, got {values['todays_total_ftd']}"


def rpt_ftd_05(ctx: ScenarioContext):
    """RPT_FTD_05: Active assignment only - ftd_amount_from_todays_assigned counts only active assignments."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team)

    start, end, today, today_dt = utc_today_bounds()
    assigned_at = start + timedelta(hours=1)

    # Create lead with active assignment
    lead = create_lead(
        ctx, source=source, language=language, stage=LeadStage.STOP,
        ftd_amount=Decimal("300.00"), ftd_date=today_dt,
        assigned_to=agent, assigned_team=team, assigned_at=assigned_at,
    )

    # Manually deactivate the assignment
    LeadAssignment.objects.filter(lead=lead, agent=agent, is_active=True).update(
        is_active=False, unassigned_at=timezone.now()
    )

    values = get_agent_summary_values(agent)
    # ftd_amount_from_todays_assigned should be 0 because assignment is inactive
    assert values["ftd_amount_from_todays_assigned"] == 0.0, \
        f"Expected ftd_amount_from_todays_assigned=0.0 (inactive assignment), got {values['ftd_amount_from_todays_assigned']}"
    # But todays_total_ftd_amount uses assigned_leads so it may still count
    # This test checks that the distinction between active/inactive is respected


def rpt_ftd_06(ctx: ScenarioContext):
    """RPT_FTD_06: Zero FTD leads - Agent with no FTD leads should see all zeros."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team)

    start, end, today, today_dt = utc_today_bounds()
    assigned_at = start + timedelta(hours=1)

    # Create non-FTD leads only
    create_lead(
        ctx, source=source, language=language, stage=LeadStage.PROGRESS,
        ftd_amount=None, ftd_date=None,
        assigned_to=agent, assigned_team=team, assigned_at=assigned_at,
    )
    create_lead(
        ctx, source=source, language=language, stage=LeadStage.PROGRESS,
        ftd_amount=None, ftd_date=None,
        assigned_to=agent, assigned_team=team, assigned_at=assigned_at + timedelta(hours=1),
    )

    values = get_agent_summary_values(agent)
    assert values["todays_total_ftd_amount"] == 0.0, \
        f"Expected todays_total_ftd_amount=0.0, got {values['todays_total_ftd_amount']}"
    assert values["todays_total_ftd"] == 0, \
        f"Expected todays_total_ftd=0, got {values['todays_total_ftd']}"
    assert values["ftd_from_todays_assigned"] == 0, \
        f"Expected ftd_from_todays_assigned=0, got {values['ftd_from_todays_assigned']}"
    assert values["ftd_amount_from_todays_assigned"] == 0.0, \
        f"Expected ftd_amount_from_todays_assigned=0.0, got {values['ftd_amount_from_todays_assigned']}"


def rpt_ftd_07(ctx: ScenarioContext):
    """RPT_FTD_07: Multi-agent FTD isolation - Each agent sees only own FTD leads."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent_a = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team)
    agent_b = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team)

    start, end, today, today_dt = utc_today_bounds()
    assigned_at = start + timedelta(hours=1)

    # Agent A gets FTD leads
    create_lead(
        ctx, source=source, language=language, stage=LeadStage.STOP,
        ftd_amount=Decimal("100.00"), ftd_date=today_dt,
        assigned_to=agent_a, assigned_team=team, assigned_at=assigned_at,
    )
    create_lead(
        ctx, source=source, language=language, stage=LeadStage.STOP,
        ftd_amount=Decimal("200.00"), ftd_date=today_dt,
        assigned_to=agent_a, assigned_team=team, assigned_at=assigned_at + timedelta(hours=1),
    )

    # Agent B gets different FTD leads
    create_lead(
        ctx, source=source, language=language, stage=LeadStage.STOP,
        ftd_amount=Decimal("50.00"), ftd_date=today_dt,
        assigned_to=agent_b, assigned_team=team, assigned_at=assigned_at,
    )

    values_a = get_agent_summary_values(agent_a)
    values_b = get_agent_summary_values(agent_b)

    assert values_a["todays_total_ftd_amount"] == 300.0, \
        f"Agent A should see 300.0, got {values_a['todays_total_ftd_amount']}"
    assert values_a["todays_total_ftd"] == 2, \
        f"Agent A should see 2 FTD leads, got {values_a['todays_total_ftd']}"

    assert values_b["todays_total_ftd_amount"] == 50.0, \
        f"Agent B should see 50.0, got {values_b['todays_total_ftd_amount']}"
    assert values_b["todays_total_ftd"] == 1, \
        f"Agent B should see 1 FTD lead, got {values_b['todays_total_ftd']}"


# ============================================================================
# VISIBILITY SCENARIOS
# ============================================================================

def rpt_vis_01(ctx: ScenarioContext):
    """RPT_VIS_01: Agent scope: self only - Agent should see only themselves."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team)

    # Create other agents on the same team
    agent2 = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team)
    agent3 = create_agent(ctx, grade=AgentProfile.Grade.G2, languages=[language], team=team)

    visible_ids = get_visible_agent_ids(agent)

    assert agent.id in visible_ids, "Agent should see themselves"
    assert agent2.id not in visible_ids, "Agent should NOT see other agents"
    assert agent3.id not in visible_ids, "Agent should NOT see other agents"
    assert len(visible_ids) == 1, f"Agent should see only themselves, got {len(visible_ids)} agents"


def rpt_vis_02(ctx: ScenarioContext):
    """RPT_VIS_02: Manager scope: team agents - Manager should see all agents in their managed teams."""
    manager = User.objects.create_user(
        email=f"{ctx.next_token('manager').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Manager",
        is_staff=True,
    )
    manager.groups.add(_group("Manager"))
    ctx.created_user_ids.add(manager.id)

    # Manager has two teams
    team1 = Team.objects.create(name=ctx.next_token("team")[:150], manager=manager)
    ctx.created_team_ids.add(team1.id)
    team2 = Team.objects.create(name=ctx.next_token("team2")[:150], manager=manager)
    ctx.created_team_ids.add(team2.id)

    source = _source(ctx)
    language = _language(ctx)

    # Agents on manager's teams
    agent_on_team1 = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team1)
    agent_on_team2 = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team2)

    visible_ids = get_visible_agent_ids(manager)

    # Manager sees all agents from teams they manage
    assert agent_on_team1.id in visible_ids, "Manager should see agents on their managed team1"
    assert agent_on_team2.id in visible_ids, "Manager should see agents on their managed team2"


def rpt_vis_03(ctx: ScenarioContext):
    """RPT_VIS_03: Superuser scope: all agents - Superuser should see all agents."""
    superuser = User.objects.create_superuser(
        email=f"{ctx.next_token('superuser').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Superuser",
    )
    ctx.created_user_ids.add(superuser.id)

    source = _source(ctx)
    language = _language(ctx)

    # Create multiple agents on different teams
    team1 = _team(ctx)
    team2 = _team(ctx)

    agent1 = create_agent(ctx, grade=AgentProfile.Grade.G1_WFO, languages=[language], team=team1)
    agent2 = create_agent(ctx, grade=AgentProfile.Grade.G2, languages=[language], team=team1)
    agent3 = create_agent(ctx, grade=AgentProfile.Grade.G1_WFH, languages=[language], team=team2)

    visible_ids = get_visible_agent_ids(superuser)

    assert agent1.id in visible_ids, "Superuser should see all agents"
    assert agent2.id in visible_ids, "Superuser should see all agents"
    assert agent3.id in visible_ids, "Superuser should see all agents"


# ============================================================================
# SCENARIO CATALOG
# ============================================================================

SCENARIO_DESCRIPTIONS: dict[str, str] = {
    "RPT_FTD_01": "Agent with 1 FTD lead today - todays_total_ftd_amount should equal lead ftd_amount",
    "RPT_FTD_02": "Reassigned lead exclusion - Inactive assignment should NOT count in FTD metrics",
    "RPT_FTD_03": "Cartesian product fix - Multiple call rows should NOT inflate SUM",
    "RPT_FTD_04": "FTD amount matches assigned_leads - todays_total_ftd_amount should equal actual assigned FTD leads",
    "RPT_FTD_05": "Active assignment only - ftd_amount_from_todays_assigned counts only active assignments",
    "RPT_FTD_06": "Zero FTD leads - Agent with no FTD leads should see all zeros",
    "RPT_FTD_07": "Multi-agent FTD isolation - Each agent sees only own FTD leads",
    "RPT_VIS_01": "Agent scope: self only - Agent should see only themselves",
    "RPT_VIS_02": "Manager scope: team agents - Manager should see team agents",
    "RPT_VIS_03": "Superuser scope: all agents - Superuser should see all agents",
}

SCENARIOS: list[tuple[str, str, Callable[[ScenarioContext], None]]] = [
    ("RPT_FTD_01", SCENARIO_DESCRIPTIONS["RPT_FTD_01"], rpt_ftd_01),
    ("RPT_FTD_02", SCENARIO_DESCRIPTIONS["RPT_FTD_02"], rpt_ftd_02),
    ("RPT_FTD_03", SCENARIO_DESCRIPTIONS["RPT_FTD_03"], rpt_ftd_03),
    ("RPT_FTD_04", SCENARIO_DESCRIPTIONS["RPT_FTD_04"], rpt_ftd_04),
    ("RPT_FTD_05", SCENARIO_DESCRIPTIONS["RPT_FTD_05"], rpt_ftd_05),
    ("RPT_FTD_06", SCENARIO_DESCRIPTIONS["RPT_FTD_06"], rpt_ftd_06),
    ("RPT_FTD_07", SCENARIO_DESCRIPTIONS["RPT_FTD_07"], rpt_ftd_07),
    ("RPT_VIS_01", SCENARIO_DESCRIPTIONS["RPT_VIS_01"], rpt_vis_01),
    ("RPT_VIS_02", SCENARIO_DESCRIPTIONS["RPT_VIS_02"], rpt_vis_02),
    ("RPT_VIS_03", SCENARIO_DESCRIPTIONS["RPT_VIS_03"], rpt_vis_03),
]


def cleanup(ctx: ScenarioContext) -> None:
    """Clean up all scenario-created data."""
    lead_ids = list(ctx.created_lead_ids)
    user_ids = list(ctx.created_user_ids)
    team_ids = list(ctx.created_team_ids)
    source_ids = list(ctx.created_source_ids)
    language_ids = list(ctx.created_language_ids)
    assignment_ids = list(ctx.created_assignment_ids)
    call_ids = list(ctx.created_call_ids)

    # Clean up in reverse dependency order
    LeadCallWebhook.objects.filter(lead_call_id__in=call_ids).delete()
    LeadCall.objects.filter(id__in=call_ids).delete()
    LeadAssignment.objects.filter(id__in=assignment_ids).delete()
    LeadReminder.objects.filter(lead_id__in=lead_ids).delete()
    Notification.objects.filter(reference_id__in=lead_ids).delete()
    Lead.objects.filter(id__in=lead_ids).delete()
    AgentProfile.objects.filter(user_id__in=user_ids).delete()
    Team.objects.filter(id__in=team_ids).delete()
    User.objects.filter(id__in=user_ids).delete()
    AgentSource.objects.filter(id__in=source_ids).delete()
    AgentLanguage.objects.filter(id__in=language_ids).delete()


def print_scenario_catalog() -> None:
    print("\n=== FTD REPORT SCENARIO COVERAGE CATALOG ===", flush=True)
    for name, description, _ in SCENARIOS:
        print(f"{name}: {description}", flush=True)


def run_scenario(name: str, description: str, fn: Callable[[ScenarioContext], None]) -> tuple[bool, str]:
    print(f"\n=== {name}: {description} ===", flush=True)
    ctx = ScenarioContext(name=name)
    try:
        with override_settings(LEADS_USE_CELERY=False, INTEGRATIONS_USE_CELERY=False):
            fn(ctx)
            if ctx.created_lead_ids or ctx.created_user_ids or ctx.created_rule_ids:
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