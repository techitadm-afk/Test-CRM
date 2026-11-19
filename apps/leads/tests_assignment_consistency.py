from __future__ import annotations

from django.contrib.auth.models import Group
from django.test import TestCase

from apps.main.models import AgentProfile, AgentSource, Team, User
from apps.leads.models import AssignmentRule, Lead, LeadAssignment, LeadCall
from apps.leads.services.assignment_consistency import cleanup_notification_consistency
from apps.notifications.models import Notification


class AssignmentConsistencyRegressionTests(TestCase):
    def setUp(self):
        self.agent_group, _ = Group.objects.get_or_create(name="Agent")
        self.manager_group, _ = Group.objects.get_or_create(name="Manager")

        manager = User.objects.create_user(email="manager@test.com", name="Manager", password="x")
        manager.groups.add(self.manager_group)
        self.team = Team.objects.create(name="Team A", manager=manager)
        self.source = AgentSource.objects.create(name="WhatsApp")

        self.agent = User.objects.create_user(email="agent@test.com", name="Agent", password="x")
        self.agent.groups.add(self.agent_group)
        AgentProfile.objects.create(
            user=self.agent,
            agent_id="AG-1",
            mobile="9000000001",
            grade_id=AgentProfile.Grade.G1_WFO,
            team=self.team,
            is_online=True,
        )

        self.rule = AssignmentRule.objects.create(
            grade_id=AgentProfile.Grade.G1_WFO,
            use_for_new_leads=True,
            use_language_filter=True,
            language_fallback_to_any=False,
            use_online_filter=True,
            online_fallback_to_offline=False,
            is_active=True,
        )
        self.rule.sources.add(self.source)

    def test_cleanup_does_not_recreate_call_notification_after_connected_attempt(self):
        lead = Lead.objects.create(
            name="Lead 1",
            mobile="9000000000",
            source=self.source,
            is_assignable=True,
            assigned_to=self.agent,
            assigned_team=self.team,
        )
        LeadAssignment.objects.create(
            lead=lead,
            rule=self.rule,
            agent=self.agent,
            is_active=True,
        )
        LeadCall.objects.create(
            lead=lead,
            agent=self.agent,
            call_connected=True,
            status=LeadCall.Status.ANSWERED,
        )
        Notification.objects.create(
            user=self.agent,
            type="lead",
            action="call",
            reference_id=lead.id,
            title="Stale",
            message="Stale",
            is_cleared=False,
        )

        summary = cleanup_notification_consistency(batch_size=100)

        self.assertGreaterEqual(summary["cleared_stale"], 1)
        self.assertFalse(
            Notification.objects.filter(
                user=self.agent,
                reference_id=lead.id,
                action="call",
                is_cleared=False,
            ).exists()
        )

    def test_cleanup_keeps_reminder_notification_after_connected_attempt(self):
        lead = Lead.objects.create(
            name="Lead 2",
            mobile="9000000002",
            source=self.source,
            is_assignable=True,
            assigned_to=self.agent,
            assigned_team=self.team,
        )
        LeadAssignment.objects.create(
            lead=lead,
            rule=self.rule,
            agent=self.agent,
            is_active=True,
        )
        LeadCall.objects.create(
            lead=lead,
            agent=self.agent,
            call_connected=True,
            status=LeadCall.Status.ANSWERED,
        )
        Notification.objects.create(
            user=self.agent,
            type="reminder",
            action="call",
            reference_id=lead.id,
            title="Lead Reminder Due",
            message="Call this lead",
            is_cleared=False,
        )

        cleanup_notification_consistency(batch_size=100)

        self.assertTrue(
            Notification.objects.filter(
                user=self.agent,
                type="reminder",
                reference_id=lead.id,
                is_cleared=False,
            ).exists()
        )
