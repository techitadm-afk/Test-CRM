import csv
import io
from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TestCase
from django.utils import timezone

from apps.main.admin import AgentProfileAdmin
from apps.main.models import AgentLanguage, AgentProfile, Grade, Team

User = get_user_model()


class AgentProfileExportTestCase(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.site = AdminSite()

        self.superuser = User.objects.create_superuser(
            email="superadmin_export@example.com",
            name="Super Admin Export",
            password="password123",
        )
        self.staff_user = User.objects.create_user(
            email="staff_export@example.com",
            name="Staff Export",
            password="password123",
            is_staff=True,
        )
        self.unauth_user = User.objects.create_user(
            email="unauth_export@example.com",
            name="Unauth Export",
            password="password123",
        )

        self.agent_user_1 = User.objects.create_user(
            email="agent1@example.com",
            name="Alice Smith",
            password="password123",
        )
        self.agent_user_2 = User.objects.create_user(
            email="agent2@example.com",
            name="Bob Jones",
            password="password123",
        )

        self.grade_g1, _ = Grade.objects.get_or_create(code="G1_WFO", defaults={"max_active_leads": 10})
        self.grade_g2, _ = Grade.objects.get_or_create(code="G2", defaults={"max_active_leads": 20})
        self.team_alpha = Team.objects.create(name="Alpha Team")
        self.team_beta = Team.objects.create(name="Beta Team")

        self.lang_en = AgentLanguage.objects.create(name="English")
        self.lang_hi = AgentLanguage.objects.create(name="Hindi")

        self.profile_1 = AgentProfile.objects.create(
            user=self.agent_user_1,
            agent_id="AGT-001",
            mobile="9876543210",
            grade=self.grade_g1,
            team=self.team_alpha,
            is_online=True,
            is_accepting_leads=True,
            last_active_at=timezone.now(),
        )
        self.profile_1.languages.add(self.lang_en, self.lang_hi)

        self.profile_2 = AgentProfile.objects.create(
            user=self.agent_user_2,
            agent_id="AGT-002",
            mobile="9123456780",
            grade=self.grade_g2,
            team=self.team_beta,
            is_online=False,
            is_accepting_leads=False,
            last_active_at=None,
        )
        self.profile_2.languages.add(self.lang_en)

        self.admin = AgentProfileAdmin(AgentProfile, self.site)

    def test_changelist_view_context_urls_superuser(self):
        """Verify changelist_view includes agent_profile_export_url and changelist base url for superuser."""
        request = self.rf.get("/admin/main/agentprofile/")
        request.user = self.superuser

        response = self.admin.changelist_view(request)
        self.assertEqual(response.status_code, 200)
        self.assertIn("agent_profile_export_url", response.context_data)
        self.assertIn("agent_profile_changelist_base_url", response.context_data)
        self.assertIsNotNone(response.context_data["agent_profile_export_url"])
        self.assertTrue(response.context_data["agent_profile_export_url"].endswith("/admin/main/agentprofile/export/"))

    def test_changelist_view_context_urls_staff_with_view_perm(self):
        """Verify changelist_view includes export URL when staff user has view_agentprofile permission."""
        perm = Permission.objects.get(codename="view_agentprofile", content_type__app_label="main")
        self.staff_user.user_permissions.add(perm)
        self.staff_user = User.objects.get(pk=self.staff_user.pk)

        request = self.rf.get("/admin/main/agentprofile/")
        request.user = self.staff_user

        response = self.admin.changelist_view(request)
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.context_data["agent_profile_export_url"])

    def test_changelist_view_context_urls_unauthorized(self):
        """Verify changelist_view raises PermissionDenied when user lacks permissions."""
        request = self.rf.get("/admin/main/agentprofile/")
        request.user = self.unauth_user

        with self.assertRaises(PermissionDenied):
            self.admin.changelist_view(request)

    def test_export_agent_profiles_view_superuser(self):
        """Verify export_agent_profiles_view streams CSV with correct headers and data for superuser."""
        request = self.rf.get("/admin/main/agentprofile/export/")
        request.user = self.superuser

        response = self.admin.export_agent_profiles_view(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("attachment; filename=", response["Content-Disposition"])
        self.assertEqual(response["X-Export-Mode"], "streaming-csv")

        content = b"".join(response.streaming_content).decode("utf-8-sig")
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)

        self.assertGreaterEqual(len(rows), 3)  # Header + 2 agent profiles
        headers = rows[0]
        expected_headers = [
            "Agent ID",
            "Name",
            "Email",
            "Mobile",
            "Grade",
            "Team",
            "Languages",
            "Is Online",
            "Accepting Leads",
            "Last Active At",
            "Created At",
        ]
        self.assertEqual(headers, expected_headers)

        # Check profile_1 row
        profile_1_row = [r for r in rows[1:] if r[0] == "AGT-001"][0]
        self.assertEqual(profile_1_row[1], "Alice Smith")
        self.assertEqual(profile_1_row[2], "agent1@example.com")
        self.assertEqual(profile_1_row[3], "9876543210")
        self.assertEqual(profile_1_row[4], "G1_WFO")
        self.assertEqual(profile_1_row[5], "Alpha Team")
        self.assertEqual(profile_1_row[6], "English, Hindi")
        self.assertEqual(profile_1_row[7], "Yes")
        self.assertEqual(profile_1_row[8], "Yes")
        self.assertNotEqual(profile_1_row[9], "-")

        # Check profile_2 row
        profile_2_row = [r for r in rows[1:] if r[0] == "AGT-002"][0]
        self.assertEqual(profile_2_row[1], "Bob Jones")
        self.assertEqual(profile_2_row[2], "agent2@example.com")
        self.assertEqual(profile_2_row[3], "9123456780")
        self.assertEqual(profile_2_row[4], "G2")
        self.assertEqual(profile_2_row[5], "Beta Team")
        self.assertEqual(profile_2_row[6], "English")
        self.assertEqual(profile_2_row[7], "No")
        self.assertEqual(profile_2_row[8], "No")
        self.assertEqual(profile_2_row[9], "-")

    def test_export_agent_profiles_view_with_selection(self):
        """Verify export_agent_profiles_view only exports selected profiles when 'e' param is passed."""
        request = self.rf.get(f"/admin/main/agentprofile/export/?e={self.profile_1.id}")
        request.user = self.superuser

        response = self.admin.export_agent_profiles_view(request)
        self.assertEqual(response.status_code, 200)

        content = b"".join(response.streaming_content).decode("utf-8-sig")
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)

        self.assertEqual(len(rows), 2)  # Header + 1 profile
        self.assertEqual(rows[1][0], "AGT-001")

    def test_export_to_csv_action(self):
        """Verify export_to_csv action exports selected queryset to CSV."""
        request = self.rf.post("/admin/main/agentprofile/", {"action": "export_to_csv"})
        request.user = self.superuser
        queryset = AgentProfile.objects.filter(id=self.profile_1.id)

        response = self.admin.export_to_csv(request, queryset)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")

        content = b"".join(response.streaming_content).decode("utf-8-sig")
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)

        self.assertEqual(len(rows), 2)  # Header + 1 profile
        self.assertEqual(rows[1][0], "AGT-001")

    def test_export_unauthorized_user_forbidden(self):
        """Verify unauthorized user receives 403 from export endpoint."""
        request = self.rf.get("/admin/main/agentprofile/export/")
        request.user = self.unauth_user

        response = self.admin.export_agent_profiles_view(request)
        self.assertEqual(response.status_code, 403)

    def test_export_to_csv_action_unauthorized_denied(self):
        """Verify unauthorized user attempting export_to_csv action raises PermissionDenied."""
        request = self.rf.post("/admin/main/agentprofile/", {"action": "export_to_csv"})
        request.user = self.unauth_user
        queryset = AgentProfile.objects.all()

        with self.assertRaises(PermissionDenied):
            self.admin.export_to_csv(request, queryset)
