import json
from django.test import TestCase
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import Group
from django.urls import reverse

from apps.leads.admin import LeadAdmin
from apps.leads.models import (
    Lead,
    LeadListPreference,
    LeadColumnPermission,
    get_allowed_columns_for_user,
    DEFAULT_LIST_DISPLAY,
)
from apps.main.models import User


class FakeRequest:
    def __init__(self, user):
        self.user = user
        self.GET = {}
        self.method = "GET"


class LeadColumnPermissionsTest(TestCase):
    """Test suite for super admin controlled lead columns."""

    def setUp(self):
        super().setUp()
        self.site = AdminSite()
        self.admin = LeadAdmin(Lead, self.site)

        # Create standard groups
        self.agent_group = Group.objects.create(name="Agent")
        self.tl_group = Group.objects.create(name="Team Leader")
        self.manager_group = Group.objects.create(name="Manager")

        # Create users
        self.agent_user = User.objects.create_user(
            email="agent@example.com", name="Agent User", password="password123", is_staff=True
        )
        self.agent_user.groups.add(self.agent_group)

        self.tl_user = User.objects.create_user(
            email="tl@example.com", name="TL User", password="password123", is_staff=True
        )
        self.tl_user.groups.add(self.tl_group)

        self.manager_user = User.objects.create_user(
            email="manager@example.com", name="Manager User", password="password123", is_staff=True
        )
        self.manager_user.groups.add(self.manager_group)

        self.superuser = User.objects.create_superuser(
            email="admin@example.com", name="Admin User", password="password123"
        )

    def test_default_fallback_without_db_records(self):
        """Without any LeadColumnPermission records, users fallback to standard defaults."""
        # Superuser gets DEFAULT_LIST_DISPLAY
        self.assertEqual(
            get_allowed_columns_for_user(self.superuser),
            list(DEFAULT_LIST_DISPLAY),
        )

        # Agent gets DEFAULT_LIST_DISPLAY
        self.assertEqual(
            get_allowed_columns_for_user(self.agent_user),
            list(DEFAULT_LIST_DISPLAY),
        )

        # Team leader gets DEFAULT_LIST_DISPLAY
        self.assertEqual(
            get_allowed_columns_for_user(self.tl_user),
            list(DEFAULT_LIST_DISPLAY),
        )

    def test_custom_allowed_columns_role_restriction(self):
        """When LeadColumnPermission exists, users of that role are restricted to it."""
        # Restrict agents to only 'lead_id_display' and 'name'
        LeadColumnPermission.objects.create(
            group=self.agent_group, allowed_columns=["lead_id_display", "name"]
        )

        # Agent allowed columns should be exactly the configured subset
        self.assertEqual(
            get_allowed_columns_for_user(self.agent_user),
            ["lead_id_display", "name"],
        )

        # Verify get_list_display reflects this for agents
        req = FakeRequest(self.agent_user)
        list_display = self.admin.get_list_display(req)
        self.assertEqual(list(list_display), ["lead_id_display", "name"])

        # Other roles are unaffected (fall back to their standard default)
        self.assertEqual(
            get_allowed_columns_for_user(self.tl_user),
            list(DEFAULT_LIST_DISPLAY),
        )

    def test_user_saved_columns_subset_intersection(self):
        """User-level column preference must be a subset of the role's allowed columns."""
        # Admin allows: lead_id_display, name, status, language
        LeadColumnPermission.objects.create(
            group=self.agent_group,
            allowed_columns=["lead_id_display", "name", "status", "language"],
        )

        # User saves: name, status, ftd_amount_display (not allowed), language
        pref = LeadListPreference.objects.create(
            user=self.agent_user,
            columns=["name", "status", "ftd_amount_display", "language"],
        )

        # The clean/save logic should strip non-allowed columns
        pref.refresh_from_db()
        self.assertEqual(pref.columns, ["name", "status", "language"])

        # get_list_display should return exactly the intersected subset
        req = FakeRequest(self.agent_user)
        list_display = self.admin.get_list_display(req)
        self.assertEqual(list(list_display), ["name", "status", "language"])

    def test_save_preferences_enforces_subset(self):
        """Save API endpoint filters out columns not allowed by the admin."""
        # Admin allows: lead_id_display, name
        LeadColumnPermission.objects.create(
            group=self.agent_group, allowed_columns=["lead_id_display", "name"]
        )

        # Simulate column preferences save endpoint POST request
        self.client.force_login(self.agent_user)
        url = reverse("admin:leads_lead_column_preferences")
        payload = {
            "columns": ["lead_id_display", "name", "status"],
            "column_widths": {"lead_id_display": 150, "status": 200},
        }
        response = self.client.post(
            url, json.dumps(payload), content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)

        # Verify response only includes allowed columns and widths
        resp_data = response.json()
        self.assertEqual(resp_data["columns"], ["lead_id_display", "name"])
        self.assertEqual(resp_data["column_widths"], {"lead_id_display": 150})

        # Verify database record
        pref = LeadListPreference.objects.get(user=self.agent_user)
        self.assertEqual(pref.columns, ["lead_id_display", "name"])
        self.assertEqual(pref.column_widths, {"lead_id_display": 150})

    def test_empty_allowed_columns_means_everything_visible(self):
        """If LeadColumnPermission has no columns (empty list), everything is visible by default."""
        LeadColumnPermission.objects.create(group=self.agent_group, allowed_columns=[])

        # Agent should see all DEFAULT_LIST_DISPLAY columns
        self.assertEqual(
            get_allowed_columns_for_user(self.agent_user),
            list(DEFAULT_LIST_DISPLAY),
        )

    def test_inactive_lead_column_permission_ignored(self):
        """If LeadColumnPermission is marked as is_active=False, it is ignored and user falls back to defaults."""
        LeadColumnPermission.objects.create(
            group=self.agent_group,
            allowed_columns=["lead_id_display", "name"],
            is_active=False
        )

        # Agent should see all DEFAULT_LIST_DISPLAY columns since the permission rule is inactive
        self.assertEqual(
            get_allowed_columns_for_user(self.agent_user),
            list(DEFAULT_LIST_DISPLAY),
        )

    def test_new_form_initializes_with_all_columns_selected(self):
        """When instantiating LeadColumnPermissionForm without an instance, all columns are selected by default."""
        from apps.leads.admin import LeadColumnPermissionForm
        form = LeadColumnPermissionForm()
        self.assertEqual(
            form.fields["allowed_columns_select"].initial,
            list(DEFAULT_LIST_DISPLAY)
        )

    def test_dynamic_filter_fields_restricted_by_allowed_columns(self):
        """Dynamic filter fields are restricted to correspond only to the allowed columns."""
        # Setup Group-level allowed columns to only 'lead_id_display' and 'name'
        LeadColumnPermission.objects.create(
            group=self.agent_group, allowed_columns=["lead_id_display", "name"]
        )

        req = FakeRequest(self.agent_user)
        allowed_filters = self.admin._allowed_filter_fields_for_request(req)
        self.assertEqual(set(allowed_filters), {"id", "name"})

    def test_dynamic_filter_fields_not_restricted_by_user_preferences(self):
        """Dynamic filter fields are not restricted by user-level list column preferences."""
        # Setup Group-level allowed columns: lead_id_display, name, status
        LeadColumnPermission.objects.create(
            group=self.agent_group, allowed_columns=["lead_id_display", "name", "status"]
        )

        # Setup User-level saved preference to only: name
        LeadListPreference.objects.create(
            user=self.agent_user,
            columns=["name"]
        )

        req = FakeRequest(self.agent_user)
        allowed_filters = self.admin._allowed_filter_fields_for_request(req)
        # Should allow all allowed columns' filters, not just the one in user preference
        self.assertEqual(set(allowed_filters), {"id", "name", "status"})

    def test_save_preferences_matching_role_default_deletes_preference(self):
        """Saving preferences that match the role's allowed columns with no custom widths deletes the preference record."""
        # Admin allows: lead_id_display, name
        LeadColumnPermission.objects.create(
            group=self.agent_group, allowed_columns=["lead_id_display", "name"]
        )

        # Create an existing preference record first
        LeadListPreference.objects.create(
            user=self.agent_user,
            columns=["name"]
        )

        self.client.force_login(self.agent_user)
        url = reverse("admin:leads_lead_column_preferences")
        payload = {
            "columns": ["lead_id_display", "name"],
            "column_widths": {},
        }
        response = self.client.post(
            url, json.dumps(payload), content_type="application/json"
        )
        self.assertEqual(response.status_code, 200)

        # Verify response indicates it is now default
        resp_data = response.json()
        self.assertTrue(resp_data["is_default"])
        self.assertEqual(resp_data["columns"], ["lead_id_display", "name"])

        # Verify database record was deleted
        self.assertFalse(LeadListPreference.objects.filter(user=self.agent_user).exists())

    def test_column_permission_form_includes_first_call_time_diff(self):
        """LeadColumnPermissionForm choices include 'first_call_time_diff_display' with label '1st Call Time Diff'."""
        from apps.leads.admin import LeadColumnPermissionForm
        form = LeadColumnPermissionForm()
        choices = dict(form.fields["allowed_columns_select"].choices)
        self.assertIn("first_call_time_diff_display", choices)
        self.assertEqual(choices["first_call_time_diff_display"], "1st Call Time Diff")

    def test_agent_lead_view_excludes_created_at_and_hidden_fields(self):
        """Agent lead change/detail view (get_fields) excludes created_at, mobile, email, and marketing fields."""
        req = FakeRequest(self.agent_user)
        fields = self.admin.get_fields(req)
        hidden_expected = {
            "created_at",
            "mobile",
            "email",
            "ad_name",
            "ad_set_name",
            "campaign_name",
            "campaign_placement",
            "dynamic_data",
            "event_id",
        }
        for hidden in hidden_expected:
            self.assertNotIn(hidden, fields, f"Field '{hidden}' should not be visible to Agent in view mode")

    def test_manager_and_team_leader_lead_view_includes_created_at(self):
        """Managers and Team Leaders retain created_at visibility in lead view."""
        tl_req = FakeRequest(self.tl_user)
        tl_fields = self.admin.get_fields(tl_req)
        self.assertIn("created_at", tl_fields)

        manager_req = FakeRequest(self.manager_user)
        manager_fields = self.admin.get_fields(manager_req)
        self.assertIn("created_at", manager_fields)
