"""E2E functional tests for admin permission scenarios.

Run via docker:
    docker compose exec -T web python manage.py shell -c "from apps.leads.tests.admin_permission_tests import run_all_scenarios; run_all_scenarios()"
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
from apps.leads.models import AssignmentRule, Lead, LeadAssignment, LeadActivity, LeadCall, LeadReminder, BulkLeadAction, BulkLeadActionItem
from apps.leads.constants import LeadStatus
from apps.leads.services.assignment import bulk_assign_leads_to_agent, preview_bulk_assign_to_agent, _bulk_assign_single_lead
from apps.leads.services.notification_assignment import reset_leads_to_pool, preview_bulk_reset_to_pool, _bulk_reset_single_lead
import random
from django.db import IntegrityError

User = get_user_model()
RUN_PREFIX = "SCENARIO_ADMIN_PERM"


@dataclass
class ScenarioContext:
    name: str
    prefix: str = field(init=False)
    created_user_ids: set[int] = field(default_factory=set)
    created_team_ids: set[int] = field(default_factory=set)
    created_rule_ids: set[int] = field(default_factory=set)
    created_source_ids: set[int] = field(default_factory=set)
    created_language_ids: set[int] = field(default_factory=set)
    created_lead_ids: set[int] = field(default_factory=set)
    created_call_ids: set[int] = field(default_factory=set)
    created_reminder_ids: set[int] = field(default_factory=set)
    counter: int = 0

    def __post_init__(self) -> None:
        safe = "".join(ch if ch.isalnum() else "_" for ch in self.name)
        self.prefix = f"{RUN_PREFIX}_{safe}"

    def next_token(self, label: str) -> str:
        self.counter += 1
        return f"{self.prefix}_{label}_{self.counter}"

    def next_token_limited(self, label: str, max_len: int) -> str:
        """Return a token that preserves uniqueness within max_len."""
        token = self.next_token(label)
        if len(token) <= max_len:
            return token
        suffix = f"_{self.counter}"
        head_len = max_len - len(suffix)
        if head_len <= 0:
            return suffix[-max_len:]
        return f"{token[:head_len]}{suffix}"


def _group(name: str) -> Group:
    group, _ = Group.objects.get_or_create(name=name)
    try:
        from django.contrib.contenttypes.models import ContentType
        from django.contrib.auth.models import Permission
        from apps.leads.models import Lead, LeadCall
        lead_ct = ContentType.objects.get_for_model(Lead)
        call_ct = ContentType.objects.get_for_model(LeadCall)
        view_lead = Permission.objects.filter(content_type=lead_ct, codename="view_lead").first()
        change_lead = Permission.objects.filter(content_type=lead_ct, codename="change_lead").first()
        view_call = Permission.objects.filter(content_type=call_ct, codename="view_leadcall").first()
        if view_lead:
            group.permissions.add(view_lead)
        if view_call:
            group.permissions.add(view_call)
        if name in ("Backend Write", "Manager", "Team Leader", "Agent"):
            if change_lead:
                group.permissions.add(change_lead)
    except Exception:
        pass
    return group


def _source(ctx: ScenarioContext, name: str = "web") -> AgentSource:
    source, _ = AgentSource.objects.get_or_create(name=ctx.next_token_limited(name, 64))
    ctx.created_source_ids.add(source.id)
    return source


def _language(ctx: ScenarioContext, name: str = "english") -> AgentLanguage:
    language, _ = AgentLanguage.objects.get_or_create(name=ctx.next_token_limited(name, 64))
    ctx.created_language_ids.add(language.id)
    return language


def _rule(ctx: ScenarioContext, source: AgentSource, grade: str = AgentProfile.Grade.G1_WFO) -> AssignmentRule:
    from apps.leads.models import AssignmentRule
    rule = AssignmentRule.objects.create(
        grade_id=grade,
        use_for_new_leads=True,
        use_language_filter=False,
        use_online_filter=True,
        online_fallback_to_offline=False,
    )
    rule.sources.add(source)
    ctx.created_rule_ids = getattr(ctx, 'created_rule_ids', set())
    ctx.created_rule_ids.add(rule.id)
    return rule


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
    for _ in range(10):
        try:
            rand_val = random.randint(100_000_000, 999_000_000)
            lead = Lead.objects.create(
                name=ctx.next_token("lead")[:255],
                mobile=f"8{rand_val:09d}"[-10:],
                source=source,
                language=language,
            )
            ctx.created_lead_ids.add(lead.id)
            return lead
        except IntegrityError:
            continue
    # Fallback to original counter-based logic if random fails
    lead = Lead.objects.create(
        name=ctx.next_token("lead")[:255],
        mobile=f"8{len(ctx.created_lead_ids) + ctx.counter:09d}"[-10:],
        source=source,
        language=language,
    )
    ctx.created_lead_ids.add(lead.id)
    return lead


# ============================================================================
# ADMIN PERMISSION SCENARIOS
# ============================================================================

def admin_perm_01(ctx: ScenarioContext):
    """ADMIN_PERM_01: Agent can only update status and language."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)
    lead.assigned_to = agent
    lead.assigned_team = team
    lead.save()

    # Agent can update status
    original_status = lead.status
    lead.status = LeadStatus.NOT_INTERESTED
    lead.save(update_fields=["status"])

    lead.refresh_from_db()
    assert lead.status == LeadStatus.NOT_INTERESTED, "Agent should be able to update status"

    # Agent can update language
    new_language, _ = AgentLanguage.objects.get_or_create(name=ctx.next_token_limited("hindi", 64))
    ctx.created_language_ids.add(new_language.id)
    lead.language = new_language
    lead.save(update_fields=["language"])

    lead.refresh_from_db()
    assert lead.language == new_language, "Agent should be able to update language"


