from datetime import datetime, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.integrations.constants import WebhookSource
from apps.leads.constants import LeadActivityType, LeadStage, LeadStatus
from apps.leads.models import AssignmentRule, Lead, LeadActivity, LeadAssignment, LeadCall
from apps.leads.services.assignment import AssignmentService
from apps.leads.services.assignment_consistency import reconcile_notifications_for_lead
from apps.leads.services.lead_mutations import create_or_update_lead
from apps.leads.services.notification_assignment import process_online_agents_backlog
from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Grade, Team
from apps.notifications.models import Notification
from apps.notifications.services.notification_service import (
    create_account_opened_notification,
    has_pending_notifications,
)

User = get_user_model()


class AccountOpenHandlingTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email="manager@example.test",
            password="password",
            name="Manager",
            is_staff=True,
        )
        self.manager.groups.add(Group.objects.get_or_create(name="Manager")[0])
        self.team = Team.objects.create(name="Test Team", manager=self.manager)

        self.agent_user = User.objects.create_user(
            email="agent@example.test",
            password="password",
            name="Agent One",
            is_staff=True,
            last_login=timezone.now(),
        )
        self.agent_user.groups.add(Group.objects.get_or_create(name="Agent")[0])
        self.grade = Grade.objects.get_or_create(code=AgentProfile.Grade.G1_WFO, defaults={"name": "G1", "max_active_leads": 10})[0]
        self.agent_profile = AgentProfile.objects.create(
            user=self.agent_user,
            agent_id="agt_001",
            mobile="9876543210",
            team=self.team,
            grade=self.grade,
            is_online=True,
            is_accepting_leads=True,
        )

        self.source = AgentSource.objects.get_or_create(name="Web")[0]
        self.language = AgentLanguage.objects.get_or_create(name="English")[0]
        self.agent_profile.languages.add(self.language)

        self.rule = AssignmentRule.objects.create(
            name="Web G1 Rule",
            grade=self.grade,
            is_active=True,
            use_for_new_leads=True,
            use_language_filter=False,
            priority=1,
        )
        self.rule.sources.add(self.source)

        self.client = Client()

    def test_assigned_lead_receives_account_info_creates_non_blocking_notification(self):
        """Case 1: Lead assigned_to is not null and no FTD -> send info non-blocking notification."""
        lead = Lead.objects.create(
            name="Assigned Lead",
            mobile="9999991001",
            source=self.source,
            language=self.language,
            assigned_to=self.agent_user,
            assigned_team=self.team,
            stage=LeadStage.START,
            status=LeadStatus.OPEN,
        )

        payload = {
            "name": "Assigned Lead",
            "account_id": "ACC-12345",
            "account_open_date": "2026-08-21T10:00:00Z",
            "source": self.source.name,
        }

        with patch("apps.notifications.services.notification_service.notify_group") as mock_notify:
            updated_lead = create_or_update_lead(mobile=lead.mobile, data=payload, source=self.source.name)

        updated_lead.refresh_from_db()
        self.assertEqual(updated_lead.ark_account_id, "ACC-12345")
        self.assertIsNotNone(updated_lead.account_open_date)

        # 1. Notification should exist
        notif = Notification.objects.filter(user=self.agent_user, reference_id=lead.id, action="info").first()
        self.assertIsNotNone(notif)
        self.assertEqual(notif.title, "Account Opened")
        self.assertEqual(notif.type, "lead")
        self.assertEqual(notif.action, "info")
        self.assertIn("ACC-12345", notif.message)
        self.assertFalse(notif.is_cleared)
        self.assertEqual(notif.extra_data.get("account_id"), "ACC-12345")
        self.assertFalse(notif.extra_data.get("is_blocking"))

        # 2. Non-blocking invariant: has_pending_notifications must return False
        self.assertFalse(has_pending_notifications(user_id=self.agent_user.id))

        # 3. Agent is NOT excluded from candidate agents pool
        service = AssignmentService()
        candidates = service._get_candidate_agents_for_grade(grade=self.grade.code, lead=lead, use_language_filter=False)
        self.assertIn(self.agent_profile, candidates)

        # 4. WebSocket notification dispatched
        mock_notify.assert_called()
        dispatched_events = [call.kwargs.get("payload", {}).get("event") for call in mock_notify.call_args_list]
        self.assertIn("lead_account_opened", dispatched_events)

    def test_unassigned_lead_receives_account_info_treated_as_new_lead_and_assigned(self):
        """Case 2: Lead assigned_to is null and no FTD -> treated as new lead & assignment rule attached."""
        lead = Lead.objects.create(
            name="Unassigned Lead",
            mobile="9999991002",
            source=self.source,
            language=self.language,
            assigned_to=None,
            is_assignable=False,
            stage=LeadStage.START,
            status=LeadStatus.FOLLOW_UP,
        )

        payload = {
            "name": "Unassigned Lead",
            "account_id": "ACC-99999",
            "account_open_date": "2026-08-21T11:30:00Z",
            "source": self.source.name,
        }

        updated_lead = create_or_update_lead(mobile=lead.mobile, data=payload, source=self.source.name)

        updated_lead.refresh_from_db()
        self.assertEqual(updated_lead.ark_account_id, "ACC-99999")
        self.assertEqual(updated_lead.is_assignable, True)
        self.assertEqual(updated_lead.stage, LeadStage.PROGRESS)
        self.assertEqual(updated_lead.status, LeadStatus.OPEN)

        # LeadActivity audit trail
        activity = LeadActivity.objects.filter(lead=updated_lead, type=LeadActivityType.SYSTEM_EVENT).first()
        self.assertIsNotNone(activity)
        self.assertEqual(activity.metadata.get("event"), "account_opened_new_lead")
        self.assertEqual(activity.metadata.get("account_id"), "ACC-99999")

        # Backlog assignment processes and assigns the lead with the active AssignmentRule
        assigned_count = process_online_agents_backlog(batch_size=10)
        self.assertEqual(assigned_count, 1)

        updated_lead.refresh_from_db()
        self.assertEqual(updated_lead.assigned_to, self.agent_user)
        active_assignment = LeadAssignment.objects.filter(lead=updated_lead, is_active=True).first()
        self.assertIsNotNone(active_assignment)
        self.assertEqual(active_assignment.rule, self.rule)
        self.assertEqual(active_assignment.agent, self.agent_user)

    def test_ftd_lead_receives_account_info_no_notification_no_reassignment(self):
        """Lead with FTD completed -> neither notification nor re-assignment is triggered."""
        lead = Lead.objects.create(
            name="FTD Lead",
            mobile="9999991003",
            source=self.source,
            language=self.language,
            assigned_to=self.agent_user,
            assigned_team=self.team,
            stage=LeadStage.STOP,
            status=LeadStatus.FTD,
            ftd_amount=Decimal("5000.00"),
            ftd_date=timezone.now(),
            is_assignable=False,
        )

        payload = {
            "name": "FTD Lead",
            "account_id": "ACC-FTD-1",
            "account_open_date": "2026-08-21T12:00:00Z",
            "source": self.source.name,
        }

        updated_lead = create_or_update_lead(mobile=lead.mobile, data=payload, source=self.source.name)
        updated_lead.refresh_from_db()

        # No info notification created
        notif = Notification.objects.filter(user=self.agent_user, reference_id=lead.id, action="info").first()
        self.assertIsNone(notif)

        # Stage and status remain STOP / FTD
        self.assertEqual(updated_lead.stage, LeadStage.STOP)
        self.assertEqual(updated_lead.status, LeadStatus.FTD)
        self.assertFalse(updated_lead.is_assignable)

    def test_partial_account_payload_does_not_trigger_account_opened_event(self):
        """Receiving only account_id or only account_open_date updates fields but skips account open event."""
        lead = Lead.objects.create(
            name="Partial Lead",
            mobile="9999991004",
            source=self.source,
            language=self.language,
            assigned_to=self.agent_user,
            stage=LeadStage.START,
        )

        # Only account_id
        create_or_update_lead(mobile=lead.mobile, data={"account_id": "ACC-PARTIAL-1"}, source=self.source.name)
        lead.refresh_from_db()
        self.assertEqual(lead.ark_account_id, "ACC-PARTIAL-1")
        self.assertIsNone(lead.account_open_date)
        self.assertFalse(Notification.objects.filter(user=self.agent_user, reference_id=lead.id, action="info").exists())

    def test_notification_list_view_and_dismiss(self):
        """Notification list endpoint returns info notification and dismiss marks it cleared."""
        lead = Lead.objects.create(
            name="API Test Lead",
            mobile="9999991005",
            source=self.source,
            language=self.language,
            assigned_to=self.agent_user,
        )

        notif = create_account_opened_notification(
            user_id=self.agent_user.id,
            lead_id=lead.id,
            account_id="ACC-API-1",
            account_open_date=datetime(2026, 8, 21, 10, 0, 0, tzinfo=dt_timezone.utc),
        )
        self.assertIsNotNone(notif)

        self.client.force_login(self.agent_user)
        list_resp = self.client.get(reverse("notifications_list"))
        self.assertEqual(list_resp.status_code, 200)
        data = list_resp.json()
        self.assertTrue(data.get("ok"))
        results = data.get("results", [])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["action"], "info")
        self.assertEqual(results[0]["lead_context"]["lead_id"], lead.lead_code)

        # Dismiss notification
        dismiss_resp = self.client.post(reverse("notification_clear", args=[notif.id]))
        self.assertEqual(dismiss_resp.status_code, 200)
        notif.refresh_from_db()
        self.assertTrue(notif.is_cleared)

    def test_reconcile_notifications_preserves_info_notification(self):
        """reconcile_notifications_for_lead does not clear user informational notifications."""
        lead = Lead.objects.create(
            name="Reconcile Lead",
            mobile="9999991006",
            source=self.source,
            language=self.language,
            assigned_to=self.agent_user,
        )

        notif = create_account_opened_notification(
            user_id=self.agent_user.id,
            lead_id=lead.id,
            account_id="ACC-REC-1",
            account_open_date=timezone.now(),
        )
        self.assertIsNotNone(notif)
        self.assertFalse(notif.is_cleared)

        # Run assignment consistency reconciliation
        reconcile_notifications_for_lead(lead_id=lead.id)

        notif.refresh_from_db()
        self.assertFalse(notif.is_cleared, "Info notification should not be cleared by reconcile_notifications_for_lead")

    def test_zero_and_timestamp_formats_for_account_open_date(self):
        """0 or '0' are treated as None, while ms and sec timestamps are parsed correctly."""
        # 1. 0 as account_open_date should be None
        lead_zero = Lead.objects.create(name="Zero Date Lead", mobile="9999991007", source=self.source, assigned_to=self.agent_user)
        create_or_update_lead(mobile=lead_zero.mobile, data={"account_id": "ACC-0-1", "account_open_date": 0}, source=self.source.name)
        lead_zero.refresh_from_db()
        self.assertIsNone(lead_zero.account_open_date)
        self.assertFalse(Notification.objects.filter(user=self.agent_user, reference_id=lead_zero.id, action="info").exists())

        # 2. '0' string as account_open_date should be None
        create_or_update_lead(mobile=lead_zero.mobile, data={"account_id": "ACC-0-1", "account_open_date": "0"}, source=self.source.name)
        lead_zero.refresh_from_db()
        self.assertIsNone(lead_zero.account_open_date)

        # 3. Unix second timestamp (10 digits)
        create_or_update_lead(mobile=lead_zero.mobile, data={"account_id": "ACC-0-1", "account_open_date": 1776017037}, source=self.source.name)
        lead_zero.refresh_from_db()
        self.assertIsNotNone(lead_zero.account_open_date)
        self.assertTrue(Notification.objects.filter(user=self.agent_user, reference_id=lead_zero.id, action="info").exists())

        # 4. Unix millisecond timestamp (13 digits)
        lead_ms = Lead.objects.create(name="MS Date Lead", mobile="9999991008", source=self.source, assigned_to=self.agent_user)
        create_or_update_lead(mobile=lead_ms.mobile, data={"account_id": "ACC-MS-1", "account_open_date": 1776017037000}, source=self.source.name)
        lead_ms.refresh_from_db()
        self.assertIsNotNone(lead_ms.account_open_date)
        self.assertEqual(lead_ms.account_open_date.year, lead_zero.account_open_date.year)

    def test_unassigned_lead_with_legacy_null_rule_assignment_receives_account_open_and_assigned(self):
        """Older lead with historical rule=NULL assignment is assigned via new-lead rules upon account open."""
        lead = Lead.objects.create(
            name="Legacy Unassigned Lead",
            mobile="9999991009",
            source=self.source,
            language=self.language,
            assigned_to=None,
            is_assignable=True,
            stage=LeadStage.START,
            status=LeadStatus.OPEN,
        )
        # Create historical assignment with rule=None (legacy manual or import)
        LeadAssignment.objects.create(
            lead=lead,
            agent=self.agent_user,
            rule=None,
            is_active=False,
            unassigned_at=timezone.now(),
        )

        payload = {
            "name": "Legacy Unassigned Lead",
            "account_id": "ACC-LEGACY-1",
            "account_open_date": "2026-08-22T08:00:00Z",
            "source": self.source.name,
        }
        create_or_update_lead(mobile=lead.mobile, data=payload, source=self.source.name)

        lead.refresh_from_db()
        self.assertEqual(lead.ark_account_id, "ACC-LEGACY-1")
        self.assertEqual(lead.stage, LeadStage.PROGRESS)

        # Backlog assignment processes and assigns the lead with active AssignmentRule
        assigned_count = process_online_agents_backlog(batch_size=10)
        self.assertEqual(assigned_count, 1)

        lead.refresh_from_db()
        self.assertEqual(lead.assigned_to, self.agent_user)
        active_assignment = LeadAssignment.objects.filter(lead=lead, is_active=True).first()
        self.assertIsNotNone(active_assignment)
        self.assertEqual(active_assignment.rule, self.rule)

    def test_unassigned_lead_with_expired_rollover_rule_receives_account_open_and_assigned(self):
        """Lead with past expired rollover rule is assigned via fresh new-lead rule on account open."""
        # Create an old rollover rule
        rollover_rule = AssignmentRule.objects.create(
            name="Old Rollover Rule",
            grade=self.grade,
            is_active=True,
            use_for_new_leads=False,
            rollover_after_days=7,
            priority=10,
        )
        rollover_rule.sources.add(self.source)

        lead = Lead.objects.create(
            name="Old Rolled Over Lead",
            mobile="9999991010",
            source=self.source,
            language=self.language,
            assigned_to=None,
            is_assignable=True,
            stage=LeadStage.START,
            status=LeadStatus.OPEN,
        )
        # Historical assignment with the old rollover rule, assigned 30 days ago
        la_old = LeadAssignment.objects.create(
            lead=lead,
            agent=self.agent_user,
            rule=rollover_rule,
            is_active=False,
            unassigned_at=timezone.now() - timezone.timedelta(days=20),
        )
        LeadAssignment.objects.filter(id=la_old.id).update(assigned_at=timezone.now() - timezone.timedelta(days=30))

        payload = {
            "name": "Old Rolled Over Lead",
            "account_id": "ACC-ROLLOVER-1",
            "account_open_date": "2026-08-22T08:30:00Z",
            "source": self.source.name,
        }
        create_or_update_lead(mobile=lead.mobile, data=payload, source=self.source.name)

        lead.refresh_from_db()
        assigned_count = process_online_agents_backlog(batch_size=10)
        self.assertEqual(assigned_count, 1)

        lead.refresh_from_db()
        self.assertEqual(lead.assigned_to, self.agent_user)
        active_assignment = LeadAssignment.objects.filter(lead=lead, is_active=True).first()
        self.assertIsNotNone(active_assignment)
        self.assertEqual(active_assignment.rule, self.rule)  # Uses fresh new-lead rule (self.rule), not rollover_rule

    def test_unassigned_lead_with_past_connected_calls_receives_account_open_and_assigned(self):
        """Lead with past connected calls is still treated as fresh lead upon account opening."""
        lead = Lead.objects.create(
            name="Past Call Lead",
            mobile="9999991011",
            source=self.source,
            language=self.language,
            assigned_to=None,
            is_assignable=True,
            stage=LeadStage.START,
            status=LeadStatus.OPEN,
        )
        # Create a historical assignment and a connected call in the past
        la_past = LeadAssignment.objects.create(
            lead=lead,
            agent=self.agent_user,
            rule=self.rule,
            is_active=False,
            unassigned_at=timezone.now() - timezone.timedelta(days=5),
        )
        LeadAssignment.objects.filter(id=la_past.id).update(assigned_at=timezone.now() - timezone.timedelta(days=10))
        call = LeadCall.objects.create(
            lead=lead,
            agent=self.agent_user,
            call_connected=True,
            is_outgoing=True,
            status="ANSWERED",
            ended_at=timezone.now() - timezone.timedelta(days=10),
        )
        LeadCall.objects.filter(id=call.id).update(placed_at=timezone.now() - timezone.timedelta(days=10))

        payload = {
            "name": "Past Call Lead",
            "account_id": "ACC-CALL-1",
            "account_open_date": "2026-08-22T09:00:00Z",
            "source": self.source.name,
        }
        create_or_update_lead(mobile=lead.mobile, data=payload, source=self.source.name)

        lead.refresh_from_db()
        assigned_count = process_online_agents_backlog(batch_size=10)
        self.assertEqual(assigned_count, 1)

        lead.refresh_from_db()
        self.assertEqual(lead.assigned_to, self.agent_user)
