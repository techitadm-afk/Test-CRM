"""Unit tests for the Smartflo call record fallback fetcher."""

from unittest.mock import MagicMock, patch

from django.test import TestCase
from django.contrib.auth import get_user_model
from django.utils import timezone

from apps.leads.models import Lead, LeadCall, LeadCallWebhook
from apps.leads.services.calling import (
    _normalize_api_payload,
    _apply_call_record_to_lead,
    process_call_record_by_ref_id,
    process_inbound_call_record_by_call_id,
    ingest_smartflo_webhook,
)
from apps.utils.calling import CallingProviderError

User = get_user_model()


class NormalizeApiPayloadTests(TestCase):
    """Tests for _normalize_api_payload()."""

    def test_normalizes_full_record(self):
        raw = {
            "count": 1,
            "results": [{
                "id": "6a118d89603d121fe34c8d7b",
                "call_id": "1779535229.372828",
                "uuid": "6a118d81c6027",
                "status": "missed",
                "reason": "cancel",
                "end_stamp": "2026-05-23 16:50:40",
                "call_duration": 6,
                "answered_seconds": 0,
                "recording_url": "https://cloud.tata.com/recording",
                "ref_id": "762162f0-e093-4cf3-9b5a-fb9bc892917f",
                "agent_number_with_prefix": "+917965806397",
                "caller_id_num": "+917965806397",
                "client_number": "+918707681377",
            }]
        }
        result = _normalize_api_payload(raw)

        self.assertEqual(result["call_status"], "missed")
        self.assertFalse(result["call_connected"])  # answered_seconds=0
        self.assertEqual(result["reason_key"], "cancel")
        self.assertEqual(result["outbound_sec"], 6)
        self.assertEqual(result["end_stamp"], "2026-05-23 16:50:40")
        self.assertEqual(result["recording_url"], "https://cloud.tata.com/recording")
        self.assertEqual(result["call_id"], "1779535229.372828")
        self.assertEqual(result["uuid"], "6a118d81c6027")
        self.assertEqual(result["agent_number"], "+917965806397")
        self.assertEqual(result["caller_id"], "+917965806397")
        self.assertEqual(result["destination_number"], "+918707681377")

    def test_answered_connected_flag(self):
        raw = {"results": [{"status": "answered", "answered_seconds": 30, "call_duration": 45}]}
        result = _normalize_api_payload(raw)
        self.assertTrue(result["call_connected"])

    def test_answered_uses_answered_seconds_for_duration(self):
        raw = {"results": [{"status": "answered", "answered_seconds": 30, "call_duration": 45}]}
        result = _normalize_api_payload(raw)
        self.assertEqual(result["outbound_sec"], 30)

    def test_missed_not_connected(self):
        raw = {"results": [{"status": "missed", "answered_seconds": 0}]}
        result = _normalize_api_payload(raw)
        self.assertFalse(result["call_connected"])

    def test_empty_results_returns_empty_dict(self):
        self.assertEqual(_normalize_api_payload({"results": []}), {})

    def test_scans_for_completed_record_not_results_0(self):
        """Scans all results to find first answered/missed record, not results[0]."""
        raw = {
            "results": [
                {"status": "ringing", "answered_seconds": 0, "reason": "wrong_record"},
                {"status": "missed", "answered_seconds": 0, "reason": "no_answer"},
            ]
        }
        result = _normalize_api_payload(raw)
        self.assertEqual(result["call_status"], "missed")
        self.assertEqual(result["reason_key"], "no_answer")
        self.assertEqual(_normalize_api_payload({}), {})
        self.assertEqual(_normalize_api_payload({"results": None}), {})


