"""Tests for per-agent capacity capping in lead assignment.

Run via:
    docker exec -i ktcrm-web python manage.py run_all_scenarios --suite leads --parallel 4

Or directly:
    docker compose exec -T web python manage.py test apps.leads.tests.test_grade_capacity --verbosity 2
"""
from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import timezone

from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Grade, Team
from apps.leads.constants import LeadStage, LeadStatus
from apps.leads.models import Lead, LeadAssignment, AssignmentRule, LeadCall
from apps.leads.services.assignment import AssignmentService
from apps.leads.services.notification_assignment import attempt_assign_lead_to_agent

User = get_user_model()


class PerAgentCapacityTests(TestCase):
    """Tests for per-agent capacity capping in automatic lead assignment."""

    def setUp(self):
        """Create test fixtures."""
        self.group_agent, _ = Group.objects.get_or_create(name="Agent")

        self.manager = User.objects.create_user(
            email="manager@example.test", password="test", name="Manager", is_staff=True
        )
        self.team = Team.objects.create(name="Test Team", manager=self.manager)

        self.source = AgentSource.objects.create(name="test_source")
        self.language = AgentLanguage.objects.create(name="english")

        self.rule = AssignmentRule.objects.create(
            name="test_rule",
            grade_id="G1_WFO",
            is_active=True,
            use_for_new_leads=True,
        )
        self.rule.sources.add(self.source)

    def tearDown(self):
        """Clean up test data."""
        LeadCall.objects.all().delete()
        LeadAssignment.objects.all().delete()
        Lead.objects.all().delete()
        AssignmentRule.objects.all().delete()
        AgentProfile.objects.all().delete()
        AgentSource.objects.all().delete()
        AgentLanguage.objects.all().delete()
        Team.objects.all().delete()
        User.objects.all().delete()
        Grade.objects.all().update(max_active_leads=0)

    def _create_agent(self, grade_id: str = "G1_WFO", is_online: bool = True, languages: list = None) -> User:
        """Create a test agent with the given grade."""
        token = uuid4().hex[:8]
        user = User.objects.create_user(
            email=f"agent_{grade_id.lower()}_{token}@example.test", password="test", name=f"Agent {grade_id}", is_staff=True
        )
        user.groups.add(self.group_agent)
        user.last_login = timezone.now()
        user.save(update_fields=["last_login"])
        mobile = f"9{user.id % 10_000_000_000:09d}"[-10:]
        agent_profile = AgentProfile.objects.create(
            user=user, agent_id=f"agent_{user.id}", mobile=mobile,
            grade_id=grade_id, team=self.team, is_online=is_online,
        )
        if languages:
            agent_profile.languages.set(languages)
        return user

    def _create_lead(self, assigned_to: User = None) -> Lead:
        """Create a test lead."""
        lead = Lead.objects.create(
            name="Test Lead",
            mobile=f"8{Lead.objects.count() % 10_000_000_000:09d}"[-10:],
            source=self.source,
            language=self.language,
            status=LeadStatus.OPEN,
            assigned_to=assigned_to,
        )
        return lead

    def _claim_lead(self, lead: Lead, agent: User, minutes_ago: int = 60):
        """Create a claimed call for a lead."""
        call = LeadCall.objects.create(
            lead=lead,
            agent=agent,
            outbound_sec=60,
            status=LeadCall.Status.ANSWERED,
            call_connected=True,
            vendor=LeadCall.Vendor.SMARTFLO,
        )
        if minutes_ago:
            LeadCall.objects.filter(pk=call.pk).update(placed_at=timezone.now() - timedelta(minutes=minutes_ago))

    def _create_assignment(self, lead: Lead, agent: User, assigned_at=None) -> LeadAssignment:
        """Create an active assignment."""
        assignment = LeadAssignment.objects.create(
            lead=lead, rule=self.rule, agent=agent,
            is_active=True,
        )
        if assigned_at is not None:
            LeadAssignment.objects.filter(pk=assignment.pk).update(assigned_at=assigned_at)
            assignment.refresh_from_db(fields=["assigned_at"])
        return assignment

    def _clear_agent_notifications(self, agent: User):
        """Clear all notifications for an agent to allow assignment in tests."""
        from apps.notifications.models import Notification
        Notification.objects.filter(user=agent, is_cleared=False).update(is_cleared=True)

    def test_agent_at_capacity_is_skipped(self):
        """An agent at capacity should be skipped, but others in same grade should still get leads."""
        Grade.objects.update_or_create(code="G1_WFO", defaults={"max_active_leads": 2})

        agent1 = self._create_agent("G1_WFO", languages=[self.language])
        agent2 = self._create_agent("G1_WFO", languages=[self.language])

        # Agent1 has 2 claimed leads - hits capacity
        for i in range(2):
            lead = self._create_lead()
            self._create_assignment(lead, agent1)
            self._claim_lead(lead, agent1, minutes_ago=1)

        # Agent2 has 1 claimed lead - under capacity (max=2)
        lead3 = self._create_lead()
        self._create_assignment(lead3, agent2)
        self._claim_lead(lead3, agent2, minutes_ago=1)

        # Clear any pending notifications so agents are eligible
        self._clear_agent_notifications(agent1)
        self._clear_agent_notifications(agent2)

        # New lead should go to agent2 (not at capacity)
        lead4 = self._create_lead()
        service = AssignmentService()
        result = service.assign_new_lead(lead4)

        self.assertIsNotNone(result)
        self.assertEqual(result.agent_id, agent2.id)
        self.assertEqual(result.agent_id, agent2.id)

    def test_unlimited_grade_no_cap(self):
        """Grade with max_active_leads=0 should have no cap."""
        Grade.objects.update_or_create(code="G1_WFO", defaults={"max_active_leads": 0})

        agent = self._create_agent("G1_WFO")

        for _ in range(5):
            lead = self._create_lead()
            self._create_assignment(lead, agent)
            self._claim_lead(lead, agent)

        service = AssignmentService()
        self.assertFalse(service._is_agent_at_capacity(agent.agent_profile))

    def test_admin_force_assign_bypasses_capacity(self):
        """Admin force_assign_lead should bypass capacity check."""
        Grade.objects.update_or_create(code="G1_WFO", defaults={"max_active_leads": 1})

        agent = self._create_agent("G1_WFO", is_online=True)

        lead1 = self._create_lead()
        self._create_assignment(lead1, agent)
        self._claim_lead(lead1, agent)

        lead2 = self._create_lead()
        lead2.is_assignable = True
        lead2.save(update_fields=["is_assignable"])

        service = AssignmentService()
        result = service.force_assign_lead(lead2, agent_user=agent)

        self.assertIsNotNone(result)
        self.assertEqual(result.agent_id, agent.id)

    def test_capacity_only_counts_today_claims(self):
        """Capacity should only count today's claimed leads, not yesterday's."""
        Grade.objects.update_or_create(code="G1_WFO", defaults={"max_active_leads": 1})

        agent = self._create_agent("G1_WFO", is_online=True)

        lead_yesterday = self._create_lead()
        self._create_assignment(lead_yesterday, agent, assigned_at=timezone.now() - timedelta(days=1))
        self._claim_lead(lead_yesterday, agent, minutes_ago=60 * 24)

        lead_today = self._create_lead()

        service = AssignmentService()
        claimed_today = service._get_agent_claimed_count_today(agent.id)
        self.assertEqual(claimed_today, 0)

        # Agent has 0 claims today, so should not be at capacity
        self.assertFalse(service._is_agent_at_capacity(agent.agent_profile))

    def test_attempt_assign_lead_to_agent_respects_capacity(self):
        """attempt_assign_lead_to_agent should respect per-agent capacity."""
        Grade.objects.update_or_create(code="G1_WFO", defaults={"max_active_leads": 1})

        agent = self._create_agent("G1_WFO", is_online=True)

        lead1 = self._create_lead()
        self._create_assignment(lead1, agent)
        self._claim_lead(lead1, agent)

        lead_unassigned = self._create_lead()

        result = attempt_assign_lead_to_agent(agent_id=agent.id)
        self.assertIsNone(result)