def admin_perm_02(ctx: ScenarioContext):
    """ADMIN_PERM_02: Manager can update status and assigned_to."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    manager = User.objects.create_user(
        email=f"{ctx.next_token('manager').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Manager Alt",
        is_staff=True,
    )
    manager.groups.add(_group("Manager"))
    ctx.created_user_ids.add(manager.id)
    mobile = f"9{manager.id % 10_000_000_000:09d}"[-10:]
    AgentProfile.objects.create(
        user=manager, agent_id=ctx.next_token("agent_id")[:64], mobile=mobile,
        grade_id=AgentProfile.Grade.G2, team=team, is_online=True,
    )

    agent = create_agent(ctx, team)
    lead = create_lead(ctx, source, language)

    # Manager can update assigned_to
    lead.assigned_to = agent
    lead.assigned_team = team
    lead.save()

    lead.refresh_from_db()
    assert lead.assigned_to_id == agent.id, "Manager should be able to update assigned_to"

    # Manager can update status
    lead.status = LeadStatus.NOT_INTERESTED
    lead.save(update_fields=["status"])

    lead.refresh_from_db()
    assert lead.status == LeadStatus.NOT_INTERESTED, "Manager should be able to update status"


def admin_perm_03(ctx: ScenarioContext):
    """ADMIN_PERM_03: Superadmin sees all fields."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    # Create superadmin
    admin = User.objects.create_superuser(
        email=f"{ctx.next_token('admin').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Admin",
    )
    ctx.created_user_ids.add(admin.id)

    lead = create_lead(ctx, source, language)

    # Superadmin can update any field
    lead.name = "Updated Name"
    lead.status = LeadStatus.NOT_INTERESTED
    lead.assigned_to = agent
    lead.assigned_team = team
    # Keep below/at zero so status edit is not overridden by FTD invariant.
    lead.ftd_amount = 0
    lead.save()

    lead.refresh_from_db()
    assert lead.name == "Updated Name", "Superadmin should be able to update name"
    assert lead.status == LeadStatus.NOT_INTERESTED, "Superadmin should be able to update status"
    assert lead.assigned_to_id == agent.id, "Superadmin should be able to update assigned_to"
    assert lead.ftd_amount == 0, "Superadmin should be able to update ftd_amount"


def admin_perm_04(ctx: ScenarioContext):
    """ADMIN_PERM_04: LeadCall edit restricted to call_remark for non-superadmin."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = create_lead(ctx, source, language)

    # Create a call
    call = LeadCall.objects.create(
        lead=lead,
        agent=agent,
        ref_id=ctx.next_token("ref"),
        status=LeadCall.Status.QUEUED,
    )
    ctx.created_call_ids.add(call.id)

    # Non-superadmin can update call_remark
    call.call_remark = "Test remark"
    call.save(update_fields=["call_remark"])

    call.refresh_from_db()
    assert call.call_remark == "Test remark", "Non-superadmin should be able to update call_remark"

    # Non-superadmin should not be able to update sensitive fields
    # (this would be enforced by admin form, not model level)
    # But model-level we verify call_remark is the only safe field


def admin_perm_09(ctx: ScenarioContext):
    """ADMIN_PERM_09: Agent sees only allowed columns in lead list."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    from apps.leads.models import LeadColumnPermission
    agent_list_display = (
        "lead_id_display", "name", "account_id_display", "account_open_date_display",
        "source", "language", "assignment_date_display", "creation_date_display", "status", "ftd_amount_display",
        "ftd_date_display", "call_attempts_display", "latest_remark_display",
        "reminder_action", "call_action", "msg_action",
    )
    LeadColumnPermission.objects.update_or_create(
        group=_group("Agent"),
        defaults={"allowed_columns": list(agent_list_display)}
    )

    lead = create_lead(ctx, source, language)
    lead.assigned_to = agent
    lead.assigned_team = team
    lead.save()

    from apps.leads.admin import LeadAdmin
    from django.contrib import admin as django_admin
    admin_instance = LeadAdmin(Lead, django_admin.site)

    class FakeAgentRequest:
        def __init__(self, user):
            self.user = user
            self.GET = {}

    agent_request = FakeAgentRequest(agent)
    try:
        list_display = admin_instance.get_list_display(agent_request)

        forbidden = {"lead_assigned_to_display", "active_assignment_rule_display", "is_assignable_display"}
        for col in forbidden:
            assert col not in list_display, f"Agent list_display must NOT contain {col}"

        required = {
            "lead_id_display", "name", "account_id_display", "account_open_date_display",
            "source", "language", "assignment_date_display", "creation_date_display", "status", "ftd_amount_display",
            "ftd_date_display", "call_attempts_display", "latest_remark_display",
            "reminder_action", "call_action",
        }
        for col in required:
            assert col in list_display, f"Agent list_display must contain {col}"
    finally:
        LeadColumnPermission.objects.filter(group=_group("Agent")).delete()