class ApplyCallRecordToLeadTests(TestCase):
    """Tests for _apply_call_record_to_lead()."""

    def setUp(self):
        self.lead = Lead.objects.create(mobile="9876543210", name="Test Lead")
        self.agent = User.objects.create_user(
            email="apply_call_record_agent@test.com",
            password="test",
            name="Apply Call Record Agent",
            is_staff=True,
        )
        self.call = LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent,
            ref_id="test-ref-123",
            status=LeadCall.Status.QUEUED,
        )

    def test_updates_missed_status(self):
        normalized = {
            "call_status": "missed",
            "call_connected": False,
            "reason_key": "no_answer",
        }
        updates, newly_connected = _apply_call_record_to_lead(self.call, normalized)
        if updates:
            self.call.save(update_fields=list(set(updates)))

        self.call.refresh_from_db()
        self.assertEqual(self.call.status, LeadCall.Status.MISSED)
        self.assertEqual(self.call.remark, "no_answer")
        self.assertIn("status", updates)
        self.assertFalse(newly_connected)

    def test_updates_answered_status(self):
        normalized = {
            "call_status": "answered",
            "call_connected": True,
            "reason_key": "interested",
            "outbound_sec": 45,
            "end_stamp": "2026-05-23 16:50:40",
            "recording_url": "https://cloud.tata.com/recording",
        }
        updates, newly_connected = _apply_call_record_to_lead(self.call, normalized)
        if updates:
            self.call.save(update_fields=list(set(updates)))

        self.call.refresh_from_db()
        self.assertEqual(self.call.status, LeadCall.Status.ANSWERED)
        self.assertTrue(self.call.call_connected)
        self.assertTrue(newly_connected)
        self.assertEqual(self.call.outbound_sec, 45)

    def test_skips_non_queued_status(self):
        self.call.status = LeadCall.Status.ANSWERED
        self.call.save()

        normalized = {"call_status": "missed", "call_connected": False}
        updates, newly_connected = _apply_call_record_to_lead(self.call, normalized)

        self.call.refresh_from_db()
        self.assertEqual(self.call.status, LeadCall.Status.ANSWERED)  # unchanged
        self.assertEqual(updates, [])

    def test_raises_on_non_completed_status(self):
        normalized = {"call_status": "ringing", "call_connected": False}
        with self.assertRaises(ValueError) as ctx:
            _apply_call_record_to_lead(self.call, normalized)
        self.assertIn("not completed", str(ctx.exception))

    def test_updates_inbound_sec_for_inbound_call(self):
        self.call.is_outgoing = False
        self.call.save()

        normalized = {
            "call_status": "answered",
            "call_connected": True,
            "reason_key": "interested",
            "outbound_sec": 45,  # API payload has duration in outbound_sec key
            "end_stamp": "2026-05-23 16:50:40",
            "recording_url": "https://cloud.tata.com/recording",
        }
        updates, newly_connected = _apply_call_record_to_lead(self.call, normalized)
        if updates:
            self.call.save(update_fields=list(set(updates)))

        self.call.refresh_from_db()
        self.assertEqual(self.call.status, LeadCall.Status.ANSWERED)
        self.assertTrue(self.call.call_connected)
        self.assertEqual(self.call.inbound_sec, 45)
        self.assertIsNone(self.call.outbound_sec)
        self.assertIn("inbound_sec", updates)


class IngestSmartfloWebhookRaceGuardTests(TestCase):
    """Tests for the webhook race guard — late webhooks must not overwrite API-computed state."""

    def setUp(self):
        self.lead = Lead.objects.create(mobile="9876543210", name="Test Lead")
        self.agent = User.objects.create_user(
            email="webhook_race_guard_agent@test.com",
            password="test",
            name="Webhook Race Guard Agent",
            is_staff=True,
        )
        self.call = LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent,
            ref_id="test-ref-123",
            status=LeadCall.Status.QUEUED,
        )

    def test_webhook_updates_queued_call(self):
        payload = {
            "ref_id": "test-ref-123",
            "call_status": "missed",
            "call_connected": False,
        }
        ingest_smartflo_webhook(payload=payload)
        self.call.refresh_from_db()
        self.assertEqual(self.call.status, LeadCall.Status.MISSED)

    def test_webhook_skips_already_finalized_call(self):
        """Late webhook arriving after API fallback set ANSWERED must not overwrite."""
        self.call.status = LeadCall.Status.ANSWERED
        self.call.call_connected = True
        self.call.save()

        payload = {
            "ref_id": "test-ref-123",
            "call_status": "missed",
            "call_connected": False,
            "reason_key": "late_webhook_reason",
        }
        ingest_smartflo_webhook(payload=payload)
        self.call.refresh_from_db()

        # Status must remain ANSWERED (not overwritten by late MISSED webhook)
        self.assertEqual(self.call.status, LeadCall.Status.ANSWERED)
        # remark may still update even if status overwrite is skipped
        self.assertEqual(self.call.remark, "late_webhook_reason")

    def test_call_connected_only_goes_false_to_true(self):
        """call_connected can only transition False -> True, never reverse."""
        self.call.call_connected = True
        self.call.save()

        payload = {
            "ref_id": "test-ref-123",
            "call_status": "missed",
            "call_connected": False,  # Trying to set False when already True
        }
        ingest_smartflo_webhook(payload=payload)
        self.call.refresh_from_db()
        self.assertTrue(self.call.call_connected)  # Must remain True


