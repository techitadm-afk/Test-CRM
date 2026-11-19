from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import timezone

from apps.dashboard.widgets.agent_call_metrics import AgentCallMetricsWidget
from apps.leads.models import Lead, LeadCall
from apps.main.models import AgentSource


class TeamCallMetricsTests(TestCase):
    def setUp(self):
        user_model = get_user_model()

        self.admin_user = user_model.objects.create_user(
            email="admin@example.com",
            name="Admin User",
            password="pass1234",
            is_staff=True,
            is_superuser=True,
        )

        self.agent_group = Group.objects.get_or_create(name="Agent")[0]
        self.manager_group = Group.objects.get_or_create(name="Manager")[0]
        self.team_leader_group = Group.objects.get_or_create(name="Team Leader")[0]

        self.manager_user = user_model.objects.create_user(
            email="manager@example.com",
            name="Manager User",
            password="pass1234",
            is_staff=True,
        )
        self.manager_user.groups.add(self.manager_group)

        self.tl_user = user_model.objects.create_user(
            email="tl@example.com",
            name="Team Leader",
            password="pass1234",
            is_staff=True,
        )
        self.tl_user.groups.add(self.team_leader_group)

        self.agent_user = user_model.objects.create_user(
            email="agent@example.com",
            name="Agent User",
            password="pass1234",
            is_staff=True,
        )
        self.agent_user.groups.add(self.agent_group)

        from apps.main.models import Grade, Team, AgentProfile

        self.grade, _ = Grade.objects.get_or_create(code="G1_WFO", defaults={"max_active_leads": 10})
        self.source = AgentSource.objects.create(name="Test Source")

        self.team_a = Team.objects.create(name="Team Alpha", manager=self.manager_user)
        self.team_b = Team.objects.create(name="Team Beta", manager=self.manager_user)

        self.team_a.team_leaders.add(self.tl_user)

        self.agent_profile_a = AgentProfile.objects.create(
            user=self.agent_user,
            agent_id="AGT001",
            mobile="1234567890",
            grade=self.grade,
            team=self.team_a,
        )

        self.lead = Lead.objects.create(
            name="Test Lead",
            mobile="9876543210",
            source=self.source,
            assigned_to=self.agent_user,
            assigned_team=self.team_a,
        )

        now = timezone.now()
        for i in range(5):
            call_date = now - timedelta(days=i)
            LeadCall.objects.create(
                lead=self.lead,
                agent=self.agent_user,
                status=LeadCall.Status.ANSWERED,
                call_connected=True,
                outbound_sec=120 + (i * 10),
                placed_at=call_date,
            )

    def test_widget_returns_both_views(self):
        """Widget returns both team_rows and rows for client-side toggle."""
        widget = AgentCallMetricsWidget()
        filters = {}
        data = widget.get_data(filters, self.admin_user)

        self.assertIn("team_rows", data)
        self.assertIn("rows", data)
        self.assertIn("totals", data)
        self.assertIn("agent_totals", data)

    def test_team_row_has_correct_structure(self):
        widget = AgentCallMetricsWidget()
        data = widget.get_data({}, self.admin_user)

        if data["team_rows"]:
            team_row = data["team_rows"][0]
            self.assertIn("team_id", team_row)
            self.assertIn("team_name", team_row)
            self.assertIn("agent_count", team_row)
            self.assertIn("agents", team_row)
            self.assertIn("avg_total_calls", team_row)

    def test_agent_rows_within_team_have_correct_structure(self):
        widget = AgentCallMetricsWidget()
        data = widget.get_data({}, self.admin_user)

        if data["team_rows"]:
            team_row = data["team_rows"][0]
            if team_row["agents"]:
                agent_row = team_row["agents"][0]
                self.assertIn("agent_id", agent_row)
                self.assertIn("agent", agent_row)
                self.assertIn("avg_total_calls", agent_row)
                self.assertIn("avg_answered_calls", agent_row)
                self.assertIn("avg_missed_calls", agent_row)
                self.assertIn("avg_talktime_sec", agent_row)

    def test_totals_computed_for_team_view(self):
        widget = AgentCallMetricsWidget()
        data = widget.get_data({}, self.admin_user)

        self.assertIn("totals", data)
        self.assertIn("avg_total_calls", data["totals"])
        self.assertIn("avg_answered_calls", data["totals"])

    def test_agent_totals_computed_for_agent_view(self):
        widget = AgentCallMetricsWidget()
        data = widget.get_data({}, self.admin_user)

        self.assertIn("agent_totals", data)
        self.assertIn("avg_total_calls", data["agent_totals"])
        self.assertIn("avg_answered_calls", data["agent_totals"])

    def test_empty_data_returns_empty_rows(self):
        """Test that future date range returns no data."""
        widget = AgentCallMetricsWidget()
        # Use a date range far in the past before any test data was created
        past_date = (timezone.now().date() - timedelta(days=30))
        filters = {
            "date_from": past_date,
            "date_to": past_date + timedelta(days=1),
        }
        data = widget.get_data(filters, self.admin_user)

        # With no calls in this past date range, should return empty
        self.assertEqual(data["team_rows"], [])
        self.assertEqual(data["rows"], [])
        self.assertEqual(data["totals"]["avg_total_calls"], 0)
        self.assertEqual(data["agent_totals"]["avg_total_calls"], 0)

    def test_team_aggregation_calculates_correct_averages(self):
        """Test that team averages are computed correctly from agent data."""
        widget = AgentCallMetricsWidget()
        data = widget.get_data({}, self.admin_user)

        if data["team_rows"]:
            team_row = data["team_rows"][0]
            # Verify team avg is computed as average of agent avgs
            if team_row["agents"]:
                expected_avg = sum(a["avg_total_calls"] for a in team_row["agents"]) / len(team_row["agents"])
                self.assertEqual(team_row["avg_total_calls"], round(expected_avg, 1))

    def test_answered_missed_use_talktime_definition(self):
        """Verify answered/missed use talk-time definition matching Live Reports.

        Definition:
        - Answered: call_connected=True AND outbound_sec > 0
        - Missed: call_connected=True AND outbound_sec = 0
        """
        widget = AgentCallMetricsWidget()

        # Create a call with call_connected=True but outbound_sec=0 (should be missed, not answered)
        LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent_user,
            status=LeadCall.Status.ANSWERED,  # status is ANSWERED but...
            call_connected=True,
            outbound_sec=0,  # ...no talk time = MISSED (not answered)
            placed_at=timezone.now(),
        )

        data = widget.get_data({}, self.admin_user)

        # Find the agent row
        agent_row = None
        for row in data["rows"]:
            if row["agent_id"] == self.agent_user.id:
                agent_row = row
                break

        self.assertIsNotNone(agent_row)
        # With 5 connected calls with talk time + 1 connected call without talk time:
        # - Answered: 5 (outbound_sec > 0)
        # - Missed: 1 (outbound_sec = 0, call_connected=True)
        # - Total: 6 (only call_connected=True)
        self.assertEqual(agent_row["avg_answered_calls"], 5.0)
        self.assertEqual(agent_row["avg_missed_calls"], 1.0)
        self.assertEqual(agent_row["avg_total_calls"], 6.0)

    def test_total_calls_excludes_unconnected(self):
        """Verify total_calls only includes call_connected=True calls."""
        widget = AgentCallMetricsWidget()

        # Create an unconnected call (call_connected=False)
        LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent_user,
            status=LeadCall.Status.MISSED,
            call_connected=False,
            outbound_sec=0,
            placed_at=timezone.now(),
        )

        data = widget.get_data({}, self.admin_user)

        agent_row = None
        for row in data["rows"]:
            if row["agent_id"] == self.agent_user.id:
                agent_row = row
                break

        self.assertIsNotNone(agent_row)
        # Total should still be 5 (only connected calls count)
        # Unconnected call should not be in total
        self.assertEqual(agent_row["avg_total_calls"], 5.0)

    def test_inbound_answered_missed_metrics(self):
        """Verify inbound answered/missed calls count correctly in metrics widget."""
        widget = AgentCallMetricsWidget()

        # Inbound answered call (is_outgoing=False, inbound_sec > 0)
        LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent_user,
            status=LeadCall.Status.ANSWERED,
            call_connected=True,
            is_outgoing=False,
            inbound_sec=60,
            placed_at=timezone.now(),
        )

        # Inbound missed call (is_outgoing=False, inbound_sec = 0)
        LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent_user,
            status=LeadCall.Status.MISSED,
            call_connected=True,
            is_outgoing=False,
            inbound_sec=0,
            placed_at=timezone.now(),
        )

        data = widget.get_data({}, self.admin_user)
        agent_row = next(r for r in data["rows"] if r["agent_id"] == self.agent_user.id)

        # 5 outbound answered calls (from setUp) + 1 inbound answered call = 6 answered
        # 1 inbound missed call = 1 missed (since setUp doesn't have missed calls)
        # Total = 5 outbound + 2 inbound = 7
        self.assertEqual(agent_row["avg_answered_calls"], 6.0)
        self.assertEqual(agent_row["avg_missed_calls"], 1.0)
        self.assertEqual(agent_row["avg_total_calls"], 7.0)