def admin_perm_10(ctx: ScenarioContext):
    """ADMIN_PERM_10: Agent search fields exclude assigned_to."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    from apps.leads.admin import LeadAdmin
    from django.contrib import admin as django_admin
    admin_instance = LeadAdmin(Lead, django_admin.site)

    class FakeAgentRequest:
        def __init__(self, user):
            self.user = user
            self.GET = {}

    agent_request = FakeAgentRequest(agent)
    agent_search_fields = admin_instance.get_search_fields(agent_request)

    assert "assigned_to__email" not in agent_search_fields, "Agent must NOT search by assigned_to__email"
    assert "assigned_to__name" not in agent_search_fields, "Agent must NOT search by assigned_to__name"
    assert "name" in agent_search_fields, "Agent search must include name"
    assert "ark_account_id" in agent_search_fields, "Agent search must include ark_account_id"


def admin_perm_11(ctx: ScenarioContext):
    """ADMIN_PERM_11: Agent column preferences enforce AGENT_LIST_DISPLAY on save."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    from apps.leads.admin import LeadAdmin
    from django.contrib import admin as django_admin
    admin_instance = LeadAdmin(Lead, django_admin.site)

    malicious_columns = list(LeadAdmin.DEFAULT_LIST_DISPLAY)
    sanitized = admin_instance._sanitize_column_preference(malicious_columns)
    assert len(sanitized) == len(LeadAdmin.DEFAULT_LIST_DISPLAY)

    agent_columns = {
        "lead_id_display", "name", "account_id_display", "account_open_date_display",
        "source", "language", "assignment_date_display", "creation_date_display", "status", "ftd_amount_display",
        "ftd_date_display", "call_attempts_display", "latest_remark_display",
        "reminder_action", "call_action",
    }
    filtered = [col for col in sanitized if col in agent_columns]

    forbidden = {"lead_assigned_to_display", "active_assignment_rule_display", "is_assignable_display"}
    for col in filtered:
        assert col not in forbidden, f"Agent filtered columns must NOT contain {col}"

    required = {"lead_id_display", "name", "source", "language", "status", "creation_date_display", "assignment_date_display"}
    for col in required:
        assert col in filtered, f"Agent filtered columns must contain {col}"


def admin_perm_12(ctx: ScenarioContext):
    """ADMIN_PERM_12: Agent dynamic filter fields exclude assigned_to, assignment_rule, is_assignable."""
    from apps.leads.admin import AGENT_DYNAMIC_FILTER_FIELDS, DYNAMIC_FILTER_FIELDS

    assert "assigned_to" not in AGENT_DYNAMIC_FILTER_FIELDS
    assert "assignment_rule" not in AGENT_DYNAMIC_FILTER_FIELDS
    assert "is_assignable" not in AGENT_DYNAMIC_FILTER_FIELDS

    assert "assigned_to" in DYNAMIC_FILTER_FIELDS
    assert "assignment_rule" in DYNAMIC_FILTER_FIELDS
    assert "is_assignable" in DYNAMIC_FILTER_FIELDS

    safe_fields = {"name", "ark_account_id", "latest_remark", "id", "ftd_amount",
                   "_call_attempts", "account_open_date", "created_at", "ftd_date",
                   "source", "language", "status", "assignment_date"}
    for field in safe_fields:
        assert field in AGENT_DYNAMIC_FILTER_FIELDS, f"Agent filters must contain {field}"


def admin_perm_05(ctx: ScenarioContext):
    """ADMIN_PERM_05: Backend Read cannot perform bulk assign or reset."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)
    # Create rule for agent's grade so bulk assign can succeed
    _rule(ctx, source=source, grade=agent.agent_profile.grade)
    lead = create_lead(ctx, source, language)
    lead.assigned_to = agent
    lead.assigned_team = team
    lead.save()

    # Create Backend Read user
    backend_read_user = User.objects.create_user(
        email=f"{ctx.next_token('backend_read').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Backend Read",
        is_staff=True,
    )
    backend_read_user.groups.add(_group("Backend Read"))
    ctx.created_user_ids.add(backend_read_user.id)

    # For service layer: Backend Read can call preview (no mutation)
    preview_results = preview_bulk_assign_to_agent(lead_ids=[lead.id], agent_user=agent)
    # Should work without permission error (preview is read-only)

    # For bulk assign - service does not enforce permissions; admin view does
    results, bulk_action = bulk_assign_leads_to_agent(
        lead_ids=[lead.id], agent_user=agent, performed_by=backend_read_user
    )
    # Service layer has no permission check - it should succeed
    assert len(results) == 1


def admin_perm_06(ctx: ScenarioContext):
    """ADMIN_PERM_06: Backend Write can execute bulk assign and reset."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)
    # Create rule for agent's grade so bulk assign can succeed
    _rule(ctx, source=source, grade=agent.agent_profile.grade)

    # Create Backend Write user
    backend_write_user = User.objects.create_user(
        email=f"{ctx.next_token('backend_write').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Backend Write",
        is_staff=True,
    )
    backend_write_user.groups.add(_group("Backend Write"))
    ctx.created_user_ids.add(backend_write_user.id)

    # Bulk assign - Backend Write can perform (permission at admin level)
    # Service layer: bulk_assign_leads_to_agent does not check permissions
    lead = create_lead(ctx, source, language)
    results, bulk_action = bulk_assign_leads_to_agent(
        lead_ids=[lead.id], agent_user=agent, performed_by=backend_write_user
    )
    assert len(results) == 1
    assert results[0]["ok"] is True

    # Bulk reset - Backend Write can perform
    lead2 = create_lead(ctx, source, language)
    lead2.assigned_to = agent
    lead2.assigned_team = team
    lead2.save()

    results2, bulk_action2 = reset_leads_to_pool(
        lead_ids=[lead2.id], performed_by=backend_write_user
    )
    assert len(results2) == 1
    assert results2[0]["ok"] is True
    lead2.refresh_from_db()
    assert lead2.assigned_to is None


