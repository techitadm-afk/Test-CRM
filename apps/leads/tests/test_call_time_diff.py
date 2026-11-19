import csv
import io
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import RequestFactory, TestCase
from django.utils import timezone

from apps.leads.admin import LeadAdmin
from apps.leads.models import Lead, LeadAssignment, LeadCall, DEFAULT_LIST_DISPLAY
from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Grade, Team
from apps.utils.formatting import format_call_time_diff, format_duration_hiding_leading_zeros

User = get_user_model()


class FormatDurationUnitTests(TestCase):
    """Unit tests for duration formatting logic with leading zero suppression."""

    def test_none_returns_dash(self):
        self.assertEqual(format_duration_hiding_leading_zeros(None), "-")

    def test_zero_seconds_returns_0s(self):
        self.assertEqual(format_duration_hiding_leading_zeros(0), "0s")

    def test_seconds_only(self):
        self.assertEqual(format_duration_hiding_leading_zeros(5), "5s")
        self.assertEqual(format_duration_hiding_leading_zeros(30), "30s")
        self.assertEqual(format_duration_hiding_leading_zeros(59), "59s")

    def test_minutes_and_seconds(self):
        self.assertEqual(format_duration_hiding_leading_zeros(60), "1m 0s")
        self.assertEqual(format_duration_hiding_leading_zeros(65), "1m 5s")
        self.assertEqual(format_duration_hiding_leading_zeros(245), "4m 5s")
        self.assertEqual(format_duration_hiding_leading_zeros(252), "4m 12s")

    def test_hours_minutes_seconds(self):
        # 1 hour exactly -> 1h 0m 0s
        self.assertEqual(format_duration_hiding_leading_zeros(3600), "1h 0m 0s")
        # 1 hour 5 seconds -> 1h 0m 5s (0d hidden, 0m kept)
        self.assertEqual(format_duration_hiding_leading_zeros(3605), "1h 0m 5s")
        # 2 hours 15 minutes 30 seconds -> 2h 15m 30s
        self.assertEqual(format_duration_hiding_leading_zeros(8130), "2h 15m 30s")

    def test_days_hours_minutes_seconds(self):
        # 1 day exactly -> 1d 0h 0m 0s
        self.assertEqual(format_duration_hiding_leading_zeros(86400), "1d 0h 0m 0s")
        # 1 day 1 hour 1 minute 5 seconds -> 1d 1h 1m 5s
        self.assertEqual(format_duration_hiding_leading_zeros(90065), "1d 1h 1m 5s")
        # 2 days -> 2d 0h 0m 0s
        self.assertEqual(format_duration_hiding_leading_zeros(172800), "2d 0h 0m 0s")


class FormatCallTimeDiffUnitTests(TestCase):
    """Unit tests for format_call_time_diff."""

    def test_missing_dates_return_dash(self):
        now = timezone.now()
        self.assertEqual(format_call_time_diff(None, None), "-")
        self.assertEqual(format_call_time_diff(now, None), "-")
        self.assertEqual(format_call_time_diff(None, now), "-")

    def test_valid_time_diff(self):
        assigned_at = timezone.now()
        call_at = assigned_at + timedelta(hours=1, seconds=5)
        self.assertEqual(format_call_time_diff(assigned_at, call_at), "1h 0m 5s")

    def test_same_timestamp_returns_0s(self):
        assigned_at = timezone.now()
        self.assertEqual(format_call_time_diff(assigned_at, assigned_at), "0s")


