import csv
import io
from django.contrib.auth import get_user_model
from django.test import RequestFactory, TestCase
from django.utils import timezone

from apps.leads.admin import LeadAdmin
from apps.leads.models import Lead, LeadListPreference, DEFAULT_LIST_DISPLAY
from apps.main.models import Team, AgentProfile, AgentSource, AgentLanguage, Grade

User = get_user_model()


class LeadExportTestCase(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.superuser = User.objects.create_superuser(
            email="admin_export@example.com",
            name="Admin Export",
            password="password",
        )
        self.agent = User.objects.create_user(
            email="agent_export@example.com",
            name="Agent Export",
            password="password",
        )
        self.grade, _ = Grade.objects.get_or_create(code="G1_WFO", defaults={"max_active_leads": 10})
        self.source = AgentSource.objects.create(name="Google Ads")
        self.language = AgentLanguage.objects.create(name="English")
        self.team = Team.objects.create(name="Alpha Team")
        AgentProfile.objects.create(user=self.agent, team=self.team, grade=self.grade)

        self.lead = Lead.objects.create(
            name="John Doe",
            mobile="9876543210",
            email="john@example.com",
            ark_account_id="ARK-1001",
            account_open_date=timezone.now(),
            source=self.source,
            language=self.language,
            assigned_to=self.agent,
            assigned_team=self.team,
            status="Open",
        )

    def test_export_contains_all_table_list_display_columns(self):
        """Verify that export CSV contains all 20 table list showcase data columns."""
        lead_admin = LeadAdmin(Lead, None)
        request = self.rf.get("/admin/leads/lead/export/")
        request.user = self.superuser

        response = lead_admin.export_leads_view(request)
        self.assertEqual(response.status_code, 200)

        # Parse CSV output
        content = b"".join(response.streaming_content).decode("utf-8-sig")
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)

        self.assertGreaterEqual(len(rows), 2)
        headers = rows[0]

        expected_headers = [
            "Lead ID",
            "Name",
            "Account ID",
            "Account Open Date",
            "Source",
            "Language",
            "Lead Assigned To",
            "Team",
            "Assignment Date",
            "1st Call Time Diff",
            "Team Leader",
            "Previous Agent",
            "Assignment Rule",
            "Assignable",
            "Creation Date",
            "Status",
            "FTD Amount",
            "FTD Date",
            "Call Attempts",
            "Last Called At",
            "Remark (Latest)",
        ]

        self.assertEqual(headers, expected_headers)

        # Verify data row values
        data_row = rows[1]
        self.assertEqual(data_row[0], self.lead.lead_code)
        self.assertEqual(data_row[1], "John Doe")
        self.assertEqual(data_row[2], "ARK-1001")
        self.assertEqual(data_row[4], "Google Ads")
        self.assertEqual(data_row[5], "English")
        self.assertEqual(data_row[6], str(self.agent))
        self.assertEqual(data_row[7], "Alpha Team")
        self.assertEqual(data_row[9], "-")  # 1st Call Time Diff is "-" when no connected call
        self.assertEqual(data_row[15], "Open")

    def test_export_ignores_ui_column_preference_hiding(self):
        """Verify that hiding columns in UI LeadListPreference does NOT exclude them from export."""
        LeadListPreference.objects.create(
            user=self.superuser,
            columns=["lead_id_display", "name"],
        )

        lead_admin = LeadAdmin(Lead, None)
        request = self.rf.get("/admin/leads/lead/export/")
        request.user = self.superuser

        response = lead_admin.export_leads_view(request)
        self.assertEqual(response.status_code, 200)

        content = b"".join(response.streaming_content).decode("utf-8-sig")
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)
        headers = rows[0]

        self.assertEqual(len(headers), 21)
        self.assertIn("Team", headers)
        self.assertIn("1st Call Time Diff", headers)
        self.assertIn("Previous Agent", headers)
        self.assertIn("Last Called At", headers)