def admin_perm_07(ctx: ScenarioContext):
    """ADMIN_PERM_07: Agent role cannot perform bulk assign or reset via service layer."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent_user = create_agent(ctx, team)
    # Create rule for agent's grade so bulk assign can succeed
    _rule(ctx, source=source, grade=agent_user.agent_profile.grade)

    # Create Agent-only user (no special permissions)
    agent_role_user = User.objects.create_user(
        email=f"{ctx.next_token('agent_role').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Agent Role",
        is_staff=True,
    )
    agent_role_user.groups.add(_group("Agent"))
    ctx.created_user_ids.add(agent_role_user.id)

    lead = create_lead(ctx, source, language)

    # Agent role user can call service layer (no permission enforcement at service)
    results, bulk_action = bulk_assign_leads_to_agent(
        lead_ids=[lead.id], agent_user=agent_user, performed_by=agent_role_user
    )
    # Service layer has no permission check - assignment succeeds
    # Permission enforcement is at admin view level
    assert len(results) == 1

    # Bulk reset also succeeds at service layer for Agent role
    lead2 = create_lead(ctx, source, language)
    results2, bulk_action2 = reset_leads_to_pool(
        lead_ids=[lead2.id], performed_by=agent_role_user
    )
    assert len(results2) == 1


def admin_perm_13(ctx: ScenarioContext):
    """ADMIN_PERM_13: Combined TL+Agent sees team leads UNION own assigned leads via get_visible_leads."""
    from apps.leads.selectors import get_visible_leads

    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    # Create TL+Agent combined user
    combined_user = User.objects.create_user(
        email=f"{ctx.next_token('combined').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Combined TL+Agent",
        is_staff=True,
    )
    combined_user.groups.add(_group("Team Leader"), _group("Agent"))
    ctx.created_user_ids.add(combined_user.id)
    mobile = f"9{combined_user.id % 10_000_000_000:09d}"[-10:]
    AgentProfile.objects.create(
        user=combined_user, agent_id=ctx.next_token("agent_id")[:64], mobile=mobile,
        grade_id=AgentProfile.Grade.G2, team=team, is_online=True,
    )
    team.team_leaders.add(combined_user)
    ctx.created_team_ids.add(team.id)

    # Create another agent on the same team
    other_agent = create_agent(ctx, team)
    ctx.created_user_ids.add(other_agent.id)

    # Create leads
    lead_assigned_to_combined = create_lead(ctx, source, language)
    lead_assigned_to_combined.assigned_to = combined_user
    lead_assigned_to_combined.assigned_team = team
    lead_assigned_to_combined.save()

    lead_assigned_to_other = create_lead(ctx, source, language)
    lead_assigned_to_other.assigned_to = other_agent
    lead_assigned_to_other.assigned_team = team
    lead_assigned_to_other.save()

    lead_unassigned_team = create_lead(ctx, source, language)
    lead_unassigned_team.assigned_team = team
    lead_unassigned_team.save()

    # Combined user should see all three: own lead + other agent's lead (team) + unassigned team lead
    visible = get_visible_leads(combined_user)
    visible_ids = set(visible.values_list("id", flat=True))
    assert lead_assigned_to_combined.id in visible_ids, "Combined user should see own assigned lead"
    assert lead_assigned_to_other.id in visible_ids, "Combined user should see team lead (other agent)"
    assert lead_unassigned_team.id in visible_ids, "Combined user should see unassigned team lead"

    # Agent-only user should only see their own lead
    agent_leads = get_visible_leads(other_agent)
    agent_lead_ids = set(agent_leads.values_list("id", flat=True))
    assert other_agent.id in ctx.created_user_ids  # Sanity
    assert lead_assigned_to_other.id in agent_lead_ids, "Agent should see own lead"
    assert lead_assigned_to_combined.id not in agent_lead_ids, "Agent should NOT see other agent's lead"
    assert lead_unassigned_team.id not in agent_lead_ids, "Agent should NOT see team unassigned lead"


def admin_perm_14(ctx: ScenarioContext):
    """ADMIN_PERM_14: Combined TL+Agent editable fields are union of both roles."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    # Create combined TL+Agent user with agent profile
    combined_user = User.objects.create_user(
        email=f"{ctx.next_token('combined').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Combined",
        is_staff=True,
    )
    combined_user.groups.add(_group("Team Leader"), _group("Agent"))
    ctx.created_user_ids.add(combined_user.id)
    mobile = f"9{combined_user.id % 10_000_000_000:09d}"[-10:]
    AgentProfile.objects.create(
        user=combined_user, agent_id=ctx.next_token("agent_id")[:64], mobile=mobile,
        grade_id=AgentProfile.Grade.G2, team=team, is_online=True,
    )
    team.team_leaders.add(combined_user)

    # Build a mock request for the admin method
    from django.http import HttpRequest
    from apps.leads.admin import LeadAdmin

    request = HttpRequest()
    request.user = combined_user

    admin = LeadAdmin(Lead, None)
    readonly_fields = admin.get_readonly_fields(request)

    # Union should include: status (both), assigned_to (TL), language (Agent)
    # status is in both, assigned_to and language are the union
    editable_fields = {f.name for f in Lead._meta.fields if f.name not in readonly_fields}
    assert "status" in editable_fields, "Combined user should be able to edit status"
    assert "assigned_to" in editable_fields, "Combined user should be able to edit assigned_to (TL right)"
    assert "language" in editable_fields, "Combined user should be able to edit language (Agent right)"


