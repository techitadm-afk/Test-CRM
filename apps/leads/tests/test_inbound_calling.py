from datetime import timedelta
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.utils import timezone
from apps.main.models import AgentProfile, Team, Grade
from apps.leads.constants import LeadActivityType
from apps.leads.models import Lead, LeadCall, LeadCallWebhook, LeadActivity, LeadAssignment
from apps.leads.services.calling import ingest_smartflo_webhook
from apps.leads.services.assignment import AssignmentService
from apps.leads.services.notification_assignment import _get_agent_claimed_count_today
from apps.reports.services.agent_summary import report_queryset as live_report_qs
from apps.reports.services.historical_summary import report_queryset as historical_report_qs

User = get_user_model()


class InboundCallTrackingTests(TestCase):
    """Test suite for inbound call tracking, capacity limits, and reports."""

    def setUp(self):
        self.agent_group, _ = Group.objects.get_or_create(name="Agent")
        self.manager_group, _ = Group.objects.get_or_create(name="Manager")
        self.manager_user = User.objects.create_user(
            email="manager_inbound@test.com", password="testpassword", name="Inbound Manager", is_staff=True
        )
        self.manager_user.groups.add(self.manager_group)

        self.team = Team.objects.create(name="Support Team", manager=self.manager_user)
        self.grade_g1 = Grade.objects.get_or_create(code="G1_WFO", defaults={"max_active_leads": 0})[0]

        # Create Agent
        self.agent_user = User.objects.create_user(
            email="bob@test.com",
            password="testpassword",
            name="Bob Agent",
            is_staff=True,
        )
        self.agent_user.groups.add(self.agent_group)
        self.agent_profile = AgentProfile.objects.create(
            user=self.agent_user,
            agent_id="bob_agent_id",
            mobile="7965800447",  # 10-digit mobile
            grade=self.grade_g1,
            team=self.team,
            is_online=True,
            is_accepting_leads=True,
        )

        # Create Lead
        self.lead = Lead.objects.create(
            mobile="6260626116",  # 10-digit mobile
            name="Jane Customer",
        )

        # Setup standard inbound payloads
        self.answered_payload = {
            "uuid": "6a1ae8cb488e4",
            "call_to_number": "917965800447",
            "caller_id_number": "6260626116",
            "start_stamp": "2026-05-30 19:10:27",
            "answer_agent_number": "+917965800447",
            "call_id": "HYD8-T10-1780148426.386218",
            "call_status": "Answered",
            "direction": "inbound",
            "billsec": "43",
            "duration": "43",
            "recording_url": "https://cloudphone.tatateleservices.com/file/recording",
            "end_stamp": "2026-05-30 19:11:13",
        }

        self.missed_payload = {
            "uuid": "6a1ae8cb488e4-missed",
            "call_to_number": "917965800447",
            "caller_id_number": "6260626116",
            "start_stamp": "2026-05-30 19:10:27",
            "call_id": "HYD8-T10-1780148426.999999",
            "call_status": "Missed",
            "direction": "inbound",
            "billsec": "0",
            "duration": "0",
            "end_stamp": "2026-05-30 19:10:35",
        }

    def test_ingest_inbound_answered_call_success(self):
        """Verify successful ingestion of inbound answered call matching agent and lead."""
        webhook = ingest_smartflo_webhook(payload=self.answered_payload)

        # Verify LeadCallWebhook is created
        self.assertIsNotNone(webhook)
        self.assertEqual(webhook.call_id, "HYD8-T10-1780148426.386218")
        self.assertEqual(webhook.call_status, "answered")

        # Verify LeadCall properties
        call = webhook.lead_call
        self.assertIsNotNone(call)
        self.assertEqual(call.lead, self.lead)
        self.assertEqual(call.agent, self.agent_user)
        self.assertFalse(call.is_outgoing)
        self.assertEqual(call.inbound_sec, 43)
        self.assertIsNone(call.outbound_sec)
        self.assertEqual(call.status, LeadCall.Status.ANSWERED)
        self.assertTrue(call.call_connected)
        self.assertEqual(call.recording_url, "https://cloudphone.tatateleservices.com/file/recording")

        # Verify LeadActivity creation
        activity = LeadActivity.objects.filter(lead=self.lead, type=LeadActivityType.CALL_RECEIVED).first()
        self.assertIsNotNone(activity)
        self.assertEqual(activity.created_by, self.agent_user)
        self.assertEqual(activity.metadata["event"], "call_received")
        self.assertEqual(activity.metadata["inbound_sec"], 43)
        self.assertTrue(activity.metadata["is_answered"])

    def test_ingest_inbound_missed_call(self):
        """Verify ingestion of inbound missed call."""
        webhook = ingest_smartflo_webhook(payload=self.missed_payload)

        call = webhook.lead_call
        self.assertIsNotNone(call)
        self.assertEqual(call.lead, self.lead)
        self.assertFalse(call.is_outgoing)
        self.assertEqual(call.inbound_sec, 0)
        self.assertEqual(call.status, LeadCall.Status.MISSED)
        self.assertFalse(call.call_connected)

        # Verify LeadActivity is still created for missed calls
        activity = LeadActivity.objects.filter(lead=self.lead, type=LeadActivityType.CALL_RECEIVED).first()
        self.assertIsNotNone(activity)
        self.assertFalse(activity.metadata["is_answered"])

    def test_ingest_no_lead_match(self):
        """Verify ingestion when lead is not found (should create LeadCall with null lead)."""
        payload = self.answered_payload.copy()
        payload["caller_id_number"] = "9999999999"  # unmatched number
        payload["call_id"] = "HYD8-T10-unmatched-lead"

        webhook = ingest_smartflo_webhook(payload=payload)
        call = webhook.lead_call

        self.assertIsNotNone(call)
        self.assertIsNone(call.lead)
        self.assertEqual(call.agent, self.agent_user)

    def test_ingest_no_agent_match(self):
        """Verify ingestion when agent is not found (should create LeadCall with null agent)."""
        payload = self.answered_payload.copy()
        payload["answer_agent_number"] = "+919999999999"  # unmatched agent number
        payload["call_id"] = "HYD8-T10-unmatched-agent"

        webhook = ingest_smartflo_webhook(payload=payload)
        call = webhook.lead_call

        self.assertIsNotNone(call)
        self.assertEqual(call.lead, self.lead)
        self.assertIsNone(call.agent)

    def test_ingest_inbound_deduplication(self):
        """Verify webhook deduplication using call_id + direction."""
        # 1st ingestion
        webhook1 = ingest_smartflo_webhook(payload=self.answered_payload)
        self.assertEqual(LeadCall.objects.count(), 1)
        self.assertEqual(LeadCallWebhook.objects.count(), 1)

        # 2nd ingestion (same payload/call_id)
        webhook2 = ingest_smartflo_webhook(payload=self.answered_payload)
        self.assertEqual(LeadCall.objects.count(), 1)  # No new call row
        self.assertEqual(LeadCallWebhook.objects.count(), 2)  # New webhook audit log row
        self.assertEqual(webhook1.lead_call, webhook2.lead_call)

    def test_capacity_filtering_excludes_inbound_calls(self):
        """Verify that inbound calls do not consume agent daily claiming capacity limit."""
        # Create a LeadAssignment today so it passes the notification_assignment capacity query
        LeadAssignment.objects.create(
            lead=self.lead,
            agent=self.agent_user,
            is_active=True,
            assigned_at=timezone.now(),
            visible_from=timezone.now(),
        )

        # Add outbound call that counts toward capacity
        LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent_user,
            vendor=LeadCall.Vendor.SMARTFLO,
            call_id="capacity-outbound",
            is_outgoing=True,
            call_connected=True,
            outbound_sec=120,
            placed_at=timezone.now(),
        )

        # Add inbound call (should NOT count toward capacity)
        LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent_user,
            vendor=LeadCall.Vendor.SMARTFLO,
            call_id="capacity-inbound",
            is_outgoing=False,
            call_connected=True,
            inbound_sec=180,
            placed_at=timezone.now(),
        )

        # Test both assignment capacity counting methods
        count_assignment = AssignmentService()._get_agent_claimed_count_today(self.agent_user.id)
        count_notification = _get_agent_claimed_count_today(self.agent_user.id)

        # Both should be 1 (only the outbound call counts)
        self.assertEqual(count_assignment, 1)
        self.assertEqual(count_notification, 1)

    def test_live_and_historical_call_reporting(self):
        """Verify live and historical reports aggregate inbound, outbound, and totals correctly."""
        # Clean existing calls to avoid noise
        LeadCall.objects.all().delete()

        # 1. Answered Outbound Call
        LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent_user,
            vendor=LeadCall.Vendor.SMARTFLO,
            call_id="rep-out-ans",
            is_outgoing=True,
            call_connected=True,
            outbound_sec=100,
            placed_at=timezone.now(),
        )

        # 2. Missed Outbound Call (call_connected=True, outbound_sec=0)
        LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent_user,
            vendor=LeadCall.Vendor.SMARTFLO,
            call_id="rep-out-miss",
            is_outgoing=True,
            call_connected=True,
            outbound_sec=0,
            placed_at=timezone.now(),
        )

        # 3. Answered Inbound Call
        LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent_user,
            vendor=LeadCall.Vendor.SMARTFLO,
            call_id="rep-in-ans",
            is_outgoing=False,
            call_connected=True,
            inbound_sec=50,
            placed_at=timezone.now(),
        )

        # 4. Missed Inbound Call
        LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent_user,
            vendor=LeadCall.Vendor.SMARTFLO,
            call_id="rep-in-miss",
            is_outgoing=False,
            call_connected=True,
            inbound_sec=0,
            placed_at=timezone.now(),
        )

        # Test Live Report
        live_qs = live_report_qs(self.agent_user)
        agent_live = live_qs.get(id=self.agent_user.id)

        # Totals (combined)
        self.assertEqual(agent_live.total_calls, 4)
        self.assertEqual(agent_live.answered_calls, 2)  # 1 out + 1 in answered
        self.assertEqual(agent_live.missed_calls, 2)    # 1 out + 1 in missed
        self.assertEqual(agent_live.talktime_sec, 150)  # 100 + 50

        # Outbound totals
        self.assertEqual(agent_live.outbound_total_calls, 2)
        self.assertEqual(agent_live.outbound_answered_calls, 1)
        self.assertEqual(agent_live.outbound_missed_calls, 1)
        self.assertEqual(agent_live.outbound_talktime_sec, 100)

        # Inbound totals
        self.assertEqual(agent_live.inbound_total_calls, 2)
        self.assertEqual(agent_live.inbound_answered_calls, 1)
        self.assertEqual(agent_live.inbound_missed_calls, 1)
        self.assertEqual(agent_live.inbound_talktime_sec, 50)

        # Test Historical Report
        start_dt = timezone.now() - timedelta(days=1)
        end_dt = timezone.now() + timedelta(days=1)
        hist_qs = historical_report_qs(self.agent_user, start_dt, end_dt)
        agent_hist = hist_qs.get(id=self.agent_user.id)

        # Totals (combined)
        self.assertEqual(agent_hist.total_calls, 4)
        self.assertEqual(agent_hist.answered_calls, 2)
        self.assertEqual(agent_hist.missed_calls, 2)
        self.assertEqual(agent_hist.talktime_sec, 150)

        # Outbound totals
        self.assertEqual(agent_hist.outbound_total_calls, 2)
        self.assertEqual(agent_hist.outbound_answered_calls, 1)
        self.assertEqual(agent_hist.outbound_missed_calls, 1)
        self.assertEqual(agent_hist.outbound_talktime_sec, 100)

        # Inbound totals
        self.assertEqual(agent_hist.inbound_total_calls, 2)
        self.assertEqual(agent_hist.inbound_answered_calls, 1)
        self.assertEqual(agent_hist.inbound_missed_calls, 1)
        self.assertEqual(agent_hist.inbound_talktime_sec, 50)

    def test_inbound_call_remark_pending_unassigned_lead(self):
        """Verify inbound call notifications and remark auto-clear on unassigned lead."""
        from apps.notifications.models import Notification
        from django.urls import reverse

        # 1. Answered Webhook (Inbound call starts/answered)
        answered_payload = self.answered_payload.copy()
        answered_payload["end_stamp"] = ""
        answered_payload["billsec"] = "0"
        answered_payload["duration"] = "0"
        
        webhook1 = ingest_smartflo_webhook(payload=answered_payload)
        call = webhook1.lead_call
        self.assertTrue(call.remark_pending)
        
        # Check Notification is created and has is_incoming=True in extra_data
        notif = Notification.objects.filter(user=self.agent_user, type="lead", action="remark_pending", reference_id=self.lead.id, is_cleared=False).first()
        self.assertIsNotNone(notif)
        self.assertTrue(notif.extra_data.get("is_incoming"))

        # Verify that notification list view returns is_incoming
        self.client.force_login(self.agent_user)
        list_url = reverse("notifications_list")
        response = self.client.get(list_url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        results = data.get("results", [])
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["is_incoming"])

        # Check follow-up modal view is view-only (lead unassigned)
        modal_url = reverse("admin:leads_lead_call_followup_modal", args=[self.lead.id])
        response = self.client.get(modal_url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json().get("view_only"))

        # 2. Ended Webhook (Inbound call completed)
        # Lead is NOT assigned to agent_user (it's unassigned)
        webhook2 = ingest_smartflo_webhook(payload=self.answered_payload)
        call.refresh_from_db()
        
        # Notification should be auto-cleared, and call.remark_pending should be False
        self.assertFalse(call.remark_pending)
        notif_exists = Notification.objects.filter(user=self.agent_user, type="lead", action="remark_pending", reference_id=self.lead.id, is_cleared=False).exists()
        self.assertFalse(notif_exists)

    def test_inbound_call_remark_pending_assigned_lead(self):
        """Verify inbound call notifications and remark NOT auto-cleared if lead is assigned to the agent."""
        from apps.notifications.models import Notification
        from django.urls import reverse

        # Assign lead to Bob Agent
        self.lead.assigned_to = self.agent_user
        self.lead.save()

        # 1. Answered Webhook
        answered_payload = self.answered_payload.copy()
        answered_payload["end_stamp"] = ""
        answered_payload["billsec"] = "0"
        answered_payload["duration"] = "0"
        
        webhook1 = ingest_smartflo_webhook(payload=answered_payload)
        call = webhook1.lead_call
        self.assertTrue(call.remark_pending)

        # Check follow-up modal view is NOT view-only (lead is assigned)
        self.client.force_login(self.agent_user)
        modal_url = reverse("admin:leads_lead_call_followup_modal", args=[self.lead.id])
        response = self.client.get(modal_url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json().get("view_only"))

        # 2. Ended Webhook
        webhook2 = ingest_smartflo_webhook(payload=self.answered_payload)
        call.refresh_from_db()

        # Notification should STILL be active and call.remark_pending should be True
        self.assertTrue(call.remark_pending)
        notif_exists = Notification.objects.filter(user=self.agent_user, type="lead", action="remark_pending", reference_id=self.lead.id, is_cleared=False).exists()
        self.assertTrue(notif_exists)

    def test_inbound_call_manual_dismiss(self):
        """Verify manual dismissal of inbound call notification."""
        from apps.notifications.models import Notification
        from django.urls import reverse

        # 1. Answered Webhook
        answered_payload = self.answered_payload.copy()
        answered_payload["end_stamp"] = ""
        answered_payload["billsec"] = "0"
        answered_payload["duration"] = "0"
        
        webhook1 = ingest_smartflo_webhook(payload=answered_payload)
        call = webhook1.lead_call
        self.assertTrue(call.remark_pending)

        notif = Notification.objects.filter(user=self.agent_user, type="lead", action="remark_pending", reference_id=self.lead.id, is_cleared=False).first()
        self.assertIsNotNone(notif)

        # 2. POST to clear endpoint
        self.client.force_login(self.agent_user)
        clear_url = reverse("notification_clear", args=[notif.id])
        response = self.client.post(clear_url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json().get("ok"))

        # Check notification is cleared, remark pending is false
        notif.refresh_from_db()
        self.assertTrue(notif.is_cleared)
        call.refresh_from_db()
        self.assertFalse(call.remark_pending)


    def test_inbound_call_manual_dismiss_idempotency_nonexistent(self):
        """Verify manual dismissal returns 200/ok when notification ID does not exist."""
        from django.urls import reverse
        self.client.force_login(self.agent_user)
        clear_url = reverse("notification_clear", args=[999999])
        response = self.client.post(clear_url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json().get("ok"))
        self.assertEqual(response.json().get("info"), "Notification does not exist")

    def test_inbound_call_manual_dismiss_idempotency_already_cleared(self):
        """Verify manual dismissal returns 200/ok when notification is already cleared."""
        from apps.notifications.models import Notification
        from django.urls import reverse
        
        # Create an already cleared notification
        notif = Notification.objects.create(
            user=self.agent_user,
            type="lead",
            action="remark_pending",
            reference_id=self.lead.id,
            is_cleared=True
        )
        
        self.client.force_login(self.agent_user)
        clear_url = reverse("notification_clear", args=[notif.id])
        response = self.client.post(clear_url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json().get("ok"))
        self.assertEqual(response.json().get("info"), "Already cleared")

    def test_inbound_call_manual_dismiss_unauthorized_user(self):
        """Verify manual dismissal returns 403 when notification belongs to another user."""
        from apps.notifications.models import Notification
        from django.contrib.auth import get_user_model
        from django.urls import reverse

        other_user = get_user_model().objects.create_user(
            email="other@ktcrm.local",
            password="testpassword",
            name="Other Agent",
            is_staff=True
        )
        
        # Create a notification belonging to self.agent_user
        notif = Notification.objects.create(
            user=self.agent_user,
            type="lead",
            action="remark_pending",
            reference_id=self.lead.id,
            is_cleared=False
        )
        
        # Log in as other_user and try to dismiss
        self.client.force_login(other_user)
        clear_url = reverse("notification_clear", args=[notif.id])
        response = self.client.post(clear_url)
        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json().get("ok"))
        self.assertEqual(response.json().get("error"), "Permission denied")

    def test_ingest_inbound_webhook_ignores_agent_leg(self):
        """Verify that inbound webhook ingestion ignores agent-leg calls (where caller is an agent)."""
        # Create a payload where caller_id_number matches bob's mobile
        agent_leg_payload = self.answered_payload.copy()
        agent_leg_payload["caller_id_number"] = "7965800447"  # Matches bob's mobile
        
        # Ingest it
        webhook = ingest_smartflo_webhook(payload=agent_leg_payload)
        
        # Verify LeadCallWebhook is created, but lead_call is None
        self.assertIsNotNone(webhook)
        self.assertIsNone(webhook.lead_call)
        
        # Verify no LeadCall was created/updated for this call_id
        self.assertFalse(LeadCall.objects.filter(call_id=webhook.call_id).exists())

    def test_ingest_inbound_webhook_prioritizes_outbound_sec(self):
        """Verify that inbound webhook ingestion prioritizes outbound_sec for duration."""
        payload_with_outbound_sec = self.answered_payload.copy()
        payload_with_outbound_sec["billsec"] = "43"
        payload_with_outbound_sec["duration"] = "43"
        payload_with_outbound_sec["outbound_sec"] = "35"  # Actual talk time
        
        webhook = ingest_smartflo_webhook(payload=payload_with_outbound_sec)
        
        call = webhook.lead_call
        self.assertIsNotNone(call)
        self.assertEqual(call.inbound_sec, 35)  # Prioritized outbound_sec