class ProcessCallRecordByRefIdTests(TestCase):
    """Tests for process_call_record_by_ref_id()."""

    def setUp(self):
        self.lead = Lead.objects.create(mobile="9876543210", name="Test Lead")
        self.agent = User.objects.create_user(
            email="process_call_record_agent@test.com",
            password="test",
            name="Process Call Record Agent",
            is_staff=True,
        )
        self.call = LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent,
            ref_id="test-ref-123",
            status=LeadCall.Status.QUEUED,
            fetch_retry_count=0,
        )

    @patch("apps.utils.calling.get_calling_provider")
    def test_updates_call_from_api_response(self, mock_get_provider):
        mock_provider = MagicMock()
        mock_provider.fetch_call_record_by_ref_id.return_value = {
            "count": 1,
            "results": [{
                "status": "answered",
                "answered_seconds": 30,
                "reason": "interested",
                "call_duration": 45,
                "ref_id": "test-ref-123",
                "call_id": "call-456",
                "uuid": "uuid-789",
                "end_stamp": "2026-05-23 16:50:40",
                "recording_url": "https://cloud.tata.com/recording",
            }],
        }
        mock_get_provider.return_value = mock_provider

        result = process_call_record_by_ref_id(ref_id="test-ref-123", max_retries=10)

        self.assertEqual(result["outcome"], "updated")
        self.call.refresh_from_db()
        self.assertEqual(self.call.status, LeadCall.Status.ANSWERED)
        self.assertTrue(self.call.call_connected)
        self.assertEqual(self.call.fetch_retry_count, 0)  # Success — no retry increment
        self.assertIsNotNone(self.call.last_fetched_at)
        # Webhook audit entry created with matched record only
        webhook = LeadCallWebhook.objects.filter(lead_call=self.call).first()
        self.assertIsNotNone(webhook)
        self.assertEqual(webhook.payload.get("status"), "answered")
        self.assertEqual(webhook.payload.get("call_id"), "call-456")

    @patch("apps.utils.calling.get_calling_provider")
    def test_404_does_not_increment_retry(self, mock_get_provider):
        """HTTP 404 must NOT increment fetch_retry_count — re-checked next cycle."""
        mock_provider = MagicMock()
        mock_provider.fetch_call_record_by_ref_id.return_value = None  # 404
        mock_get_provider.return_value = mock_provider

        self.assertEqual(self.call.fetch_retry_count, 0)
        result = process_call_record_by_ref_id(ref_id="test-ref-123", max_retries=10)

        self.assertEqual(result["outcome"], "skipped_404")
        self.call.refresh_from_db()
        self.assertEqual(self.call.fetch_retry_count, 0)  # NOT incremented
        self.assertIsNotNone(self.call.last_fetched_at)

    @patch("apps.utils.calling.get_calling_provider")
    def test_empty_results_increments_retry(self, mock_get_provider):
        """200 OK with empty results counts as failure and increments retry."""
        mock_provider = MagicMock()
        mock_provider.fetch_call_record_by_ref_id.return_value = {"count": 0, "results": []}
        mock_get_provider.return_value = mock_provider

        result = process_call_record_by_ref_id(ref_id="test-ref-123", max_retries=10)

        self.assertEqual(result["outcome"], "failed")
        self.call.refresh_from_db()
        self.assertEqual(self.call.fetch_retry_count, 1)
        self.assertIsNotNone(self.call.last_fetched_at)

    @patch("apps.utils.calling.get_calling_provider")
    def test_api_error_increments_retry(self, mock_get_provider):
        """5xx / connection error must increment fetch_retry_count."""
        mock_provider = MagicMock()
        mock_provider.fetch_call_record_by_ref_id.side_effect = CallingProviderError("Smartflo HTTP 503")
        mock_get_provider.return_value = mock_provider

        self.assertEqual(self.call.fetch_retry_count, 0)
        result = process_call_record_by_ref_id(ref_id="test-ref-123", max_retries=10)

        self.assertEqual(result["outcome"], "failed")
        self.assertIn("503", result["error"])
        self.call.refresh_from_db()
        self.assertEqual(self.call.fetch_retry_count, 1)

    @patch("apps.utils.calling.get_calling_provider")
    def test_non_completed_status_skips_without_retry_increment(self, mock_get_provider):
        """Non-completed status does NOT increment fetch_retry_count — call still pending."""
        mock_provider = MagicMock()
        mock_provider.fetch_call_record_by_ref_id.return_value = {
            "count": 1,
            "results": [{"status": "ringing", "answered_seconds": 0}],
        }
        mock_get_provider.return_value = mock_provider

        self.assertEqual(self.call.fetch_retry_count, 0)
        result = process_call_record_by_ref_id(ref_id="test-ref-123", max_retries=10)

        self.assertEqual(result["outcome"], "skipped_pending")
        self.call.refresh_from_db()
        self.assertEqual(self.call.fetch_retry_count, 0)  # NOT incremented
        self.assertIsNotNone(self.call.last_fetched_at)

    @patch("apps.utils.calling.get_calling_provider")
    def test_skips_when_max_retries_reached(self, mock_get_provider):
        self.call.fetch_retry_count = 10
        self.call.save()

        result = process_call_record_by_ref_id(ref_id="test-ref-123", max_retries=10)

        self.assertEqual(result["outcome"], "skipped_max_retries")
        mock_provider = MagicMock()
        # Provider should NOT be called
        mock_get_provider.return_value = mock_provider

    @patch("apps.utils.calling.get_calling_provider")
    def test_skips_already_finalized_call(self, mock_get_provider):
        self.call.status = LeadCall.Status.ANSWERED
        self.call.call_connected = True
        self.call.save()

        result = process_call_record_by_ref_id(ref_id="test-ref-123", max_retries=10)

        self.assertEqual(result["outcome"], "skipped_pending")
        mock_get_provider.return_value.fetch_call_record_by_ref_id.assert_not_called()

    @patch("apps.utils.calling.get_calling_provider")
    def test_last_fetched_at_updated_on_every_attempt(self, mock_get_provider):
        mock_provider = MagicMock()
        mock_provider.fetch_call_record_by_ref_id.return_value = None  # 404
        mock_get_provider.return_value = mock_provider

        self.assertIsNone(self.call.last_fetched_at)
        process_call_record_by_ref_id(ref_id="test-ref-123", max_retries=10)

        self.call.refresh_from_db()
        self.assertIsNotNone(self.call.last_fetched_at)


