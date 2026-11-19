"""Tests for admin filter classes (DatePeriodFilter and subclasses).

Run via docker (when available):
    docker compose exec -T web python manage.py test apps.leads.tests.test_admin_filters -v 2
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

if __name__ == "__main__":
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django
    django.setup()

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db.models import Q
from django.test import TestCase, RequestFactory
from django.utils import timezone

from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Team
from apps.leads.models import LeadAssignment, LeadCall, LeadReminder

import pytest
pytestmark = pytest.mark.django_db


User = get_user_model()


@dataclass
class FilterTestContext:
    """Minimal context for filter unit tests."""
    created_user_ids: set[int] = field(default_factory=set)
    created_lead_ids: set[int] = field(default_factory=set)
    created_team_ids: set[int] = field(default_factory=set)
    created_call_ids: set[int] = field(default_factory=set)
    created_reminder_ids: set[int] = field(default_factory=set)
    created_assignment_ids: set[int] = field(default_factory=set)
    counter: int = 0

    def next_token(self, label: str) -> str:
        self.counter += 1
        return f"filter_test_{label}_{self.counter}"


def _get_or_create_user(ctx: FilterTestContext, **kwargs) -> User:
    email = f"{ctx.next_token('user')}@example.com"
    defaults = {"email": email, "name": ctx.next_token("name")}
    defaults.update(kwargs)
    user, _ = User.objects.get_or_create(
        email=defaults["email"],
        defaults={k: v for k, v in defaults.items() if k != "email"},
    )
    ctx.created_user_ids.add(user.id)
    return user


def _get_or_create_team(ctx: FilterTestContext, manager: User | None = None) -> Team:
    if manager is None:
        manager = _get_or_create_user(ctx, name="Team Manager")
    team = Team.objects.create(
        name=ctx.next_token("team"),
        manager=manager,
    )
    ctx.created_team_ids.add(team.id)
    return team


def _get_or_create_lead(ctx: FilterTestContext, **kwargs) -> "Lead":
    from apps.leads.models import Lead
    defaults = {
        "name": ctx.next_token("name"),
        "mobile": f"999999{ctx.counter:04d}",
    }
    defaults.update(kwargs)
    lead, _ = Lead.objects.get_or_create(
        mobile=defaults["mobile"],
        defaults={k: v for k, v in defaults.items() if k != "mobile"},
    )
    ctx.created_lead_ids.add(lead.id)
    return lead


def _get_or_create_call(ctx: FilterTestContext, lead, agent, **kwargs) -> LeadCall:
    now = timezone.now()
    call = LeadCall.objects.create(
        lead=lead,
        agent=agent,
        status="answered",
        outbound_sec=kwargs.get("outbound_sec", 30),
    )
    if "placed_at" in kwargs:
        call.placed_at = kwargs["placed_at"]
        call.save(update_fields=["placed_at"])
    ctx.created_call_ids.add(call.id)
    return call


def _get_or_create_reminder(ctx: FilterTestContext, lead, created_by, **kwargs) -> LeadReminder:
    now = timezone.now()
    reminder = LeadReminder.objects.create(
        lead=lead,
        created_by=created_by,
        remind_at=kwargs.get("remind_at", now + timedelta(hours=1)),
        note=ctx.next_token("note"),
    )
    ctx.created_reminder_ids.add(reminder.id)
    return reminder


def _get_or_create_assignment(ctx: FilterTestContext, lead, agent, **kwargs) -> LeadAssignment:
    assignment = LeadAssignment.objects.create(
        lead=lead,
        agent=agent,
        is_active=kwargs.get("is_active", True),
    )
    ctx.created_assignment_ids.add(assignment.id)
    return assignment


def _cleanup_context(ctx: FilterTestContext) -> None:
    for model_cls, id_field in [
        (LeadAssignment, "id"),
        (LeadCall, "id"),
        (LeadReminder, "id"),
        (User, "id"),
        (LeadAssignment, "id"),
    ]:
        pass

    for call_id in sorted(ctx.created_call_ids, reverse=True):
        try:
            LeadCall.objects.filter(id=call_id).delete()
        except Exception:
            pass
    for reminder_id in sorted(ctx.created_reminder_ids, reverse=True):
        try:
            LeadReminder.objects.filter(id=reminder_id).delete()
        except Exception:
            pass
    for assignment_id in sorted(ctx.created_assignment_ids, reverse=True):
        try:
            LeadAssignment.objects.filter(id=assignment_id).delete()
        except Exception:
            pass
    for lead_id in sorted(ctx.created_lead_ids, reverse=True):
        try:
            from apps.leads.models import Lead
            Lead.objects.filter(id=lead_id).delete()
        except Exception:
            pass
    for user_id in sorted(ctx.created_user_ids, reverse=True):
        try:
            User.objects.filter(id=user_id).delete()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Import the filter classes from admin.py
# ---------------------------------------------------------------------------
from apps.leads.admin import (
    DatePeriodFilter,
    PlacedAtPeriodFilter,
    RemindAtPeriodFilter,
    AssignedAtPeriodFilter,
)


# ---------------------------------------------------------------------------
# Test: DatePeriodFilter.lookups returns expected period choices
# ---------------------------------------------------------------------------
def test_date_period_filter_lookups_returns_all_periods():
    """lookups() on DatePeriodFilter returns today/yesterday/this_week/this_month."""
    ctx = FilterTestContext()
    try:
        # Need a mock request and model_admin for lookups()
        class MockModelAdmin:
            pass
        mock_request = None
        mock_model_admin = MockModelAdmin()

        filter_obj = DatePeriodFilter(request=mock_request, params={}, model=LeadCall, model_admin=mock_model_admin)
        lookups = list(filter_obj.lookups(request=mock_request, model_admin=mock_model_admin))

        assert len(lookups) == 4, f"Expected 4 lookups, got {len(lookups)}"
        values = [v for v, _ in lookups]
        assert "today" in values
        assert "yesterday" in values
        assert "this_week" in values
        assert "this_month" in values
        print("  PASS: test_date_period_filter_lookups_returns_all_periods")
    finally:
        _cleanup_context(ctx)


# ---------------------------------------------------------------------------
# Test: PlacedAtPeriodFilter filters calls placed today
# ---------------------------------------------------------------------------
def test_placed_at_period_filter_today():
    """PlacedAtPeriodFilter with 'today' returns only calls placed today."""
    ctx = FilterTestContext()
    try:
        agent = _get_or_create_user(ctx, name="filter agent")
        team = _get_or_create_team(ctx)
        lead = _get_or_create_lead(ctx)

        now = timezone.now()
        today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # Call placed today
        call_today = _get_or_create_call(
            ctx, lead, agent,
            placed_at=today_midnight + timedelta(hours=9),
        )
        # Call placed yesterday
        call_yesterday = _get_or_create_call(
            ctx, lead, agent,
            placed_at=today_midnight - timedelta(hours=9),
        )

        class MockModelAdmin:
            pass
        mock_request = None
        mock_model_admin = MockModelAdmin()

        filter_obj = PlacedAtPeriodFilter(request=mock_request, params={"placed_at": ["today"]}, model=LeadCall, model_admin=mock_model_admin)

        qs = LeadCall.objects.all()
        result = filter_obj.queryset(request=mock_request, queryset=qs)
        ids = list(result.values_list("id", flat=True))

        assert call_today.id in ids, f"Today's call {call_today.id} should be in results"
        assert call_yesterday.id not in ids, f"Yesterday's call {call_yesterday.id} should NOT be in results"
        print("  PASS: test_placed_at_period_filter_today")
    finally:
        _cleanup_context(ctx)


# ---------------------------------------------------------------------------
# Test: PlacedAtPeriodFilter filters calls placed yesterday
# ---------------------------------------------------------------------------
def test_placed_at_period_filter_yesterday():
    """PlacedAtPeriodFilter with 'yesterday' returns only calls from yesterday."""
    ctx = FilterTestContext()
    try:
        agent = _get_or_create_user(ctx, name="filter agent")
        team = _get_or_create_team(ctx)
        lead = _get_or_create_lead(ctx)

        now = timezone.now()
        today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)

        call_today = _get_or_create_call(
            ctx, lead, agent,
            placed_at=today_midnight + timedelta(hours=9),
        )
        call_yesterday = _get_or_create_call(
            ctx, lead, agent,
            placed_at=today_midnight - timedelta(hours=9),
        )

        class MockModelAdmin:
            pass
        mock_request = None

        filter_obj = PlacedAtPeriodFilter(request=mock_request, params={"placed_at": ["yesterday"]}, model=LeadCall, model_admin=MockModelAdmin())

        qs = LeadCall.objects.all()
        result = filter_obj.queryset(request=mock_request, queryset=qs)
        ids = list(result.values_list("id", flat=True))

        assert call_yesterday.id in ids, f"Yesterday's call {call_yesterday.id} should be in results"
        assert call_today.id not in ids, f"Today's call {call_today.id} should NOT be in results"
        print("  PASS: test_placed_at_period_filter_yesterday")
    finally:
        _cleanup_context(ctx)


# ---------------------------------------------------------------------------
# Test: PlacedAtPeriodFilter filters calls placed this_week
# ---------------------------------------------------------------------------
def test_placed_at_period_filter_this_week():
    """PlacedAtPeriodFilter with 'this_week' returns only calls from this week."""
    ctx = FilterTestContext()
    try:
        agent = _get_or_create_user(ctx, name="filter agent")
        lead = _get_or_create_lead(ctx)

        now = timezone.now()
        today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = today_midnight - timedelta(days=today_midnight.weekday())

        call_this_week = _get_or_create_call(
            ctx, lead, agent,
            placed_at=week_start + timedelta(days=1),
        )
        call_last_week = _get_or_create_call(
            ctx, lead, agent,
            placed_at=week_start - timedelta(days=1),
        )

        class MockModelAdmin:
            pass

        filter_obj = PlacedAtPeriodFilter(request=None, params={"placed_at": ["this_week"]}, model=LeadCall, model_admin=MockModelAdmin())

        qs = LeadCall.objects.all()
        result = filter_obj.queryset(request=None, queryset=qs)
        ids = list(result.values_list("id", flat=True))

        assert call_this_week.id in ids, f"This week's call should be in results"
        assert call_last_week.id not in ids, f"Last week's call should NOT be in results"
    finally:
        _cleanup_context(ctx)


# ---------------------------------------------------------------------------
# Test: PlacedAtPeriodFilter filters calls placed this_month
# ---------------------------------------------------------------------------
def test_placed_at_period_filter_this_month():
    """PlacedAtPeriodFilter with 'this_month' returns only calls from this month."""
    ctx = FilterTestContext()
    try:
        agent = _get_or_create_user(ctx, name="filter agent")
        lead = _get_or_create_lead(ctx)

        now = timezone.now()
        today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = today_midnight.replace(day=1)

        call_this_month = _get_or_create_call(
            ctx, lead, agent,
            placed_at=month_start + timedelta(days=1),
        )
        call_last_month = _get_or_create_call(
            ctx, lead, agent,
            placed_at=month_start - timedelta(days=1),
        )

        class MockModelAdmin:
            pass

        filter_obj = PlacedAtPeriodFilter(request=None, params={"placed_at": ["this_month"]}, model=LeadCall, model_admin=MockModelAdmin())

        qs = LeadCall.objects.all()
        result = filter_obj.queryset(request=None, queryset=qs)
        ids = list(result.values_list("id", flat=True))

        assert call_this_month.id in ids, f"This month's call should be in results"
        assert call_last_month.id not in ids, f"Last month's call should NOT be in results"
        print("  PASS: test_placed_at_period_filter_this_month")
    finally:
        _cleanup_context(ctx)


# ---------------------------------------------------------------------------
# Test: RemindAtPeriodFilter uses remind_at field
# ---------------------------------------------------------------------------
def test_remind_at_period_filter():
    """RemindAtPeriodFilter filters by remind_at field correctly."""
    ctx = FilterTestContext()
    try:
        agent = _get_or_create_user(ctx, name="filter agent")
        lead = _get_or_create_lead(ctx)

        now = timezone.now()
        today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # Reminder today
        reminder_today = _get_or_create_reminder(
            ctx, lead, agent,
            remind_at=today_midnight + timedelta(hours=5),
        )
        # Reminder yesterday
        reminder_yesterday = _get_or_create_reminder(
            ctx, lead, agent,
            remind_at=today_midnight - timedelta(hours=5),
        )

        class MockModelAdmin:
            pass

        filter_obj = RemindAtPeriodFilter(request=None, params={"remind_at": ["today"]}, model=LeadReminder, model_admin=MockModelAdmin())

        qs = LeadReminder.objects.all()
        result = filter_obj.queryset(request=None, queryset=qs)
        ids = list(result.values_list("id", flat=True))

        assert reminder_today.id in ids, f"Today's reminder should be in results"
        assert reminder_yesterday.id not in ids, f"Yesterday's reminder should NOT be in results"
        print("  PASS: test_remind_at_period_filter")
    finally:
        _cleanup_context(ctx)


# ---------------------------------------------------------------------------
# Test: AssignedAtPeriodFilter uses assigned_at field
# ---------------------------------------------------------------------------
def test_assigned_at_period_filter():
    """AssignedAtPeriodFilter filters by assigned_at field correctly."""
    ctx = FilterTestContext()
    try:
        agent = _get_or_create_user(ctx, name="filter agent")
        lead = _get_or_create_lead(ctx)

        now = timezone.now()
        today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)

        # Assignment today
        assignment_today = _get_or_create_assignment(
            ctx, lead, agent,
        )
        assignment_today.assigned_at = today_midnight + timedelta(hours=5)
        assignment_today.save(update_fields=["assigned_at"])
        ctx.created_assignment_ids.add(assignment_today.id)

        # Assignment yesterday
        lead_yesterday = _get_or_create_lead(ctx)
        assignment_yesterday = _get_or_create_assignment(
            ctx, lead_yesterday, agent,
        )
        assignment_yesterday.assigned_at = today_midnight - timedelta(hours=5)
        assignment_yesterday.save(update_fields=["assigned_at"])
        ctx.created_assignment_ids.add(assignment_yesterday.id)

        class MockModelAdmin:
            pass

        filter_obj = AssignedAtPeriodFilter(request=None, params={"assigned_at": ["yesterday"]}, model=LeadAssignment, model_admin=MockModelAdmin())

        qs = LeadAssignment.objects.all()
        result = filter_obj.queryset(request=None, queryset=qs)
        ids = list(result.values_list("id", flat=True))

        assert assignment_yesterday.id in ids, f"Yesterday's assignment should be in results"
        assert assignment_today.id not in ids, f"Today's assignment should NOT be in results"
        print("  PASS: test_assigned_at_period_filter")
    finally:
        _cleanup_context(ctx)


# ---------------------------------------------------------------------------
# Test: DatePeriodFilter returns unfiltered queryset when no value selected
# ---------------------------------------------------------------------------
def test_date_period_filter_no_value_returns_all():
    """DatePeriodFilter returns all queryset when no period is selected."""
    ctx = FilterTestContext()
    try:
        agent = _get_or_create_user(ctx, name="filter agent")
        lead = _get_or_create_lead(ctx)

        now = timezone.now()
        today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)

        call_today = _get_or_create_call(
            ctx, lead, agent,
            placed_at=today_midnight + timedelta(hours=9),
        )
        call_yesterday = _get_or_create_call(
            ctx, lead, agent,
            placed_at=today_midnight - timedelta(hours=9),
        )

        class MockModelAdmin:
            pass

        filter_obj = PlacedAtPeriodFilter(request=None, params={}, model=LeadCall, model_admin=MockModelAdmin())

        qs = LeadCall.objects.all()
        result = filter_obj.queryset(request=None, queryset=qs)
        ids = list(result.values_list("id", flat=True))

        # Both calls should be returned when no filter applied
        assert call_today.id in ids
        assert call_yesterday.id in ids
        print("  PASS: test_date_period_filter_no_value_returns_all")
    finally:
        _cleanup_context(ctx)


class LeadAdminTeamFilterTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.ctx = FilterTestContext()
        self.manager = _get_or_create_user(self.ctx, name="Lead Team Manager")
        manager_group, _ = Group.objects.get_or_create(name="Manager")
        self.manager.groups.add(manager_group)
        self.team = _get_or_create_team(self.ctx, manager=self.manager)
        self.team.managers.add(self.manager)
        self.grade, _ = AgentLanguage.objects.get_or_create(name="English")
        self.agent_user = _get_or_create_user(self.ctx, name="Lead Agent User")
        agent_group, _ = Group.objects.get_or_create(name="Agent")
        self.agent_user.groups.add(agent_group)
        g, _ = AgentProfile.Grade.objects.get_or_create(code="G1_WFO") if hasattr(AgentProfile.Grade, "objects") else (None, None)
        from apps.main.models import Grade
        grade_obj, _ = Grade.objects.get_or_create(code="G1_WFO", defaults={"max_active_leads": 10})
        AgentProfile.objects.create(
            user=self.agent_user,
            grade=grade_obj,
            team=self.team,
            agent_id="AGT_LEAD_TEAM_TEST",
        )
        self.lead = _get_or_create_lead(self.ctx, assigned_to=self.agent_user, assigned_team=self.team)

    def test_team_display_and_agent_label(self):
        from apps.leads.admin import LeadAdmin, _agent_option_label
        from apps.leads.models import Lead
        admin_obj = LeadAdmin(Lead, None)
        self.assertEqual(admin_obj.team_display(self.lead), self.team.name)
        label = _agent_option_label(self.agent_user)
        self.assertIn(self.team.name, label)

    def test_dynamic_filter_options_payload_contains_team(self):
        from apps.leads.admin import LeadAdmin
        from apps.leads.models import Lead
        admin_obj = LeadAdmin(Lead, None)
        request = self.rf.get("/admin/leads/lead/")
        request.user = self.manager
        payload = admin_obj._dynamic_filter_options_payload(request)
        self.assertIn("team", payload)
        team_ids = [t["value"] for t in payload["team"]]
        self.assertIn(str(self.team.id), team_ids)


# ---------------------------------------------------------------------------
# Run all tests
# ---------------------------------------------------------------------------
def run_all_scenarios():
    """Run all filter scenario tests."""
    tests = [
        test_date_period_filter_lookups_returns_all_periods,
        test_placed_at_period_filter_today,
        test_placed_at_period_filter_yesterday,
        test_placed_at_period_filter_this_week,
        test_placed_at_period_filter_this_month,
        test_remind_at_period_filter,
        test_assigned_at_period_filter,
        test_date_period_filter_no_value_returns_all,
    ]
    passed = 0
    failed = 0
    for test_fn in tests:
        try:
            test_fn()
            passed += 1
        except AssertionError as e:
            print(f"  FAIL: {test_fn.__name__}: {e}")
            failed += 1
        except Exception as e:
            print(f"  ERROR: {test_fn.__name__}: {e}")
            failed += 1
    print(f"\n{'='*60}")
    print(f"Filter tests: {passed} passed, {failed} failed")
    if failed:
        print("FAILED")
        sys.exit(1)
    else:
        print("ALL PASSED")


if __name__ == "__main__":
    run_all_scenarios()
