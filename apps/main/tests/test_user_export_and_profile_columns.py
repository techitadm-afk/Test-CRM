import csv
import io
from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied
from django.test import RequestFactory, TestCase
from django.utils import timezone

from apps.main.admin import UserAdmin
from apps.main.models import AgentProfile, Grade, Team

User = get_user_model()


class UserExportAndProfileColumnsTestCase(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.site = AdminSite()

        self.superuser = User.objects.create_superuser(
            email="superadmin_user_test@example.com",
            name="Super Admin User Test",
            password="password123",
        )
        self.staff_user = User.objects.create_user(
            email="staff_user_test@example.com",
            name="Staff User Test",
            password="password123",
            is_staff=True,
        )
        self.unauth_user = User.objects.create_user(
            email="unauth_user_test@example.com",
            name="Unauth User Test",
            password="password123",
        )

        self.agent_group, _ = Group.objects.get_or_create(name="Agent")
        self.tl_group, _ = Group.objects.get_or_create(name="Team Leader")

        self.grade_g1, _ = Grade.objects.get_or_create(code="G1_WFO", defaults={"max_active_leads": 10})
        self.team_alpha = Team.objects.create(name="Alpha Team")

        # User 1: Has AgentProfile and belongs to Agent group
        self.user_with_profile = User.objects.create_user(
            email="agent_with_profile@example.com",
            name="Alice Agent",
            password="password123",
        )
        self.user_with_profile.groups.add(self.agent_group)
        self.profile = AgentProfile.objects.create(
            user=self.user_with_profile,
            agent_id="AGT-USR-001",
            mobile="9876543210",
            grade=self.grade_g1,
            team=self.team_alpha,
            is_online=True,
        )

        # User 2: No AgentProfile
        self.user_without_profile = User.objects.create_user(
            email="user_no_profile@example.com",
            name="Bob NoProfile",
            password="password123",
        )

        self.admin = UserAdmin(User, self.site)

    def test_list_display_and_helpers(self):
        """Verify list_display contains grade_display and team_display, and helpers return correct values."""
        self.assertIn("grade_display", self.admin.list_display)
        self.assertIn("team_display", self.admin.list_display)

        # With profile
        self.assertEqual(self.admin.grade_display(self.user_with_profile), "G1_WFO")
        self.assertEqual(self.admin.team_display(self.user_with_profile), "Alpha Team")

        # Without profile
        self.assertEqual(self.admin.grade_display(self.user_without_profile), "-")
        self.assertEqual(self.admin.team_display(self.user_without_profile), "-")

    def test_changelist_view_context_urls_superuser(self):
        """Verify changelist_view includes user_export_url and changelist base url for superuser."""
        request = self.rf.get("/admin/main/user/")
        request.user = self.superuser

        response = self.admin.changelist_view(request)
        self.assertEqual(response.status_code, 200)
        self.assertIn("user_export_url", response.context_data)
        self.assertIn("user_changelist_base_url", response.context_data)
        self.assertIsNotNone(response.context_data["user_export_url"])
        self.assertTrue(response.context_data["user_export_url"].endswith("/admin/main/user/export/"))

    def test_changelist_view_context_urls_staff_with_view_perm(self):
        """Verify changelist_view includes export URL when staff user has view_user permission."""
        perm = Permission.objects.get(codename="view_user", content_type__app_label="main")
        self.staff_user.user_permissions.add(perm)
        self.staff_user = User.objects.get(pk=self.staff_user.pk)

        request = self.rf.get("/admin/main/user/")
        request.user = self.staff_user

        response = self.admin.changelist_view(request)
        self.assertEqual(response.status_code, 200)
        self.assertIsNotNone(response.context_data["user_export_url"])

    def test_changelist_view_context_urls_unauthorized(self):
        """Verify changelist_view raises PermissionDenied when user lacks permissions."""
        request = self.rf.get("/admin/main/user/")
        request.user = self.unauth_user

        with self.assertRaises(PermissionDenied):
            self.admin.changelist_view(request)

    def test_export_users_view_superuser(self):
        """Verify export_users_view streams CSV with correct headers and data for superuser."""
        request = self.rf.get("/admin/main/user/export/")
        request.user = self.superuser

        response = self.admin.export_users_view(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("attachment; filename=", response["Content-Disposition"])
        self.assertEqual(response["X-Export-Mode"], "streaming-csv")

        content = b"".join(response.streaming_content).decode("utf-8-sig")
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)

        self.assertGreaterEqual(len(rows), 3)
        headers = rows[0]
        expected_headers = [
            "ID",
            "Name",
            "Email",
            "Grade",
            "Team",
            "Mobile",
            "Role / Groups",
            "Active Status",
            "Staff Status",
            "Superuser Status",
            "Last Login",
            "Created At",
        ]
        self.assertEqual(headers, expected_headers)

        # Check user with profile row
        user_1_row = [r for r in rows[1:] if r[2] == "agent_with_profile@example.com"][0]
        self.assertEqual(user_1_row[1], "Alice Agent")
        self.assertEqual(user_1_row[3], "G1_WFO")
        self.assertEqual(user_1_row[4], "Alpha Team")
        self.assertEqual(user_1_row[5], "9876543210")
        self.assertEqual(user_1_row[6], "Agent")
        self.assertEqual(user_1_row[7], "Yes")

        # Check user without profile row
        user_2_row = [r for r in rows[1:] if r[2] == "user_no_profile@example.com"][0]
        self.assertEqual(user_2_row[1], "Bob NoProfile")
        self.assertEqual(user_2_row[3], "-")
        self.assertEqual(user_2_row[4], "-")
        self.assertEqual(user_2_row[5], "-")

    def test_export_users_view_with_selection(self):
        """Verify export_users_view only exports selected users when 'e' param is passed."""
        request = self.rf.get(f"/admin/main/user/export/?e={self.user_with_profile.id}")
        request.user = self.superuser

        response = self.admin.export_users_view(request)
        self.assertEqual(response.status_code, 200)

        content = b"".join(response.streaming_content).decode("utf-8-sig")
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)

        self.assertEqual(len(rows), 2)  # Header + 1 selected user
        self.assertEqual(rows[1][2], "agent_with_profile@example.com")

    def test_export_to_csv_action(self):
        """Verify export_to_csv action exports selected queryset to CSV."""
        request = self.rf.post("/admin/main/user/", {"action": "export_to_csv"})
        request.user = self.superuser
        queryset = User.objects.filter(id=self.user_with_profile.id)

        response = self.admin.export_to_csv(request, queryset)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")

        content = b"".join(response.streaming_content).decode("utf-8-sig")
        reader = csv.reader(io.StringIO(content))
        rows = list(reader)

        self.assertEqual(len(rows), 2)  # Header + 1 selected user
        self.assertEqual(rows[1][2], "agent_with_profile@example.com")

    def test_export_unauthorized_user_forbidden(self):
        """Verify unauthorized user receives 403 from export endpoint."""
        request = self.rf.get("/admin/main/user/export/")
        request.user = self.unauth_user

        response = self.admin.export_users_view(request)
        self.assertEqual(response.status_code, 403)

    def test_export_to_csv_action_unauthorized_denied(self):
        """Verify unauthorized user attempting export_to_csv action raises PermissionDenied."""
        request = self.rf.post("/admin/main/user/", {"action": "export_to_csv"})
        request.user = self.unauth_user
        queryset = User.objects.all()

        with self.assertRaises(PermissionDenied):
            self.admin.export_to_csv(request, queryset)
