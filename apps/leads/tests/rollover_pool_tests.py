"""Tests for rollover-to-pool behaviour.

When the rollover timer fires and no agent of the required next-grade is
available, the lead should be released to the assignment pool with
``required_grade`` set.  The backlog processor should then only assign
that lead to an agent whose grade matches ``required_grade``.
"""
from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import timezone

from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Grade, Team
from apps.leads.constants import LeadActivityType, LeadStage, LeadStatus
from apps.leads.models import AssignmentRule, Lead, LeadActivity, LeadAssignment
from apps.leads.services.rollover import RolloverService
from apps.leads.services.notification_assignment import (
    _find_existing_lead_for_agent,
    _create_assignment,
    attempt_assign_lead_to_agent,
)

User = get_user_model()


class RolloverToPoolTestBase(TestCase):
    """Shared fixtures for rollover-to-pool tests."""

    @classmethod
    def setUpTestData(cls):
        cls.agent_group, _ = Group.objects.get_or_create(name="Agent")

        cls.grade_g1 = Grade.objects.get_or_create(code="G1_WFO", defaults={"max_active_leads": 0})[0]
        cls.grade_g2 = Grade.objects.get_or_create(code="G2", defaults={"max_active_leads": 0})[0]

        cls.manager_group, _ = Group.objects.get_or_create(name="Manager")
        cls.manager_user = User.objects.create_user(
            email="manager@test.com", password="test", name="Manager", is_staff=True
        )
        cls.manager_user.groups.add(cls.manager_group)

        cls.team = Team.objects.create(name="Test Team", manager=cls.manager_user)
        cls.source = AgentSource.objects.create(name="test-source")

        # G1 agent
        cls.g1_user = User.objects.create_user(email="g1_agent@test.com", password="test", name="G1 Agent")
        cls.g1_user.groups.add(cls.agent_group)
        cls.g1_user.last_login = timezone.now()
        cls.g1_user.save(update_fields=["last_login"])
        cls.g1_profile = AgentProfile.objects.create(
            user=cls.g1_user, grade=cls.grade_g1, team=cls.team, is_online=True, is_accepting_leads=True,
            agent_id="g1_agent_id", mobile="9000000011"
        )
        cls.g1_profile.languages.clear()

        # G2 agent
        cls.g2_user = User.objects.create_user(email="g2_agent@test.com", password="test", name="G2 Agent")
        cls.g2_user.groups.add(cls.agent_group)
        cls.g2_user.last_login = timezone.now()
        cls.g2_user.save(update_fields=["last_login"])
        cls.g2_profile = AgentProfile.objects.create(
            user=cls.g2_user, grade=cls.grade_g2, team=cls.team, is_online=True, is_accepting_leads=True,
            agent_id="g2_agent_id", mobile="9000000012"
        )
        cls.g2_profile.languages.clear()

        # Rule: G1 with rollover to G2 after 1 day
        cls.rule_g1 = AssignmentRule.objects.create(
            name="G1 rule",
            grade=cls.grade_g1,
            rollover_grade=cls.grade_g2,
            rollover_after_days=1,
            use_for_new_leads=True,
            is_active=True,
            use_language_filter=False,
        )
        cls.rule_g1.sources.add(cls.source)

        # Rule: G2 (for receiving rollover leads)
        cls.rule_g2 = AssignmentRule.objects.create(
            name="G2 rule",
            grade=cls.grade_g2,
            use_for_new_leads=True,
            is_active=True,
            use_language_filter=False,
        )
        cls.rule_g2.sources.add(cls.source)


