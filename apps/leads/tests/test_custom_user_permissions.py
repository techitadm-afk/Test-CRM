from __future__ import annotations

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.test import RequestFactory, TestCase

from apps.dashboard.widgets.mixins import RoleScopingMixin
from apps.leads.admin import LeadAdmin, LeadCallAdmin
from apps.leads.models import Lead, get_allowed_columns_for_user
from apps.leads.selectors import get_visible_leads
from apps.leads.services.calling import can_user_place_call_for_lead
from apps.main.context_processors import admin_ui_flags
from apps.main.middleware import BlockAgentPasswordChangeMiddleware
from apps.main.models import AgentProfile, Grade, Team
from apps.main.services.permissions import is_default_role, is_other_role
from apps.reports.admin import can_access_reports

User = get_user_model()


class CustomUserPermissionsTestCase(TestCase):
    def setUp(self):
        # Create standard Groups
        self.agent_group, _ = Group.objects.get_or_create(name="Agent")
        self.tl_group, _ = Group.objects.get_or_create(name="Team Leader")
        self.manager_group, _ = Group.objects.get_or_create(name="Manager")

        # Create permissions
        self.lead_ct = ContentType.objects.get_for_model(Lead)
        self.view_lead_perm, _ = Permission.objects.get_or_create(
            codename="view_lead_custom", content_type=self.lead_ct, defaults={"name": "Can view lead custom"}
        )
        self.change_lead_perm = Permission.objects.get(
            content_type=self.lead_ct, codename="change_lead"
        )
        self.view_reminder_perm, _ = Permission.objects.get_or_create(
            codename="view_leadreminder", content_type=self.lead_ct, defaults={"name": "Can view lead reminder"}
        )

        # Create Grade & Team
        self.grade, _ = Grade.objects.get_or_create(code="G1_WFO", defaults={"max_active_leads": 10})
        self.team, _ = Team.objects.get_or_create(name="Alpha Team")

        # Create Users
        # 1. Pure Agent with NO custom permissions
        self.pure_agent = User.objects.create_user(
            email="pure_agent@example.com", name="Pure Agent", password="password"
        )
        self.pure_agent.groups.add(self.agent_group)
        AgentProfile.objects.create(user=self.pure_agent, agent_id="AG001", grade=self.grade, team=self.team, mobile="9876543210")

        # 2. Agent WITH direct custom user permission (change_lead)
        self.custom_agent = User.objects.create_user(
            email="custom_agent@example.com", name="Custom Agent", password="password"
        )
        self.custom_agent.groups.add(self.agent_group)
        self.custom_agent.user_permissions.add(self.change_lead_perm)
        AgentProfile.objects.create(user=self.custom_agent, agent_id="AG002", grade=self.grade, team=self.team, mobile="9876543211")

        # 3. User with ONLY direct custom user permissions (NO groups at all)
        self.group_less_user = User.objects.create_user(
            email="groupless@example.com", name="Groupless User", password="password", is_staff=True
        )
        self.group_less_user.user_permissions.add(self.change_lead_perm)
        AgentProfile.objects.create(user=self.group_less_user, agent_id="AG003", grade=self.grade, team=self.team, mobile="9876543212")

        # Create Leads
        self.lead_agent1 = Lead.objects.create(
            name="Lead Assigned Agent 1", mobile="9876543210", assigned_to=self.pure_agent
        )
        self.lead_agent2 = Lead.objects.create(
            name="Lead Assigned Agent 2", mobile="9876543211", assigned_to=self.custom_agent
        )

        self.rf = RequestFactory()

    def test_is_other_role_and_is_default_role_with_direct_permissions(self):
        """Verify is_other_role returns True for users with direct user_permissions and no default group."""
        self.assertFalse(is_other_role(self.pure_agent))
        self.assertTrue(is_default_role(self.pure_agent))

        # Agent group user with direct perms preserves hierarchy scoping (is_other_role == False)
        self.assertFalse(is_other_role(self.custom_agent))

        # User with direct perms and no default group is an other role (is_other_role == True)
        self.assertTrue(is_other_role(self.group_less_user))
        self.assertFalse(is_default_role(self.group_less_user))

    def test_hierarchy_scoping_preserved_for_agent_with_custom_perms(self):
        """Hierarchy scoping remains intact for Agent group user, but perms unlock features."""
        # Pure agent only sees own assigned lead
        qs_pure = get_visible_leads(self.pure_agent)
        self.assertIn(self.lead_agent1, qs_pure)
        self.assertNotIn(self.lead_agent2, qs_pure)

        # Custom agent in Agent group still has lead visibility scoped to own assigned lead
        qs_custom = get_visible_leads(self.custom_agent)
        self.assertIn(self.lead_agent2, qs_custom)
        self.assertNotIn(self.lead_agent1, qs_custom)

        # But groupless user with custom perms gets un-scoped visibility
        qs_groupless = get_visible_leads(self.group_less_user)
        self.assertIn(self.lead_agent1, qs_groupless)
        self.assertIn(self.lead_agent2, qs_groupless)

    def test_calling_permissions_unlocked_by_direct_user_permission(self):
        """Placing calls succeeds when user has direct change_lead permission."""
        can_call, msg = can_user_place_call_for_lead(lead=self.lead_agent2, actor=self.custom_agent)
        self.assertTrue(can_call)

        # Groupless user with direct change_lead permission can call unassigned/other leads
        can_call_groupless, msg2 = can_user_place_call_for_lead(
            lead=self.lead_agent1, actor=self.group_less_user
        )
        self.assertTrue(can_call_groupless)

    def test_export_and_admin_view_permissions(self):
        """Verify export_leads_view allows access for users with direct change_lead permission."""
        lead_admin = LeadAdmin(Lead, None)
        request = self.rf.get("/admin/leads/lead/export/")
        request.user = self.custom_agent

        response = lead_admin.export_leads_view(request)
        self.assertEqual(response.status_code, 200)

    def test_column_permissions_default_display(self):
        """Verify get_allowed_columns_for_user returns default display for custom perm users."""
        cols = get_allowed_columns_for_user(self.custom_agent)
        self.assertTrue(len(cols) > 0)

    def test_middleware_and_ui_flags_respect_custom_permissions(self):
        """Verify password change middleware and context processors respect custom permission users."""
        request = self.rf.get("/admin/")
        request.user = self.group_less_user

        flags = admin_ui_flags(request)
        self.assertFalse(flags["hide_password_change"])

        middleware = BlockAgentPasswordChangeMiddleware(lambda req: None)
        self.assertFalse(middleware._is_agent_group_user(self.group_less_user))
