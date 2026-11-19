import json
from django.contrib.auth import get_user_model
from django.test import TestCase, RequestFactory
from django.urls import reverse

from apps.main.models import UserAdminListPreference
from apps.leads.admin import LeadCallAdmin
from apps.leads.models import LeadCall

User = get_user_model()


class UserAdminListPreferenceTestCase(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.user = User.objects.create_user(
            email="pref_test_user@example.com",
            name="Preference Test User",
            is_staff=True,
        )
        self.admin = LeadCallAdmin(LeadCall, None)

    def test_create_user_admin_list_preference(self):
        pref = UserAdminListPreference.objects.create(
            user=self.user,
            scope="leads.leadcall",
            columns=["id", "agent", "status"],
            column_widths={"status": 150},
        )
        self.assertEqual(pref.scope, "leads.leadcall")
        self.assertEqual(pref.columns, ["id", "agent", "status"])
        self.assertEqual(pref.column_widths, {"status": 150})
        self.assertIn("leads.leadcall", str(pref))

    def test_unique_together_user_and_scope(self):
        UserAdminListPreference.objects.create(
            user=self.user,
            scope="leads.leadcall",
            columns=["id"],
        )
        with self.assertRaises(Exception):
            UserAdminListPreference.objects.create(
                user=self.user,
                scope="leads.leadcall",
                columns=["vendor"],
            )

    def test_default_list_display_when_no_preference(self):
        request = self.factory.get("/admin/leads/leadcall/")
        request.user = self.user
        display = self.admin.get_list_display(request)
        self.assertEqual(display, self.admin.list_display)

    def test_custom_list_display_when_preference_saved(self):
        UserAdminListPreference.objects.create(
            user=self.user,
            scope="leads.leadcall",
            columns=["agent", "status", "placed_at"],
        )
        request = self.factory.get("/admin/leads/leadcall/")
        request.user = self.user
        display = self.admin.get_list_display(request)
        self.assertEqual(display, ("agent", "status", "placed_at"))

    def test_save_column_preferences_endpoint(self):
        request = self.factory.post(
            "/admin/leads/leadcall/column-preferences/",
            data=json.dumps({"columns": ["status", "agent", "id"], "column_widths": {"status": 120}}),
            content_type="application/json",
        )
        request.user = self.user
        response = self.admin.column_preferences_view(request)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertTrue(data["ok"])
        self.assertEqual(data["columns"], ["status", "agent", "id"])
        self.assertEqual(data["column_widths"], {"status": 120})

        # Verify DB entry created
        pref = UserAdminListPreference.objects.get(user=self.user, scope="leads.leadcall")
        self.assertEqual(pref.columns, ["status", "agent", "id"])
        self.assertEqual(pref.column_widths, {"status": 120})

    def test_reset_column_preferences_endpoint(self):
        UserAdminListPreference.objects.create(
            user=self.user,
            scope="leads.leadcall",
            columns=["status"],
        )
        request = self.factory.post(
            "/admin/leads/leadcall/column-preferences/",
            data=json.dumps({"reset": True}),
            content_type="application/json",
        )
        request.user = self.user
        response = self.admin.column_preferences_view(request)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content)
        self.assertTrue(data["ok"])
        self.assertTrue(data["is_default"])

        # Verify DB entry deleted
        self.assertFalse(
            UserAdminListPreference.objects.filter(user=self.user, scope="leads.leadcall").exists()
        )

    def test_changelist_template_renders_column_chooser(self):
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        response = self.client.get("/admin/leads/leadcall/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "leadcall-column-preferences-root")
        self.assertContains(response, "Columns")
        self.assertContains(response, "user_column_preferences")