class RolloverReleasesToPoolTest(RolloverToPoolTestBase):
    """When no G2 agent is available, rollover should release the lead to pool with required_grade set."""

    def test_rollover_releases_to_pool_when_no_agent_available(self):
        """Lead is released to pool with required_grade when no next-grade agent is available."""
        now = timezone.now()
        lead = Lead.objects.create(
            name="Test Lead",
            mobile="9000000001",
            source=self.source,
            is_assignable=True,
            assigned_to=self.g1_user,
            assigned_team=self.team,
        )
        assignment = LeadAssignment.objects.create(
            lead=lead,
            rule=self.rule_g1,
            agent=self.g1_user,
            is_active=True,
            visible_from=now - timedelta(days=2),
        )
        # Manually set assigned_at to 2 days ago to trigger rollover
        LeadAssignment.objects.filter(id=assignment.id).update(assigned_at=now - timedelta(days=2))
        assignment.refresh_from_db()

        # Make G2 agent unavailable
        self.g2_profile.is_online = False
        self.g2_profile.save(update_fields=["is_online"])

        service = RolloverService()
        result = service._rollover_single(
            assignment=assignment,
            next_grade="G2",
            make_unassignable=False,
            now=now,
        )

        lead.refresh_from_db()
        self.assertTrue(result, "rollover should return True (lead was processed)")
        self.assertIsNone(lead.assigned_to, "lead should be unassigned")
        self.assertIsNone(lead.assigned_team, "lead should have no team")
        self.assertTrue(lead.is_assignable, "lead should still be assignable")
        self.assertEqual(lead.required_grade_id, "G2", "required_grade should be set to G2")

        # Verify activity log
        activity = LeadActivity.objects.filter(
            lead=lead, type=LeadActivityType.SYSTEM_EVENT,
        ).order_by("-created_at").first()
        self.assertIsNotNone(activity)
        self.assertEqual(activity.metadata["event"], "rollover_to_pool")
        self.assertEqual(activity.metadata["required_grade"], "G2")

        # Verify old assignment is deactivated
        assignment.refresh_from_db()
        self.assertFalse(assignment.is_active)

        # Cleanup
        self.g2_profile.is_online = True
        self.g2_profile.save(update_fields=["is_online"])

    def test_rollover_assigns_directly_when_agent_available(self):
        """When a next-grade agent IS available, rollover assigns directly (required_grade stays null)."""
        now = timezone.now()
        lead = Lead.objects.create(
            name="Test Lead Direct",
            mobile="9000000002",
            source=self.source,
            is_assignable=True,
            assigned_to=self.g1_user,
            assigned_team=self.team,
        )
        assignment = LeadAssignment.objects.create(
            lead=lead,
            rule=self.rule_g1,
            agent=self.g1_user,
            is_active=True,
            visible_from=now - timedelta(days=2),
        )
        LeadAssignment.objects.filter(id=assignment.id).update(assigned_at=now - timedelta(days=2))
        assignment.refresh_from_db()

        # G2 agent is online
        self.g2_profile.is_online = True
        self.g2_profile.save(update_fields=["is_online"])

        service = RolloverService()
        result = service._rollover_single(
            assignment=assignment,
            next_grade="G2",
            make_unassignable=False,
            now=now,
        )

        lead.refresh_from_db()
        self.assertTrue(result)
        self.assertEqual(lead.assigned_to_id, self.g2_user.id, "lead should be assigned to G2 agent")
        self.assertIsNone(lead.required_grade_id, "required_grade should be None after direct assignment")


class BacklogHonorsRequiredGradeTest(RolloverToPoolTestBase):
    """Backlog processor should only assign grade-locked leads to matching agents."""

    def test_find_existing_skips_wrong_grade(self):
        """_find_existing_lead_for_agent skips leads whose required_grade doesn't match."""
        now = timezone.now()
        lead = Lead.objects.create(
            name="Grade Locked Lead",
            mobile="9000000003",
            source=self.source,
            is_assignable=True,
            assigned_to=None,
            required_grade=self.grade_g2,
        )
        # Create a prior assignment so the lead shows up as "existing"
        old_assign = LeadAssignment.objects.create(
            lead=lead,
            rule=self.rule_g1,
            agent=self.g1_user,
            is_active=False,
            unassigned_at=now - timedelta(hours=1),
            visible_from=now - timedelta(days=3),
        )
        LeadAssignment.objects.filter(id=old_assign.id).update(
            assigned_at=now - timedelta(days=3),
        )

        # G1 agent should NOT pick up a lead requiring G2
        result = _find_existing_lead_for_agent(
            agent=self.g1_profile, language_ids=set(), now=now,
        )
        self.assertIsNone(result, "G1 agent should not pick up a lead requiring G2")

    def test_find_existing_picks_matching_grade(self):
        """_find_existing_lead_for_agent picks up leads whose required_grade matches."""
        now = timezone.now()
        lead = Lead.objects.create(
            name="Grade Locked Lead Match",
            mobile="9000000004",
            source=self.source,
            is_assignable=True,
            assigned_to=None,
            required_grade=self.grade_g2,
        )
        old_assign = LeadAssignment.objects.create(
            lead=lead,
            rule=self.rule_g1,
            agent=self.g1_user,
            is_active=False,
            unassigned_at=now - timedelta(hours=1),
            visible_from=now - timedelta(days=3),
        )
        LeadAssignment.objects.filter(id=old_assign.id).update(
            assigned_at=now - timedelta(days=3),
            unassigned_at=now - timedelta(hours=1),
        )

        # G2 agent SHOULD pick up a lead requiring G2
        result = _find_existing_lead_for_agent(
            agent=self.g2_profile, language_ids=set(), now=now,
        )
        self.assertIsNotNone(result, "G2 agent should pick up a lead requiring G2")
        self.assertEqual(result[0].id, lead.id)

    def test_new_lead_path_excludes_grade_locked(self):
        """New-lead path in attempt_assign_lead_to_agent should not pick up grade-locked leads."""
        now = timezone.now()
        # Create a lead with required_grade set but NO prior assignments
        lead = Lead.objects.create(
            name="Grade Locked No Assign",
            mobile="9000000005",
            source=self.source,
            is_assignable=True,
            assigned_to=None,
            required_grade=self.grade_g2,
        )

        # G1 agent should not pick it up via new-lead path
        # (It also shouldn't be picked up via existing-lead path since no LeadAssignment exists)
        with patch("apps.leads.services.notification_assignment.has_pending_notifications", return_value=False):
            result = attempt_assign_lead_to_agent(agent_id=self.g1_user.id)
        self.assertIsNone(result, "G1 agent should not pick up grade-locked lead via new-lead path")