class ProcessInboundCallRecordTests(TestCase):
    """Tests for process_inbound_call_record_by_call_id()."""

    def setUp(self):
        self.lead = Lead.objects.create(mobile="9876543210", name="Test Lead")
        self.agent = User.objects.create_user(
            email="inbound_fallback_agent@test.com",
            password="test",
            name="Inbound Fallback Agent",
            is_staff=True,
        )
        self.call = LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent,
            call_id="inbound-call-123",
            is_outgoing=False,
            status=LeadCall.Status.ANSWERED,
            call_connected=True,
            inbound_sec=None,
        )

    @patch("apps.utils.calling.get_calling_provider")
    def test_updates_inbound_sec_and_recording_url(self, mock_get_provider):
        mock_provider = MagicMock()
        mock_provider.fetch_call_record.return_value = {
            "count": 1,
            "results": [{
                "call_id": "inbound-call-123",
                "status": "answered",
                "call_duration": 45,
                "answered_seconds": 45,
                "recording_url": "https://cloud.tata.com/inbound-rec",
                "agent_number_with_prefix": "+917965806397",
                "caller_id_num": "+919876543210",
                "client_number": "+917965806397",
            }]
        }
        mock_get_provider.return_value = mock_provider

        result = process_inbound_call_record_by_call_id(call_id="inbound-call-123", max_retries=10)

        self.assertEqual(result["outcome"], "updated")
        self.call.refresh_from_db()
        self.assertEqual(self.call.inbound_sec, 45)
        self.assertEqual(self.call.recording_url, "https://cloud.tata.com/inbound-rec")


class TaskFallbackInboundOutboundTests(TestCase):
    """Tests that fetch_missing_call_records_task fetches both types of calls."""

    def setUp(self):
        self.lead = Lead.objects.create(mobile="9876543210", name="Test Lead")
        self.agent = User.objects.create_user(
            email="task_fallback_agent@test.com",
            password="test",
            name="Task Fallback Agent",
            is_staff=True,
        )

    @patch("apps.leads.services.calling.process_call_record_by_ref_id")
    @patch("apps.leads.services.calling.process_inbound_call_record_by_call_id")
    def test_fallback_task_calls_both_processors(self, mock_process_inbound, mock_process_outbound):
        # Create an eligible outbound call
        outbound_call = LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent,
            ref_id="outbound-ref-abc",
            status=LeadCall.Status.QUEUED,
        )
        LeadCall.objects.filter(id=outbound_call.id).update(
            placed_at=timezone.now() - timezone.timedelta(minutes=20)
        )
        # Create an eligible inbound call
        inbound_call = LeadCall.objects.create(
            lead=self.lead,
            agent=self.agent,
            call_id="inbound-call-xyz",
            is_outgoing=False,
            status=LeadCall.Status.ANSWERED,
            inbound_sec=None,
        )
        LeadCall.objects.filter(id=inbound_call.id).update(
            placed_at=timezone.now() - timezone.timedelta(minutes=20)
        )

        mock_process_outbound.return_value = {"outcome": "updated"}
        mock_process_inbound.return_value = {"outcome": "updated"}

        from apps.leads.tasks import fetch_missing_call_records_task
        counts = fetch_missing_call_records_task()

        self.assertEqual(counts["attempted"], 1)
        self.assertEqual(counts["inbound_attempted"], 1)
        mock_process_outbound.assert_called_once_with(ref_id="outbound-ref-abc", max_retries=10)
        mock_process_inbound.assert_called_once_with(call_id="inbound-call-xyz", max_retries=10)