class PerAgentCapacityIntegrationTests(TestCase):
    """Integration tests for per-agent capacity with multiple grades."""

    def setUp(self):
        self.group_agent, _ = Group.objects.get_or_create(name="Agent")

        self.manager = User.objects.create_user(
            email="mgr@example.test", password="test", name="Manager", is_staff=True
        )
        self.team = Team.objects.create(name="Test Team", manager=self.manager)

        self.source = AgentSource.objects.create(name="test_source")
        self.language = AgentLanguage.objects.create(name="english")

        self.rule_g1 = AssignmentRule.objects.create(
            name="rule_g1", grade_id="G1_WFO", is_active=True, use_for_new_leads=True
        )
        self.rule_g1.sources.add(self.source)

        self.rule_g2 = AssignmentRule.objects.create(
            name="rule_g2", grade_id="G2", is_active=True, use_for_new_leads=True
        )
        self.rule_g2.sources.add(self.source)

    def tearDown(self):
        LeadCall.objects.all().delete()
        LeadAssignment.objects.all().delete()
        Lead.objects.all().delete()
        AssignmentRule.objects.all().delete()
        AgentProfile.objects.all().delete()
        AgentSource.objects.all().delete()
        AgentLanguage.objects.all().delete()
        Team.objects.all().delete()
        User.objects.all().delete()
        Grade.objects.all().update(max_active_leads=0)

    def _create_agent(self, grade_id: str) -> User:
        token = uuid4().hex[:8]
        user = User.objects.create_user(
            email=f"agent_{grade_id.lower()}_{token}@example.test", password="test", name=f"Agent {grade_id}", is_staff=True
        )
        user.groups.add(self.group_agent)
        mobile = f"9{user.id % 10_000_000_000:09d}"[-10:]
        AgentProfile.objects.create(
            user=user, agent_id=f"agent_{user.id}", mobile=mobile,
            grade_id=grade_id, team=self.team, is_online=True,
        )
        return user

    def _claim_lead(self, lead: Lead, agent: User):
        LeadCall.objects.create(
            lead=lead, agent=agent, outbound_sec=60,
            status=LeadCall.Status.ANSWERED, call_connected=True,
            vendor=LeadCall.Vendor.SMARTFLO,
        )

    def test_different_grades_have_independent_capacity(self):
        """Different grades should have independent capacity limits."""
        Grade.objects.update_or_create(code="G1_WFO", defaults={"max_active_leads": 1})
        Grade.objects.update_or_create(code="G2", defaults={"max_active_leads": 1})

        agent_g1 = self._create_agent("G1_WFO")
        agent_g2 = self._create_agent("G2")

        # G1 agent hits capacity
        lead_g1 = Lead.objects.create(name="Lead G1", mobile="8000000001", source=self.source, language=self.language)
        LeadAssignment.objects.create(lead=lead_g1, rule=self.rule_g1, agent=agent_g1, is_active=True)
        self._claim_lead(lead_g1, agent_g1)

        # G2 agent has no claims - under capacity
        lead_g2 = Lead.objects.create(name="Lead G2", mobile="8000000002", source=self.source, language=self.language)
        LeadAssignment.objects.create(lead=lead_g2, rule=self.rule_g2, agent=agent_g2, is_active=True)

        service = AssignmentService()
        self.assertTrue(service._is_agent_at_capacity(agent_g1.agent_profile))
        self.assertFalse(service._is_agent_at_capacity(agent_g2.agent_profile))

    def test_language_mismatch_claimed_exclusion(self):
        """Claimed leads that were returned to the pool due to language mismatch should be excluded from capacity/workload calculations."""
        # Set max active limit to 1
        Grade.objects.update_or_create(code="G1_WFO", defaults={"max_active_leads": 1})
        agent = self._create_agent("G1_WFO")

        # 1. Assign lead and claim it (agent at capacity)
        lead = Lead.objects.create(
            name="Test Lead",
            mobile="8000000003",
            source=self.source,
            language=self.language,
            status=LeadStatus.OPEN,
            assigned_to=agent,
        )
        LeadAssignment.objects.create(lead=lead, rule=self.rule_g1, agent=agent, is_active=True)
        self._claim_lead(lead, agent)

        # Check capacity/workload before language mismatch deactivation
        service = AssignmentService()
        self.assertTrue(service._is_agent_at_capacity(agent.agent_profile))
        self.assertEqual(service._get_agent_claimed_count_today(agent.id), 1)

        from apps.leads.services.notification_assignment import _get_agent_claimed_count_today
        self.assertEqual(_get_agent_claimed_count_today(agent.id), 1)

        # 2. Deactivate due to language mismatch (set deactivation_reason='language_mismatch')
        LeadAssignment.objects.filter(lead=lead, agent=agent, is_active=True).update(
            is_active=False,
            unassigned_at=timezone.now(),
            deactivation_reason="language_mismatch"
        )
        lead.assigned_to = None
        lead.save()

        # Check capacity/workload after deactivation
        # Now agent should NOT be at capacity, and claimed count should be 0
        self.assertFalse(service._is_agent_at_capacity(agent.agent_profile))
        self.assertEqual(service._get_agent_claimed_count_today(agent.id), 0)
        self.assertEqual(_get_agent_claimed_count_today(agent.id), 0)