class AssignmentClearsRequiredGradeTest(RolloverToPoolTestBase):
    """Successful assignment should clear required_grade."""

    def test_create_assignment_clears_required_grade(self):
        """_create_assignment should set required_grade=None on successful assignment."""
        now = timezone.now()
        lead = Lead.objects.create(
            name="Grade Clear Lead",
            mobile="9000000006",
            source=self.source,
            is_assignable=True,
            assigned_to=None,
            required_grade=self.grade_g2,
        )
        # Must have the required_grade set
        self.assertEqual(lead.required_grade_id, "G2")

        _create_assignment(lead=lead, rule=self.rule_g2, agent=self.g2_profile, now=now)

        lead.refresh_from_db()
        self.assertIsNone(lead.required_grade_id, "required_grade should be cleared after assignment")
        self.assertEqual(lead.assigned_to_id, self.g2_user.id)


class BacklogRefactorInvariantTest(RolloverToPoolTestBase):
    """Invariant tests for the refactored per-rule _find_existing_lead_for_agent.

    These tests cover the four structural invariants introduced by the
    refactor that converted the function from a single-shot pool scan to a
    per-rule loop:

    1. If no rule covers the agent's grade, the function short-circuits
       to None — even if the pool is non-empty.
    2. The candidate set is restricted to the rule's ``sources``.
    3. When the rule has ``use_language_filter=True``, the candidate set
       is restricted by the agent's ``language_ids`` (with the IS NULL
       branch preserved).
    4. The rollover chain reroutes the assignment to the rollover rule
       (``rollover_grade``) when the prior assignment on the original
       rule has exceeded ``rollover_after_days``.
    """

    def test_no_rule_for_agent_grade_returns_none(self):
        """An agent whose grade has no matching rule should get None even if the pool is non-empty."""
        now = timezone.now()
        grade_g3 = Grade.objects.create(code="G3", max_active_leads=0)

        g3_user = User.objects.create_user(
            email="g3_agent@test.com", password="test", name="G3 Agent"
        )
        g3_user.groups.add(self.agent_group)
        g3_user.last_login = timezone.now()
        g3_user.save(update_fields=["last_login"])
        g3_profile = AgentProfile.objects.create(
            user=g3_user, grade=grade_g3, team=self.team,
            is_online=True, is_accepting_leads=True,
            agent_id="g3_agent_id", mobile="9000000013",
        )
        g3_profile.languages.clear()

        # Pool lead: assignable, unassigned, with a prior assignment so it
        # would qualify as an "existing" lead if the function ever reached
        # the candidate iteration. The function must short-circuit before
        # touching it.
        pool_lead = Lead.objects.create(
            name="Pool Lead For G3",
            mobile="9000001001",
            source=self.source,
            is_assignable=True,
            assigned_to=None,
        )
        prior = LeadAssignment.objects.create(
            lead=pool_lead,
            rule=self.rule_g1,
            agent=self.g1_user,
            is_active=False,
            unassigned_at=now - timedelta(hours=1),
            visible_from=now - timedelta(days=3),
        )
        LeadAssignment.objects.filter(id=prior.id).update(
            assigned_at=now - timedelta(days=3),
        )

        # Confirm pool is non-empty (sanity).
        self.assertTrue(
            Lead.objects.filter(is_assignable=True, assigned_to__isnull=True).exists(),
            "Pool should contain at least one assignable unassigned lead",
        )

        # The base fixtures created rule_g1 (grade=G1) and rule_g2 (grade=G2).
        # No rule has grade=G3, so the function must return None immediately
        # after the empty-rules check.
        result = _find_existing_lead_for_agent(
            agent=g3_profile, language_ids=set(), now=now,
        )
        self.assertIsNone(
            result,
            "G3 agent (no rule) must not pick up any lead, even from a non-empty pool",
        )

    def test_candidate_set_respects_rule_sources(self):
        """Leads from a source not bound to the agent's rule must never be picked up."""
        now = timezone.now()
        other_source = AgentSource.objects.create(name="other-source")

        # Lead in cls.source (covered by rule_g1).
        lead_in_rule_source = Lead.objects.create(
            name="Lead In Rule Source",
            mobile="9000002001",
            source=self.source,
            is_assignable=True,
            assigned_to=None,
        )
        # Keep the prior assignment under the rollover threshold (rule_g1
        # has rollover_after_days=1 = 1440 min) so the effective_rule stays
        # as rule_g1 — otherwise the rollover chain would reroute the lead
        # to rule_g2 (G2) and a G1 agent could not pick it up.
        prior_in_rule = LeadAssignment.objects.create(
            lead=lead_in_rule_source,
            rule=self.rule_g1,
            agent=self.g1_user,
            is_active=False,
            unassigned_at=now - timedelta(minutes=30),
            visible_from=now - timedelta(hours=2),
        )
        LeadAssignment.objects.filter(id=prior_in_rule.id).update(
            assigned_at=now - timedelta(hours=2),
        )

        # Lead in other_source (NOT covered by rule_g1 — rule_g1 only has cls.source).
        lead_outside_rule_source = Lead.objects.create(
            name="Lead Outside Rule Source",
            mobile="9000002002",
            source=other_source,
            is_assignable=True,
            assigned_to=None,
        )
        prior_outside = LeadAssignment.objects.create(
            lead=lead_outside_rule_source,
            rule=self.rule_g1,
            agent=self.g1_user,
            is_active=False,
            unassigned_at=now - timedelta(minutes=30),
            visible_from=now - timedelta(hours=2),
        )
        LeadAssignment.objects.filter(id=prior_outside.id).update(
            assigned_at=now - timedelta(hours=2),
        )

        # Use g1_profile whose rule (rule_g1) covers only cls.source.
        result = _find_existing_lead_for_agent(
            agent=self.g1_profile, language_ids=set(), now=now,
        )

        self.assertIsNotNone(
            result,
            "G1 agent should pick up a lead from a covered source",
        )
        self.assertEqual(
            result[0].source_id, self.source.id,
            "Picked lead must come from a source bound to the agent's rule",
        )
        self.assertNotEqual(
            result[0].id, lead_outside_rule_source.id,
            "Lead in other_source must never be picked up by a rule that only covers cls.source",
        )
        self.assertEqual(
            result[0].id, lead_in_rule_source.id,
            "G1 agent should pick the assignable, unassigned lead in the rule's source set",
        )

    def test_candidate_set_respects_language_filter(self):
        """When a rule has use_language_filter=True, the candidate set must respect the agent's languages."""
        now = timezone.now()
        matched_lang = AgentLanguage.objects.create(name="invariant-matched")
        other_lang = AgentLanguage.objects.create(name="invariant-other")

        # Deactivate the base-class rules so only the new language-filtered
        # rule applies during this test. The transaction rollback restores
        # them after the test.
        AssignmentRule.objects.filter(
            id__in=[self.rule_g1.id, self.rule_g2.id]
        ).update(is_active=False)

        # New rule: G1, use_language_filter=True, source=cls.source.
        # No rollover configured — effective_rule must equal this rule.
        lang_rule = AssignmentRule.objects.create(
            name="G1 language-filtered rule",
            grade=self.grade_g1,
            use_for_new_leads=True,
            is_active=True,
            use_language_filter=True,
        )
        lang_rule.sources.add(self.source)

        # Equip g1_profile with the matched language only.
        self.g1_profile.languages.set([matched_lang])

        # lead_a: language matches.
        lead_a = Lead.objects.create(
            name="Lead A Matched",
            mobile="9000003001",
            source=self.source,
            is_assignable=True,
            assigned_to=None,
            language=matched_lang,
        )
        prior_a = LeadAssignment.objects.create(
            lead=lead_a,
            rule=lang_rule,
            agent=self.g1_user,
            is_active=False,
            unassigned_at=now - timedelta(hours=1),
            visible_from=now - timedelta(days=3),
        )
        LeadAssignment.objects.filter(id=prior_a.id).update(
            assigned_at=now - timedelta(hours=3),
        )

        # lead_b: language does NOT match — must be excluded by the SQL filter.
        lead_b = Lead.objects.create(
            name="Lead B Mismatched",
            mobile="9000003002",
            source=self.source,
            is_assignable=True,
            assigned_to=None,
            language=other_lang,
        )
        prior_b = LeadAssignment.objects.create(
            lead=lead_b,
            rule=lang_rule,
            agent=self.g1_user,
            is_active=False,
            unassigned_at=now - timedelta(hours=1),
            visible_from=now - timedelta(days=3),
        )
        LeadAssignment.objects.filter(id=prior_b.id).update(
            assigned_at=now - timedelta(days=3),
        )

        # lead_c: language is NULL — must pass the IS NULL branch.
        lead_c = Lead.objects.create(
            name="Lead C Null Language",
            mobile="9000003003",
            source=self.source,
            is_assignable=True,
            assigned_to=None,
            language=None,
        )
        prior_c = LeadAssignment.objects.create(
            lead=lead_c,
            rule=lang_rule,
            agent=self.g1_user,
            is_active=False,
            unassigned_at=now - timedelta(hours=1),
            visible_from=now - timedelta(days=3),
        )
        LeadAssignment.objects.filter(id=prior_c.id).update(
            assigned_at=now - timedelta(days=3),
        )

        result = _find_existing_lead_for_agent(
            agent=self.g1_profile, language_ids={matched_lang.id}, now=now,
        )

        self.assertIsNotNone(
            result,
            "Language-filtered rule should still match a lead with matching language (or NULL)",
        )
        # The returned lead must be either the language-matching one or
        # the NULL-language one — never the mismatched one.
        self.assertIn(
            result[0].id, {lead_a.id, lead_c.id},
            "Returned lead must be the matching-language lead or the NULL-language lead",
        )
        self.assertNotEqual(
            result[0].id, lead_b.id,
            "Lead with non-matching language must never be picked by a language-filtered rule",
        )
        self.assertIn(
            result[0].language_id, {matched_lang.id, None},
            "Returned lead's language must be either the matched language or NULL",
        )

    def test_rollover_chain_reroutes_to_matching_rule(self):
        """A prior assignment that exceeds the rule's rollover threshold must reroute to the rollover rule."""
        now = timezone.now()
        # Same fixture shape as test_find_existing_picks_matching_grade:
        # lead with required_grade=cls.grade_g2, prior assignment on rule_g1
        # assigned 3 days ago, unassigned 1 hour ago.
        lead = Lead.objects.create(
            name="Rollover Chain Reroute Lead",
            mobile="9000004001",
            source=self.source,
            is_assignable=True,
            assigned_to=None,
            required_grade=self.grade_g2,
        )
        prior = LeadAssignment.objects.create(
            lead=lead,
            rule=self.rule_g1,
            agent=self.g1_user,
            is_active=False,
            unassigned_at=now - timedelta(hours=1),
            visible_from=now - timedelta(days=3),
        )
        LeadAssignment.objects.filter(id=prior.id).update(
            assigned_at=now - timedelta(days=3),
            unassigned_at=now - timedelta(hours=1),
        )

        # rule_g1 has rollover_grade=G2 with rollover_after_days=1, so the
        # 3-day-old prior assignment must reroute through the rollover chain
        # to rule_g2 (which is what g2_profile's grade matches).
        result = _find_existing_lead_for_agent(
            agent=self.g2_profile, language_ids=set(), now=now,
        )

        self.assertIsNotNone(
            result,
            "G2 agent should pick up the rollover-eligible lead",
        )
        self.assertEqual(
            result[0].id, lead.id,
            "Returned lead must be the same lead that was rollover-released",
        )
        self.assertEqual(
            result[1].id, self.rule_g2.id,
            "Rollover chain must reroute the assignment to the rollover rule (rule_g2), not the original rule (rule_g1)",
        )
