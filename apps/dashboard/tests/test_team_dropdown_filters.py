from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import RequestFactory, TestCase
from django.urls import reverse

from apps.dashboard.views import DashboardView
from apps.main.models import AgentProfile, Grade, Team

User = get_user_model()


class DashboardTeamDropdownFilterTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.agent_group, _ = Group.objects.get_or_create(name="Agent")
        self.grade, _ = Grade.objects.get_or_create(code="G1_WFO", defaults={"max_active_leads": 10})
        self.team = Team.objects.create(name="Alpha Squad")

        self.agent = User.objects.create_user(
            email="agent_team_test@example.com",
            name="Agent Team Test",
            password="pass",
            is_staff=True,
        )
        self.agent.groups.add(self.agent_group)
        AgentProfile.objects.create(
            user=self.agent,
            grade=self.grade,
            team=self.team,
            agent_id="AGT_TEAM_TEST",
        )

        self.superuser = User.objects.create_superuser(
            email="admin_team_test@example.com",
            name="Admin Team Test",
            password="pass",
        )

    def test_dashboard_assigned_users_contains_team_info(self):
        request = self.rf.get(reverse("admin:dashboard_index"))
        request.user = self.superuser
        view = DashboardView()
        view.request = request
        context = view.get_context_data()

        filter_options = context["filter_options"]
        assigned_users = filter_options["assigned_users"]
        agent_data = next((u for u in assigned_users if u["id"] == self.agent.id), None)
        self.assertIsNotNone(agent_data)
        self.assertEqual(agent_data["agent_profile__team_id"], self.team.id)
        self.assertEqual(agent_data["agent_profile__team__name"], "Alpha Squad")
