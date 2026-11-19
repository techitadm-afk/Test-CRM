import csv
import io
from django.contrib.auth import get_user_model
from django.contrib.admin.sites import AdminSite
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TestCase
from django.utils import timezone

from apps.leads.admin import LeadCallAdmin
from apps.leads.models import Lead, LeadCall
from apps.main.models import Team, AgentProfile, Grade

User = get_user_model()


class LeadCallExportAndFiltersTestCase(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.site = AdminSite()

        self.superuser = User.objects.create_superuser(
            email="admin_call_export@example.com",
            name="Admin Call Export",
            password="password",
        )
        self.agent = User.objects.create_user(
            email="agent_call_export@example.com",
            name="Agent Call Export",
            password="password",
        )
        self.other_agent = User.objects.create_user(
            email="other_call_export@example.com",
            name="Other Agent",
            password="password",
        )

        self.grade, _ = Grade.objects.get_or_create(code="G1_WFO", defaults={"max_active_leads": 10})
        self.team = Team.objects.create(name="Alpha Call Team")
        AgentProfile.objects.create(user=self.agent, team=self.team, grade=self.grade)

        self.lead = Lead.objects.create(
            name="Lead Call Target",
            mobile="9876543210",
            email="target@example.com",
            ark_account_id="ARK-CALL-100",
            status="Open",
        )

        self.call_1 = LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent,
            vendor="Exotel",
            status="Completed",
            is_outgoing=True,
            outbound_sec=120,
            inbound_sec=0,
            call_connected=True,
            call_remark="Productive call",
            call_source="manual",
            ref_id="REF-1001",
            call_id="CID-1001",
            placed_at=timezone.now(),
        )

        self.call_2 = LeadCall.objects.create(
            lead=self.lead,
            agent=self.other_agent,
            vendor="Knowlarity",
            status="No Answer",
            is_outgoing=True,
            outbound_sec=0,
            inbound_sec=0,
            call_connected=False,
            call_remark="No answer from customer",
            call_source="failed_ftd",
            ref_id="REF-1002",
            call_id="CID-1002",
            placed_at=timezone.now(),
        )

        self.lead_call_admin = LeadCallAdmin(LeadCall, self.site)

    def test_changelist_view_context_urls(self):
        """Verify changelist_view includes lead_call_export_url and lead_call_changelist_base_url."""
        request = self.rf.get("/admin/leads/leadcall/")
        request.user = self.superuser

        response = self.lead_call_admin.changelist_view(request)
        self.assertEqual(response.status_code, 200)
        self.assertIn("lead_call_export_url", response.context_data)
        self.assertIn("lead_call_changelist_base_url", response.context_data)
        self.assertIsNotNone(response.context_data["lead_call_export_url"])

    def test_export_calls_view_superuser(self):
        """Verify export_calls_view streams CSV with correct headers and data for superuser."""
        request = self.rf.get("/admin/leads/leadcall/export/")
        request.user = self.superuser

        response = self.lead_call_admin.export_calls_view(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("attachment; filename=", response["Content-Disposition"])

        content = b"".join(response.streaming_content).decode("utf-8-sig")
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)

        self.assertGreaterEqual(len(rows), 3)  # Header + 2 data rows
        headers = rows[0]

        expected_headers = [
            "Call ID", "Lead Code", "Lead Name", "Account ID", "Agent", "Vendor",
            "Status", "Direction", "Outbound Sec", "Inbound Sec",
            "Call Connected", "Call Remark", "Call Source", "Ref ID", "Unique Call ID",
            "Placed At", "Ended At", "Read By Auditor", "Auditor Commented",
            "Team Leader Commented", "Manager Commented", "Superadmin Commented"
        ]
        self.assertEqual(headers, expected_headers)

        # Check call_1 data
        call_1_row = [r for r in rows[1:] if r[0] == str(self.call_1.id)][0]
        self.assertEqual(call_1_row[1], self.lead.lead_code)
        self.assertEqual(call_1_row[2], "Lead Call Target")
        self.assertEqual(call_1_row[3], "ARK-CALL-100")
        self.assertEqual(call_1_row[4], str(self.agent.name or self.agent.email))
        self.assertEqual(call_1_row[5], "Exotel")
        self.assertEqual(call_1_row[6], "Completed")
        self.assertEqual(call_1_row[7], "Outbound")
        self.assertEqual(call_1_row[8], "120")
        self.assertEqual(call_1_row[10], "Yes")
        self.assertEqual(call_1_row[11], "Productive call")
        self.assertEqual(call_1_row[13], "REF-1001")
        self.assertEqual(call_1_row[14], "CID-1001")

    def test_export_calls_view_with_selection(self):
        """Verify export_calls_view only exports selected call IDs when 'e' parameter is passed."""
        request = self.rf.get(f"/admin/leads/leadcall/export/?e={self.call_1.id}")
        request.user = self.superuser

        response = self.lead_call_admin.export_calls_view(request)
        self.assertEqual(response.status_code, 200)

        content = b"".join(response.streaming_content).decode("utf-8-sig")
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)

        self.assertEqual(len(rows), 2)  # Header + 1 selected row
        self.assertEqual(rows[1][0], str(self.call_1.id))

    def test_export_to_csv_action(self):
        """Verify export_to_csv action exports selected queryset to CSV."""
        request = self.rf.post("/admin/leads/leadcall/", {"action": "export_to_csv"})
        request.user = self.superuser
        queryset = LeadCall.objects.filter(id=self.call_1.id)

        response = self.lead_call_admin.export_to_csv(request, queryset)
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response["Content-Type"])

        content = response.content.decode("utf-8-sig")
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)

        self.assertEqual(len(rows), 2)  # Header + 1 row
        self.assertEqual(rows[1][0], str(self.call_1.id))

    def test_export_unauthorized_user(self):
        """Verify unauthorized user cannot access export_calls_view."""
        unauth_user = User.objects.create_user(
            email="no_perm@example.com",
            name="No Perm",
            password="password",
        )
        request = self.rf.get("/admin/leads/leadcall/export/")
        request.user = unauth_user

        response = self.lead_call_admin.export_calls_view(request)
        self.assertEqual(response.status_code, 403)
