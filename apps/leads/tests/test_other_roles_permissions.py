from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase, RequestFactory

from apps.dashboard.widgets.mixins import RoleScopingMixin
from apps.leads.admin import LeadAdmin, LeadCallAdmin
from apps.leads.models import Lead, LeadCall
from apps.leads.selectors import get_visible_leads
from apps.leads.services.calling import can_user_place_call_for_lead
from apps.main.models import AgentProfile, Team
from apps.main.services.permissions import is_default_role, is_other_role
from apps.reports.services.agent_summary import scope_users_by_role

User = get_user_model()


class OtherRolesPermissionsTestCase(TestCase):
    def setUp(self):
        self.factory = RequestFactory()

        # Create groups
        self.agent_group, _ = Group.objects.get_or_create(name="Agent")
        self.tl_group, _ = Group.objects.get_or_create(name="Team Leader")
        self.manager_group, _ = Group.objects.get_or_create(name="Manager")
        self.auditor_group, _ = Group.objects.get_or_create(name="Auditors")
        self.backend_write_group, _ = Group.objects.get_or_create(name="Backend Write")
        self.custom_group, _ = Group.objects.get_or_create(name="QA Auditor")

        # Assign Django permissions to groups
        lead_ct = ContentType.objects.get_for_model(Lead)
        view_lead_perm = Permission.objects.get(content_type=lead_ct, codename="view_lead")
        change_lead_perm = Permission.objects.get(content_type=lead_ct, codename="change_lead")

        self.auditor_group.permissions.add(view_lead_perm)
        self.backend_write_group.permissions.add(view_lead_perm, change_lead_perm)
        self.custom_group.permissions.add(view_lead_perm, change_lead_perm)

        # Create Manager
        self.manager = User.objects.create_user(email="manager@example.com", name="Manager User")
        self.manager.groups.add(self.manager_group)

        # Create Team Leader
        self.tl = User.objects.create_user(email="tl@example.com", name="TL User")
        self.tl.groups.add(self.tl_group)

        # Create Team
        self.team = Team.objects.create(name="Alpha Team")
        self.team.managers.add(self.manager)
        self.team.team_leaders.add(self.tl)

        from apps.main.models import Grade
        Grade.objects.get_or_create(code="G1_WFO")

        # Create Agents
        self.agent1 = User.objects.create_user(email="agent1@example.com", name="Agent 1")
        self.agent1.groups.add(self.agent_group)
        AgentProfile.objects.create(user=self.agent1, team=self.team, agent_id="AG1", grade_id="G1_WFO", mobile="9876543210")

        self.agent2 = User.objects.create_user(email="agent2@example.com", name="Agent 2")
        self.agent2.groups.add(self.agent_group)
        AgentProfile.objects.create(user=self.agent2, team=self.team, agent_id="AG2", grade_id="G1_WFO", mobile="9876543211")

        # Create Non-Default Role Users
        self.auditor_user = User.objects.create_user(email="auditor@example.com", name="Auditor User", is_staff=True)
        self.auditor_user.groups.add(self.auditor_group)

        self.custom_role_user = User.objects.create_user(email="qa@example.com", name="QA User", is_staff=True)
        self.custom_role_user.groups.add(self.custom_group)

        # Combined Role User (Agent + Auditor)
        self.combined_user = User.objects.create_user(email="combined@example.com", name="Combined User", is_staff=True)
        self.combined_user.groups.add(self.agent_group, self.auditor_group)
        AgentProfile.objects.create(user=self.combined_user, team=self.team, agent_id="AG3", grade_id="G1_WFO", mobile="9876543212")

        # Create Leads
        self.lead1 = Lead.objects.create(name="Lead 1", mobile="9000000001", assigned_to=self.agent1, assigned_team=self.team)
        self.lead2 = Lead.objects.create(name="Lead 2", mobile="9000000002", assigned_to=self.agent2, assigned_team=self.team)
        self.lead_unassigned = Lead.objects.create(name="Unassigned Lead", mobile="9000000003")

    def test_dynamic_is_other_role_helper(self):
        """Verify is_other_role returns True for any non-default group."""
        self.assertTrue(is_other_role(self.auditor_user))
        self.assertTrue(is_other_role(self.custom_role_user))
        self.assertTrue(is_other_role(self.combined_user))

        self.assertFalse(is_other_role(self.agent1))
        self.assertFalse(is_other_role(self.tl))
        self.assertFalse(is_other_role(self.manager))

    def test_dynamic_is_default_role_helper(self):
        """Verify is_default_role returns True ONLY for pure default roles."""
        self.assertTrue(is_default_role(self.agent1))
        self.assertTrue(is_default_role(self.tl))
        self.assertTrue(is_default_role(self.manager))

        self.assertFalse(is_default_role(self.auditor_user))
        self.assertFalse(is_default_role(self.custom_role_user))
        self.assertFalse(is_default_role(self.combined_user))

    def test_get_visible_leads_non_hierarchical(self):
        """Non-default role users get all leads (un-scoped by team/agent)."""
        auditor_leads = get_visible_leads(self.auditor_user)
        self.assertEqual(set(auditor_leads), {self.lead1, self.lead2, self.lead_unassigned})

        custom_leads = get_visible_leads(self.custom_role_user)
        self.assertEqual(set(custom_leads), {self.lead1, self.lead2, self.lead_unassigned})

        combined_leads = get_visible_leads(self.combined_user)
        self.assertEqual(set(combined_leads), {self.lead1, self.lead2, self.lead_unassigned})

    def test_lead_admin_role_scoped_visibility(self):
        """LeadAdmin _apply_role_scoped_visibility grants full dataset to non-default roles."""
        lead_admin = LeadAdmin(Lead, None)

        request = self.factory.get("/admin/leads/lead/")
        request.user = self.auditor_user
        qs = lead_admin.get_queryset(request)
        self.assertEqual(set(qs), {self.lead1, self.lead2, self.lead_unassigned})

        # Pure agent restrictions disabled for non-default roles
        self.assertFalse(lead_admin._is_pure_agent(request))

    def test_combined_role_precedence(self):
        """Combined role (Agent + Auditor) gets full visibility and is not treated as pure agent."""
        lead_admin = LeadAdmin(Lead, None)
        request = self.factory.get("/admin/leads/lead/")
        request.user = self.combined_user

        self.assertFalse(lead_admin._is_pure_agent(request))
        qs = lead_admin.get_queryset(request)
        self.assertEqual(set(qs), {self.lead1, self.lead2, self.lead_unassigned})

    def test_calling_permissions_for_non_default_roles(self):
        """Non-default roles require change_lead permission AND mobile to place calls."""
        # Auditor has view_lead but NOT change_lead -> calling blocked
        can_call, msg = can_user_place_call_for_lead(lead=self.lead1, actor=self.auditor_user)
        self.assertFalse(can_call)
        self.assertIn("permission", msg.lower())

        # Custom role user has change_lead perm, but needs AgentProfile with mobile
        AgentProfile.objects.create(user=self.custom_role_user, team=self.team, agent_id="AG4", grade_id="G1_WFO", mobile="9999999999")
        can_call, msg = can_user_place_call_for_lead(lead=self.lead1, actor=self.custom_role_user)
        self.assertTrue(can_call)

    def test_bulk_assign_permissions_for_non_default_roles(self):
        """Bulk assign allowed only for non-default roles with change_lead permission."""
        lead_admin = LeadAdmin(Lead, None)

        req_auditor = self.factory.get("/")
        req_auditor.user = self.auditor_user
        self.assertFalse(lead_admin._can_bulk_assign(req_auditor))

        req_custom = self.factory.get("/")
        req_custom.user = self.custom_role_user
        self.assertTrue(lead_admin._can_bulk_assign(req_custom))

    def test_dashboard_role_scoping_mixin(self):
        """RoleScopingMixin provides full user, team, and lead scope to non-default roles."""
        mixin = RoleScopingMixin()

        user_ids = mixin.get_visible_user_ids(self.auditor_user)
        self.assertEqual(set(user_ids), set(User.objects.values_list("id", flat=True)))

        team_ids = mixin.get_visible_team_ids(self.auditor_user)
        self.assertEqual(set(team_ids), set(Team.objects.values_list("id", flat=True)))

        scoped_leads = mixin.scope_lead_queryset(Lead.objects.all(), self.auditor_user)
        self.assertEqual(set(scoped_leads), {self.lead1, self.lead2, self.lead_unassigned})

    def test_reports_user_scoping(self):
        """Reports scope_users_by_role returns all agents for non-default roles."""
        agents = scope_users_by_role(self.auditor_user)
        self.assertIn(self.agent1, agents)
        self.assertIn(self.agent2, agents)
        self.assertIn(self.combined_user, agents)