class LeadAdminCallTimeDiffIntegrationTests(TestCase):
    """Integration tests for 1st Call Time Diff in LeadAdmin table, queries, and export."""

    def setUp(self):
        self.rf = RequestFactory()
        self.agent_group, _ = Group.objects.get_or_create(name="Agent")
        self.manager_group, _ = Group.objects.get_or_create(name="Manager")

        self.superuser = User.objects.create_superuser(
            email="admin_diff@example.com", name="Admin Diff", password="password"
        )
        self.agent1 = User.objects.create_user(
            email="agent1_diff@example.com", name="Agent One", password="password"
        )
        self.agent1.groups.add(self.agent_group)

        self.agent2 = User.objects.create_user(
            email="agent2_diff@example.com", name="Agent Two", password="password"
        )
        self.agent2.groups.add(self.agent_group)

        self.grade, _ = Grade.objects.get_or_create(code="G1_DIFF", defaults={"max_active_leads": 10})
        self.source = AgentSource.objects.create(name="Web Direct")
        self.language = AgentLanguage.objects.create(name="English")
        self.team = Team.objects.create(name="Diff Team")

        AgentProfile.objects.create(user=self.agent1, agent_id="AG_DIFF_1", mobile="9999999991", team=self.team, grade=self.grade)
        AgentProfile.objects.create(user=self.agent2, agent_id="AG_DIFF_2", mobile="9999999992", team=self.team, grade=self.grade)

        self.lead_admin = LeadAdmin(Lead, None)

    def test_lead_with_connected_call_calculates_diff(self):
        """Lead with active assignment and connected call shows formatted difference."""
        base_time = timezone.now() - timedelta(hours=2)
        lead = Lead.objects.create(
            name="Lead A",
            mobile="9876543201",
            source=self.source,
            language=self.language,
            assigned_to=self.agent1,
            assigned_team=self.team,
        )
        # Create active assignment
        assignment = LeadAssignment.objects.create(
            lead=lead,
            agent=self.agent1,
            is_active=True,
        )
        # Manually set assigned_at to base_time
        LeadAssignment.objects.filter(id=assignment.id).update(assigned_at=base_time)

        # Create unconnected call at base_time + 10s (should be ignored)
        c0 = LeadCall.objects.create(
            lead=lead,
            agent=self.agent1,
            call_connected=False,
        )
        LeadCall.objects.filter(id=c0.id).update(placed_at=base_time + timedelta(seconds=10))

        # Create 1st connected call at base_time + 1 hour 5 seconds
        c1 = LeadCall.objects.create(
            lead=lead,
            agent=self.agent1,
            call_connected=True,
        )
        LeadCall.objects.filter(id=c1.id).update(placed_at=base_time + timedelta(hours=1, seconds=5))

        # Create 2nd connected call at base_time + 1 hour 30 mins (should not overwrite 1st)
        c2 = LeadCall.objects.create(
            lead=lead,
            agent=self.agent1,
            call_connected=True,
        )
        LeadCall.objects.filter(id=c2.id).update(placed_at=base_time + timedelta(hours=1, minutes=30))

        request = self.rf.get("/admin/leads/lead/")
        request.user = self.superuser

        qs = self.lead_admin.get_queryset(request)
        annotated_lead = qs.get(id=lead.id)

        display_val = self.lead_admin.first_call_time_diff_display(annotated_lead)
        self.assertEqual(display_val, "1h 0m 5s")

    def test_lead_without_calls_shows_dash(self):
        """Lead with active assignment but no calls returns '-'."""
        lead = Lead.objects.create(
            name="Lead No Calls",
            mobile="9876543202",
            source=self.source,
            language=self.language,
            assigned_to=self.agent1,
            assigned_team=self.team,
        )
        LeadAssignment.objects.create(
            lead=lead,
            agent=self.agent1,
            is_active=True,
        )

        request = self.rf.get("/admin/leads/lead/")
        request.user = self.superuser

        qs = self.lead_admin.get_queryset(request)
        annotated_lead = qs.get(id=lead.id)

        self.assertEqual(self.lead_admin.first_call_time_diff_display(annotated_lead), "-")

    def test_pure_agent_role_scoping(self):
        """Pure agent only computes diff against connected calls placed by themselves."""
        base_time = timezone.now() - timedelta(hours=3)
        lead = Lead.objects.create(
            name="Lead Scoped",
            mobile="9876543203",
            source=self.source,
            language=self.language,
            assigned_to=self.agent1,
            assigned_team=self.team,
        )
        assignment = LeadAssignment.objects.create(
            lead=lead,
            agent=self.agent1,
            is_active=True,
        )
        LeadAssignment.objects.filter(id=assignment.id).update(assigned_at=base_time)

        # Agent 2 placed a connected call earlier at base_time + 10m
        c_ag2 = LeadCall.objects.create(
            lead=lead,
            agent=self.agent2,
            call_connected=True,
        )
        LeadCall.objects.filter(id=c_ag2.id).update(placed_at=base_time + timedelta(minutes=10))

        # Agent 1 placed a connected call later at base_time + 45m
        c_ag1 = LeadCall.objects.create(
            lead=lead,
            agent=self.agent1,
            call_connected=True,
        )
        LeadCall.objects.filter(id=c_ag1.id).update(placed_at=base_time + timedelta(minutes=45))

        # When agent 1 views the lead:
        agent_req = self.rf.get("/admin/leads/lead/")
        agent_req.user = self.agent1

        agent_qs = self.lead_admin.get_queryset(agent_req)
        agent_lead = agent_qs.get(id=lead.id)
        # Agent 1 sees diff against their own call: 45m 0s
        self.assertEqual(self.lead_admin.first_call_time_diff_display(agent_lead), "45m 0s")

        # When superuser views the lead:
        admin_req = self.rf.get("/admin/leads/lead/")
        admin_req.user = self.superuser

        admin_qs = self.lead_admin.get_queryset(admin_req)
        admin_lead = admin_qs.get(id=lead.id)
        # Superuser sees earliest connected call overall: 10m 0s
        self.assertEqual(self.lead_admin.first_call_time_diff_display(admin_lead), "10m 0s")

    def test_export_includes_first_call_time_diff(self):
        """CSV export contains accurate '1st Call Time Diff' values."""
        base_time = timezone.now() - timedelta(hours=1)
        lead = Lead.objects.create(
            name="Lead Export Diff",
            mobile="9876543204",
            source=self.source,
            language=self.language,
            assigned_to=self.agent1,
            assigned_team=self.team,
        )
        assignment = LeadAssignment.objects.create(
            lead=lead,
            agent=self.agent1,
            is_active=True,
        )
        LeadAssignment.objects.filter(id=assignment.id).update(assigned_at=base_time)
        c_exp = LeadCall.objects.create(
            lead=lead,
            agent=self.agent1,
            call_connected=True,
        )
        LeadCall.objects.filter(id=c_exp.id).update(placed_at=base_time + timedelta(minutes=4, seconds=12))

        request = self.rf.get("/admin/leads/lead/export/")
        request.user = self.superuser

        response = self.lead_admin.export_leads_view(request)
        self.assertEqual(response.status_code, 200)

        content = b"".join(response.streaming_content).decode("utf-8-sig")
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)

        headers = rows[0]
        self.assertIn("1st Call Time Diff", headers)
        diff_col_idx = headers.index("1st Call Time Diff")

        # Find our lead row
        lead_row = next(r for r in rows[1:] if r[0] == lead.lead_code)
        self.assertEqual(lead_row[diff_col_idx], "4m 12s")
