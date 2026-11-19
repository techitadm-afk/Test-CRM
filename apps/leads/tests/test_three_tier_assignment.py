"""Unit tests for 3-tier lead assignment rule precedence hierarchy.

Tiers:
  Tier 1: Fresh New Leads (grade/fallback_grade with use_for_new_leads=True)
  Tier 2: Secondary Leads (grade/fallback_grade with use_for_new_leads=False)
  Tier 3: Aged Rolled-Over Leads (rollover_grade for aged assignments)
"""
from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import timezone

from apps.main.models import AgentProfile, AgentSource, Grade, Team
from apps.leads.constants import LeadStage
from apps.leads.models import AssignmentRule, Lead
from apps.leads.services.assignment import AssignmentService
from apps.leads.services.notification_assignment import attempt_assign_lead_to_agent

User = get_user_model()


class ThreeTierAssignmentTests(TestCase):
    """Test 3-tier precedence hierarchy in lead assignment."""

    def setUp(self):
        self.agent_group, _ = Group.objects.get_or_create(name="Agent")
        self.grade_g1, _ = Grade.objects.get_or_create(code="G1_TEST", defaults={"max_active_leads": 0})
        self.grade_g2, _ = Grade.objects.get_or_create(code="G2_TEST", defaults={"max_active_leads": 0})

        self.manager = User.objects.create_user(
            email=f"mgr_{uuid4().hex[:6]}@example.com",
            password="pass",
            name="Manager",
            is_staff=True,
        )
        self.team = Team.objects.create(name="Test Team", manager=self.manager)

        self.source = AgentSource.objects.create(name=f"source_{uuid4().hex[:6]}")

        # Rules for Grade G1
        self.rule_tier1 = AssignmentRule.objects.create(
            name="Tier 1 Rule",
            grade=self.grade_g1,
            use_for_new_leads=True,
            is_active=True,
            priority=10,
        )
        self.rule_tier1.sources.add(self.source)

        self.rule_tier2 = AssignmentRule.objects.create(
            name="Tier 2 Rule",
            grade=self.grade_g1,
            use_for_new_leads=False,
            is_active=True,
            priority=20,
        )
        self.rule_tier2.sources.add(self.source)

        # Agent G1
        self.user_g1 = User.objects.create_user(
            email=f"g1_{uuid4().hex[:6]}@example.com",
            password="pass",
            name="Agent G1",
            last_login=timezone.now(),
        )
        self.user_g1.groups.add(self.agent_group)
        self.profile_g1 = AgentProfile.objects.create(
            agent_id=f"ag_{uuid4().hex[:6]}",
            user=self.user_g1,
            team=self.team,
            grade=self.grade_g1,
            is_online=True,
            is_accepting_leads=True,
        )

    def test_use_for_new_leads_false_ignored_for_fresh_lead(self):
        """Fresh leads must ignore rules with use_for_new_leads=False."""
        # Deactivate Tier 1 rule
        self.rule_tier1.is_active = False
        self.rule_tier1.save()

        # Create fresh lead matching source
        lead = Lead.objects.create(name="Fresh Lead Only", source=self.source, mobile="9876543212")

        # Backlog pickup should return None because Tier 2 rule has use_for_new_leads=False
        assigned = attempt_assign_lead_to_agent(agent_id=self.user_g1.id)
        self.assertIsNone(assigned, "Fresh unassigned lead must not be assigned to use_for_new_leads=False rule")

    def test_new_lead_ingestion_ignores_use_for_new_leads_false(self):
        """assign_new_lead ignores rules with use_for_new_leads=False."""
        # Deactivate Tier 1 rule
        self.rule_tier1.is_active = False
        self.rule_tier1.save()

        lead = Lead.objects.create(name="Ingest Lead", source=self.source, mobile="9876543213")
        assignment = AssignmentService().assign_new_lead(lead)
        self.assertIsNone(assignment, "assign_new_lead must not assign to use_for_new_leads=False rule")

    def test_language_mismatch_reset_treated_as_fresh_lead(self):
        """Leads returned to pool with deactivation_reason='language_mismatch' are treated as Fresh New Leads."""
        from apps.leads.models import LeadAssignment
        from apps.leads.services.notification_assignment import release_lead_from_agent

        # Create lead and assign via Tier 1
        lead = Lead.objects.create(name="Lang Mismatch Lead", source=self.source, mobile="9876543214")
        assigned = attempt_assign_lead_to_agent(agent_id=self.user_g1.id)
        self.assertEqual(assigned.id, lead.id)

        # Deactivate assignment with language_mismatch reason and clear workload
        release_lead_from_agent(lead_id=lead.id, agent_id=self.user_g1.id, reason="language_mismatch")
        LeadAssignment.objects.filter(lead=lead, agent_id=self.user_g1.id).update(
            deactivation_reason="language_mismatch",
        )

        # Agent should pick up lead again as Fresh New Lead under Tier 1
        reassigned = attempt_assign_lead_to_agent(agent_id=self.user_g1.id)
        self.assertIsNotNone(reassigned)
        self.assertEqual(reassigned.id, lead.id)