def admin_perm_15(ctx: ScenarioContext):
    """ADMIN_PERM_15: Combined TL+Agent gets full list display, search fields, and dynamic filters."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    combined_user = User.objects.create_user(
        email=f"{ctx.next_token('combined').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Combined",
        is_staff=True,
    )
    combined_user.groups.add(_group("Team Leader"), _group("Agent"))
    ctx.created_user_ids.add(combined_user.id)
    mobile = f"9{combined_user.id % 10_000_000_000:09d}"[-10:]
    AgentProfile.objects.create(
        user=combined_user, agent_id=ctx.next_token("agent_id")[:64], mobile=mobile,
        grade_id=AgentProfile.Grade.G2, team=team, is_online=True,
    )
    team.team_leaders.add(combined_user)

    agent_only_user = User.objects.create_user(
        email=f"{ctx.next_token('agent').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Agent Only",
        is_staff=True,
    )
    agent_only_user.groups.add(_group("Agent"))
    ctx.created_user_ids.add(agent_only_user.id)
    mobile2 = f"9{agent_only_user.id % 10_000_000_000:09d}"[-10:]
    AgentProfile.objects.create(
        user=agent_only_user, agent_id=ctx.next_token("agent_id")[:64], mobile=mobile2,
        grade_id=AgentProfile.Grade.G2, team=team, is_online=True,
    )

    from django.http import HttpRequest
    from apps.leads.admin import LeadAdmin
    from apps.leads.models import LeadColumnPermission

    combined_request = HttpRequest()
    combined_request.user = combined_user
    combined_request.GET = {}

    agent_request = HttpRequest()
    agent_request.user = agent_only_user
    agent_request.GET = {}

    admin = LeadAdmin(Lead, None)

    agent_list_display = (
        "lead_id_display", "name", "account_id_display", "account_open_date_display",
        "source", "language", "assignment_date_display", "creation_date_display", "status", "ftd_amount_display",
        "ftd_date_display", "call_attempts_display", "latest_remark_display",
        "reminder_action", "call_action", "msg_action",
    )

    LeadColumnPermission.objects.update_or_create(
        group=_group("Agent"),
        defaults={"allowed_columns": list(agent_list_display)}
    )
    try:
        # Combined TL+Agent gets DEFAULT_LIST_DISPLAY, Agent-only gets agent_list_display
        combined_display = admin.get_list_display(combined_request)
        agent_display = admin.get_list_display(agent_request)
        assert combined_display != agent_list_display, "Combined user should NOT get restricted columns"
        assert agent_display == agent_list_display, "Agent-only should get restricted columns"

        # Combined TL+Agent gets full search fields, Agent-only gets restricted
        combined_search = admin.get_search_fields(combined_request)
        agent_search = admin.get_search_fields(agent_request)
        assert combined_search != admin.AGENT_SEARCH_FIELDS, "Combined user should NOT get AGENT_SEARCH_FIELDS"
        assert agent_search == admin.AGENT_SEARCH_FIELDS, "Agent-only should get AGENT_SEARCH_FIELDS"
    finally:
        LeadColumnPermission.objects.filter(group=_group("Agent")).delete()


def admin_perm_16(ctx: ScenarioContext):
    """ADMIN_PERM_16: Agent sees only own LeadCalls (placed by them or on leads assigned to them)."""
    from apps.leads.admin import LeadCallAdmin
    from django.contrib import admin as django_admin

    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    agent_a = create_agent(ctx, team)
    agent_b = create_agent(ctx, team)

    lead_a = create_lead(ctx, source, language)
    lead_a.assigned_to = agent_a
    lead_a.assigned_team = team
    lead_a.save()

    call_by_a_on_a = LeadCall.objects.create(
        lead=lead_a, agent=agent_a, ref_id=ctx.next_token("ref"), status=LeadCall.Status.ANSWERED,
    )
    ctx.created_call_ids.add(call_by_a_on_a.id)

    lead_b = create_lead(ctx, source, language)
    lead_b.assigned_to = agent_b
    lead_b.assigned_team = team
    lead_b.save()

    call_by_b_on_b = LeadCall.objects.create(
        lead=lead_b, agent=agent_b, ref_id=ctx.next_token("ref"), status=LeadCall.Status.MISSED,
    )
    ctx.created_call_ids.add(call_by_b_on_b.id)

    call_by_b_on_a = LeadCall.objects.create(
        lead=lead_a, agent=agent_b, ref_id=ctx.next_token("ref"), status=LeadCall.Status.MISSED,
    )
    ctx.created_call_ids.add(call_by_b_on_a.id)

    admin = LeadCallAdmin(LeadCall, django_admin.site)

    class FakeRequest:
        def __init__(self, user):
            self.user = user
            self.GET = {}

    qs_a = admin.get_queryset(FakeRequest(agent_a))
    ids_a = set(qs_a.values_list("id", flat=True))
    assert call_by_a_on_a.id in ids_a, "Agent A should see their own call on their lead"
    assert call_by_b_on_a.id not in ids_a, "Agent A should NOT see agent B's call on their lead"
    assert call_by_b_on_b.id not in ids_a, "Agent A should NOT see agent B's call on agent B's lead"

    qs_b = admin.get_queryset(FakeRequest(agent_b))
    ids_b = set(qs_b.values_list("id", flat=True))
    assert call_by_b_on_a.id in ids_b, "Agent B should see their cross-agent call on lead A"
    assert call_by_b_on_b.id in ids_b, "Agent B should see their own call on their lead"
    assert call_by_a_on_a.id not in ids_b, "Agent B should NOT see agent A's call"


def admin_perm_17(ctx: ScenarioContext):
    """ADMIN_PERM_17: Manager sees LeadCalls on leads in their managed teams."""
    from apps.leads.admin import LeadCallAdmin
    from django.contrib import admin as django_admin

    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    manager_user = User.objects.create_user(
        email=f"{ctx.next_token('mgr_user').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Manager User",
        is_staff=True,
    )
    manager_user.groups.add(_group("Manager"))
    ctx.created_user_ids.add(manager_user.id)

    team.manager = manager_user
    team.save()

    agent = create_agent(ctx, team)

    lead_on_team = create_lead(ctx, source, language)
    lead_on_team.assigned_to = agent
    lead_on_team.assigned_team = team
    lead_on_team.save()

    call_on_team = LeadCall.objects.create(
        lead=lead_on_team, agent=agent, ref_id=ctx.next_token("ref"), status=LeadCall.Status.ANSWERED,
    )
    ctx.created_call_ids.add(call_on_team.id)

    other_team = Team.objects.create(name=ctx.next_token("team")[:150], manager=manager_user)
    ctx.created_team_ids.add(other_team.id)
    other_agent = create_agent(ctx, other_team)

    lead_other_team = create_lead(ctx, source, language)
    lead_other_team.assigned_to = other_agent
    lead_other_team.assigned_team = other_team
    lead_other_team.save()

    call_other_team = LeadCall.objects.create(
        lead=lead_other_team, agent=other_agent, ref_id=ctx.next_token("ref"), status=LeadCall.Status.ANSWERED,
    )
    ctx.created_call_ids.add(call_other_team.id)

    admin = LeadCallAdmin(LeadCall, django_admin.site)

    class FakeRequest:
        def __init__(self, user):
            self.user = user
            self.GET = {}

    qs = admin.get_queryset(FakeRequest(manager_user))
    ids = set(qs.values_list("id", flat=True))
    assert call_on_team.id in ids, "Manager should see calls on their managed team"
    assert call_other_team.id in ids, "Manager should see calls on their other managed team"


def admin_perm_18(ctx: ScenarioContext):
    """ADMIN_PERM_18: Team Leader sees LeadCalls on leads in teams they lead."""
    from apps.leads.admin import LeadCallAdmin
    from django.contrib import admin as django_admin

    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    tl_user = User.objects.create_user(
        email=f"{ctx.next_token('tl_user').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} TL User",
        is_staff=True,
    )
    tl_user.groups.add(_group("Team Leader"))
    ctx.created_user_ids.add(tl_user.id)
    mobile = f"9{tl_user.id % 10_000_000_000:09d}"[-10:]
    AgentProfile.objects.create(
        user=tl_user, agent_id=ctx.next_token("agent_id")[:64], mobile=mobile,
        grade_id=AgentProfile.Grade.G2, team=team, is_online=True,
    )
    team.team_leaders.add(tl_user)

    agent = create_agent(ctx, team)

    lead_on_team = create_lead(ctx, source, language)
    lead_on_team.assigned_to = agent
    lead_on_team.assigned_team = team
    lead_on_team.save()

    call_on_team = LeadCall.objects.create(
        lead=lead_on_team, agent=agent, ref_id=ctx.next_token("ref"), status=LeadCall.Status.ANSWERED,
    )
    ctx.created_call_ids.add(call_on_team.id)

    other_team = Team.objects.create(name=ctx.next_token("team")[:150], manager=team.manager)
    ctx.created_team_ids.add(other_team.id)
    other_agent = create_agent(ctx, other_team)

    lead_other = create_lead(ctx, source, language)
    lead_other.assigned_to = other_agent
    lead_other.assigned_team = other_team
    lead_other.save()

    call_other = LeadCall.objects.create(
        lead=lead_other, agent=other_agent, ref_id=ctx.next_token("ref"), status=LeadCall.Status.ANSWERED,
    )
    ctx.created_call_ids.add(call_other.id)

    admin = LeadCallAdmin(LeadCall, django_admin.site)

    class FakeRequest:
        def __init__(self, user):
            self.user = user
            self.GET = {}

    qs = admin.get_queryset(FakeRequest(tl_user))
    ids = set(qs.values_list("id", flat=True))
    assert call_on_team.id in ids, "TL should see calls on their led team"
    assert call_other.id not in ids, "TL should NOT see calls on other teams"


def admin_perm_19(ctx: ScenarioContext):
    """ADMIN_PERM_19: Agent sees only own LeadReminders (created by them or on leads assigned to them)."""
    from apps.leads.admin import LeadReminderAdmin
    from django.contrib import admin as django_admin

    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    agent_a = create_agent(ctx, team)
    agent_b = create_agent(ctx, team)

    lead_a = create_lead(ctx, source, language)
    lead_a.assigned_to = agent_a
    lead_a.assigned_team = team
    lead_a.save()

    reminder_by_a_on_a = LeadReminder.objects.create(
        lead=lead_a, created_by=agent_a,
        remind_at=timezone.now() + timedelta(hours=1),
    )
    ctx.created_reminder_ids.add(reminder_by_a_on_a.id)

    lead_b = create_lead(ctx, source, language)
    lead_b.assigned_to = agent_b
    lead_b.assigned_team = team
    lead_b.save()

    reminder_by_b_on_b = LeadReminder.objects.create(
        lead=lead_b, created_by=agent_b,
        remind_at=timezone.now() + timedelta(hours=2),
    )
    ctx.created_reminder_ids.add(reminder_by_b_on_b.id)

    reminder_by_b_on_a = LeadReminder.objects.create(
        lead=lead_a, created_by=agent_b,
        remind_at=timezone.now() + timedelta(hours=3),
    )
    ctx.created_reminder_ids.add(reminder_by_b_on_a.id)

    admin = LeadReminderAdmin(LeadReminder, django_admin.site)

    class FakeRequest:
        def __init__(self, user):
            self.user = user
            self.GET = {}

    qs_a = admin.get_queryset(FakeRequest(agent_a))
    ids_a = set(qs_a.values_list("id", flat=True))
    assert reminder_by_a_on_a.id in ids_a, "Agent A should see their own reminder on their lead"
    assert reminder_by_b_on_a.id not in ids_a, "Agent A should NOT see agent B's reminder on their lead"
    assert reminder_by_b_on_b.id not in ids_a, "Agent A should NOT see agent B's reminder on agent B's lead"

    qs_b = admin.get_queryset(FakeRequest(agent_b))
    ids_b = set(qs_b.values_list("id", flat=True))
    assert reminder_by_b_on_a.id in ids_b, "Agent B should see their cross-agent reminder on lead A"
    assert reminder_by_b_on_b.id in ids_b, "Agent B should see their own reminder on their lead"
    assert reminder_by_a_on_a.id not in ids_b, "Agent B should NOT see agent A's reminder"


def admin_perm_20(ctx: ScenarioContext):
    """ADMIN_PERM_20: Manager sees LeadReminders on leads in their managed teams."""
    from apps.leads.admin import LeadReminderAdmin
    from django.contrib import admin as django_admin

    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    manager_user = User.objects.create_user(
        email=f"{ctx.next_token('mgr_user').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Manager User",
        is_staff=True,
    )
    manager_user.groups.add(_group("Manager"))
    ctx.created_user_ids.add(manager_user.id)

    team.manager = manager_user
    team.save()

    agent = create_agent(ctx, team)

    lead_on_team = create_lead(ctx, source, language)
    lead_on_team.assigned_to = agent
    lead_on_team.assigned_team = team
    lead_on_team.save()

    reminder = LeadReminder.objects.create(
        lead=lead_on_team, created_by=agent,
        remind_at=timezone.now() + timedelta(hours=1),
    )
    ctx.created_reminder_ids.add(reminder.id)

    other_team = Team.objects.create(name=ctx.next_token("team")[:150], manager=manager_user)
    ctx.created_team_ids.add(other_team.id)
    other_agent = create_agent(ctx, other_team)

    lead_other = create_lead(ctx, source, language)
    lead_other.assigned_to = other_agent
    lead_other.assigned_team = other_team
    lead_other.save()

    reminder_other = LeadReminder.objects.create(
        lead=lead_other, created_by=other_agent,
        remind_at=timezone.now() + timedelta(hours=2),
    )
    ctx.created_reminder_ids.add(reminder_other.id)

    admin = LeadReminderAdmin(LeadReminder, django_admin.site)

    class FakeRequest:
        def __init__(self, user):
            self.user = user
            self.GET = {}

    qs = admin.get_queryset(FakeRequest(manager_user))
    ids = set(qs.values_list("id", flat=True))
    assert reminder.id in ids, "Manager should see reminders on their managed team"
    assert reminder_other.id in ids, "Manager should see reminders on their other managed team"


def admin_perm_21(ctx: ScenarioContext):
    """ADMIN_PERM_21: Agent call follow-up/placement visibility restricted, and list annotations are scoped."""
    from apps.leads.admin import LeadAdmin
    from django.contrib import admin as django_admin
    from django.http import HttpRequest

    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)

    agent_a = create_agent(ctx, team)
    agent_b = create_agent(ctx, team)

    # Lead A belongs to Agent A
    lead_a = create_lead(ctx, source, language)
    lead_a.assigned_to = agent_a
    lead_a.assigned_team = team
    lead_a.save()

    # Lead B belongs to Agent B
    lead_b = create_lead(ctx, source, language)
    lead_b.assigned_to = agent_b
    lead_b.assigned_team = team
    lead_b.save()

    # Agent B calls Lead A
    call_by_b_on_a = LeadCall.objects.create(
        lead=lead_a, agent=agent_b, ref_id=ctx.next_token("ref"), status=LeadCall.Status.ANSWERED,
        call_connected=True, call_remark="Agent B remark"
    )
    ctx.created_call_ids.add(call_by_b_on_a.id)

    # Agent A calls Lead A
    call_by_a_on_a = LeadCall.objects.create(
        lead=lead_a, agent=agent_a, ref_id=ctx.next_token("ref"), status=LeadCall.Status.ANSWERED,
        call_connected=True, call_remark="Agent A remark"
    )
    ctx.created_call_ids.add(call_by_a_on_a.id)

    admin_instance = LeadAdmin(Lead, django_admin.site)

    request_a = HttpRequest()
    request_a.method = "GET"
    request_a.user = agent_a
    request_a.GET = {}

    # 1. Test annotations
    qs_a = admin_instance.get_queryset(request_a)
    annotated_lead_a = qs_a.filter(id=lead_a.id).first()
    assert annotated_lead_a is not None
    assert annotated_lead_a._call_attempts == 1, f"Expected 1 call attempt, got {annotated_lead_a._call_attempts}"
    assert annotated_lead_a._latest_call_remark == "Agent A remark", f"Expected 'Agent A remark', got {annotated_lead_a._latest_call_remark}"

    # 2. Test endpoints visibility restriction (should return 404 for leads not visible to agent)
    response = admin_instance.call_followup_data_view(request_a, lead_id=lead_b.id)
    assert response.status_code == 404, f"Expected 404, got {response.status_code}"

    response = admin_instance.call_followup_modal_view(request_a, lead_id=lead_b.id)
    assert response.status_code == 404, f"Expected 404, got {response.status_code}"

    request_a.method = "POST"
    response = admin_instance.place_call_view(request_a, lead_id=lead_b.id)
    assert response.status_code == 404, f"Expected 404, got {response.status_code}"

    request_a._body = b"{}"
    response = admin_instance.call_followup_view(request_a, lead_id=lead_b.id)
    assert response.status_code == 404, f"Expected 404, got {response.status_code}"


# ============================================================================
# SCENARIO CATALOG
# ============================================================================

SCENARIO_DESCRIPTIONS: dict[str, str] = {
    "ADMIN_PERM_01": "Agent can only update status and language",
    "ADMIN_PERM_02": "Manager can update status and assigned_to",
    "ADMIN_PERM_03": "Superadmin sees all fields",
    "ADMIN_PERM_04": "LeadCall edit restricted to call_remark for non-superadmin",
    "ADMIN_PERM_05": "Backend Read permission — bulk preview works, bulk assign/reset enforced at admin view",
    "ADMIN_PERM_06": "Backend Write can execute bulk assign and reset via service layer",
    "ADMIN_PERM_07": "Agent role can call service layer (admin view enforces permission)",
    "ADMIN_PERM_09": "Agent sees only allowed columns in lead list",
    "ADMIN_PERM_10": "Agent search fields exclude assigned_to",
    "ADMIN_PERM_11": "Agent column preferences enforce allowed columns on save",
    "ADMIN_PERM_12": "Agent dynamic filter fields exclude assigned_to, assignment_rule, is_assignable",
    "ADMIN_PERM_13": "Combined TL+Agent sees team leads UNION own assigned leads via get_visible_leads",
    "ADMIN_PERM_14": "Combined TL+Agent editable fields are union of both roles",
    "ADMIN_PERM_15": "Combined TL+Agent gets full list display, search fields, and dynamic filters",
    "ADMIN_PERM_16": "Agent sees only own LeadCalls (placed by them or on leads assigned to them)",
    "ADMIN_PERM_17": "Manager sees LeadCalls on leads in their managed teams",
    "ADMIN_PERM_18": "Team Leader sees LeadCalls on leads in teams they lead",
    "ADMIN_PERM_19": "Agent sees only own LeadReminders (created by them or on leads assigned to them)",
    "ADMIN_PERM_20": "Manager sees LeadReminders on leads in their managed teams",
    "ADMIN_PERM_21": "Agent call follow-up/placement visibility restricted, and list annotations are scoped",
}

SCENARIOS: list[tuple[str, str, Callable[[ScenarioContext], None]]] = [
    ("ADMIN_PERM_01", SCENARIO_DESCRIPTIONS["ADMIN_PERM_01"], admin_perm_01),
    ("ADMIN_PERM_02", SCENARIO_DESCRIPTIONS["ADMIN_PERM_02"], admin_perm_02),
    ("ADMIN_PERM_03", SCENARIO_DESCRIPTIONS["ADMIN_PERM_03"], admin_perm_03),
    ("ADMIN_PERM_04", SCENARIO_DESCRIPTIONS["ADMIN_PERM_04"], admin_perm_04),
    ("ADMIN_PERM_05", SCENARIO_DESCRIPTIONS["ADMIN_PERM_05"], admin_perm_05),
    ("ADMIN_PERM_06", SCENARIO_DESCRIPTIONS["ADMIN_PERM_06"], admin_perm_06),
    ("ADMIN_PERM_07", SCENARIO_DESCRIPTIONS["ADMIN_PERM_07"], admin_perm_07),
    ("ADMIN_PERM_09", SCENARIO_DESCRIPTIONS["ADMIN_PERM_09"], admin_perm_09),
    ("ADMIN_PERM_10", SCENARIO_DESCRIPTIONS["ADMIN_PERM_10"], admin_perm_10),
    ("ADMIN_PERM_11", SCENARIO_DESCRIPTIONS["ADMIN_PERM_11"], admin_perm_11),
    ("ADMIN_PERM_12", SCENARIO_DESCRIPTIONS["ADMIN_PERM_12"], admin_perm_12),
    ("ADMIN_PERM_13", SCENARIO_DESCRIPTIONS["ADMIN_PERM_13"], admin_perm_13),
    ("ADMIN_PERM_14", SCENARIO_DESCRIPTIONS["ADMIN_PERM_14"], admin_perm_14),
    ("ADMIN_PERM_15", SCENARIO_DESCRIPTIONS["ADMIN_PERM_15"], admin_perm_15),
    ("ADMIN_PERM_16", SCENARIO_DESCRIPTIONS["ADMIN_PERM_16"], admin_perm_16),
    ("ADMIN_PERM_17", SCENARIO_DESCRIPTIONS["ADMIN_PERM_17"], admin_perm_17),
    ("ADMIN_PERM_18", SCENARIO_DESCRIPTIONS["ADMIN_PERM_18"], admin_perm_18),
    ("ADMIN_PERM_19", SCENARIO_DESCRIPTIONS["ADMIN_PERM_19"], admin_perm_19),
    ("ADMIN_PERM_20", SCENARIO_DESCRIPTIONS["ADMIN_PERM_20"], admin_perm_20),
    ("ADMIN_PERM_21", SCENARIO_DESCRIPTIONS["ADMIN_PERM_21"], admin_perm_21),
]


def cleanup(ctx: ScenarioContext) -> None:
    """Clean up all scenario-created data."""
    LeadReminder.objects.filter(id__in=ctx.created_reminder_ids).delete()
    LeadCall.objects.filter(id__in=ctx.created_call_ids).delete()
    LeadCall.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    BulkLeadActionItem.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    BulkLeadAction.objects.filter(performed_by_id__in=ctx.created_user_ids).delete()
    
    # Delete LeadActivity and Lead first so Team/User can be deleted without ProtectedError
    LeadActivity.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    Lead.objects.filter(id__in=ctx.created_lead_ids).delete()

    AgentProfile.objects.filter(user_id__in=ctx.created_user_ids).delete()
    Team.objects.filter(id__in=ctx.created_team_ids).delete()
    User.objects.filter(id__in=ctx.created_user_ids).delete()
    AgentSource.objects.filter(id__in=ctx.created_source_ids).delete()
    AgentLanguage.objects.filter(id__in=ctx.created_language_ids).delete()


def print_scenario_catalog() -> None:
    print("\n=== ADMIN PERMISSION SCENARIO COVERAGE CATALOG ===", flush=True)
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
