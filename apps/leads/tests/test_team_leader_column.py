"""
Unit tests for Team Leader column in Lead admin.

Tests the team_leader_display method.
"""

from django.test import TestCase
from django.contrib.admin.sites import AdminSite

from apps.leads.admin import LeadAdmin
from apps.leads.models import Lead
from apps.main.models import User, Team, AgentProfile


class TeamLeaderDisplayTest(TestCase):
    """Test team_leader_display method in LeadAdmin."""

    def setUp(self):
        self.site = AdminSite()
        self.admin = LeadAdmin(Lead, self.site)

    def test_no_agent_returns_dash(self):
        """Lead with no assigned agent should return '-'"""
        lead = Lead(name="Test Lead", mobile="9000000001")
        self.assertEqual(self.admin.team_leader_display(lead), "-")

    def test_agent_no_profile_returns_dash(self):
        """Agent without AgentProfile should return '-'"""
        user = User.objects.create(email="agent@test.com", name="Agent")
        lead = Lead.objects.create(name="Test", mobile="9000000002", assigned_to=user)
        try:
            result = self.admin.team_leader_display(lead)
            self.assertEqual(result, "-")
        finally:
            lead.delete()
            user.delete()

    def test_agent_with_team_no_leaders_returns_dash(self):
        """Agent with team but no team leaders should return '-'"""
        from apps.main.models import Grade
        Grade.objects.get_or_create(code=AgentProfile.Grade.G1_WFO, defaults={"max_active_leads": 10})
        manager = User.objects.create(email="mgr@test.com", name="Manager")
        team = Team.objects.create(name="Team 1", manager=manager)
        agent = User.objects.create(email="agent@test.com", name="Agent")
        AgentProfile.objects.create(user=agent, team=team, grade_id=AgentProfile.Grade.G1_WFO, agent_id="agent1", mobile="9000000001")
        lead = Lead.objects.create(name="Test", mobile="9000000003", assigned_to=agent)
        try:
            result = self.admin.team_leader_display(lead)
            self.assertEqual(result, "-")
        finally:
            lead.delete()
            AgentProfile.objects.filter(user_id=agent.id).delete()
            agent.delete()
            team.delete()
            manager.delete()

    def test_agent_with_team_leader_returns_name(self):
        """Agent with team leader should return leader name."""
        from apps.main.models import Grade
        Grade.objects.get_or_create(code=AgentProfile.Grade.G1_WFO, defaults={"max_active_leads": 10})
        manager = User.objects.create(email="mgr@test.com", name="Manager")
        team_leader = User.objects.create(email="tl@test.com", name="TL One")
        team = Team.objects.create(name="Team 1", manager=manager)
        team.team_leaders.add(team_leader)
        agent = User.objects.create(email="agent@test.com", name="Agent")
        AgentProfile.objects.create(user=agent, team=team, grade_id=AgentProfile.Grade.G1_WFO, agent_id="agent2", mobile="9000000002")
        lead = Lead.objects.create(name="Test", mobile="9000000003", assigned_to=agent)
        try:
            result = self.admin.team_leader_display(lead)
            self.assertEqual(result, "TL One")
        finally:
            lead.delete()
            AgentProfile.objects.filter(user_id=agent.id).delete()
            agent.delete()
            team.delete()
            manager.delete()

    def test_multiple_team_leaders_comma_separated(self):
        """Multiple team leaders should be comma-separated."""
        from apps.main.models import Grade
        Grade.objects.get_or_create(code=AgentProfile.Grade.G1_WFO, defaults={"max_active_leads": 10})
        manager = User.objects.create(email="mgr@test.com", name="Manager")
        tl1 = User.objects.create(email="tl1@test.com", name="TL One")
        tl2 = User.objects.create(email="tl2@test.com", name="TL Two")
        team = Team.objects.create(name="Team 1", manager=manager)
        team.team_leaders.add(tl1, tl2)
        agent = User.objects.create(email="agent@test.com", name="Agent")
        AgentProfile.objects.create(user=agent, team=team, grade_id=AgentProfile.Grade.G1_WFO, agent_id="agent3", mobile="9000000003")
        lead = Lead.objects.create(name="Test", mobile="9000000003", assigned_to=agent)
        try:
            result = self.admin.team_leader_display(lead)
            self.assertEqual(result, "TL One, TL Two")
        finally:
            lead.delete()
            AgentProfile.objects.filter(user_id=agent.id).delete()
            agent.delete()
            team.delete()
            manager.delete()
