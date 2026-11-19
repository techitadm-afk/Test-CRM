from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from apps.leads.services.auto_assignment import attempt_auto_assignment, retry_unassigned_leads
from apps.leads.services.lead_reminders import trigger_lead_reminder_due
from apps.leads.services.assignment_consistency import backfill_missing_assignment_rules, cleanup_notification_consistency
from apps.leads.services.notification_assignment import process_online_agents_backlog
from apps.leads.services.rollover import process_rollover_leads
from apps.leads.models import LeadCall
from apps.utils.redis_client import get_redis_connection

logger = logging.getLogger(__name__)

try:
    from celery import shared_task
except ImportError:  # pragma: no cover
    shared_task = None


def _fetch_missing_call_records_impl(*, use_threads: bool = True) -> dict:
    """Helper to poll Smartflo for call records that the webhook missed (both outbound and inbound)."""
    max_retries = int(getattr(settings, "SMARTFLO_FALLBACK_MAX_RETRIES", 10))
    age_minutes = int(getattr(settings, "SMARTFLO_FALLBACK_RECORD_AGE_MINUTES", 15))
    thread_count = int(getattr(settings, "SMARTFLO_FALLBACK_THREADS", 5)) if use_threads else 1
    cutoff = timezone.now() - timedelta(minutes=age_minutes)

    # 1. Outbound calls (status = QUEUED, ref_id is set)
    outbound_qs = LeadCall.objects.filter(
        status=LeadCall.Status.QUEUED,
    ).exclude(
        ref_id__isnull=True,
    ).exclude(
        ref_id="",
    ).filter(
        placed_at__lte=cutoff,
        fetch_retry_count__lt=max_retries,
    ).order_by("placed_at").values_list("ref_id", flat=True)

    ref_ids = list(outbound_qs)

    # 2. Inbound calls (is_outgoing = False, inbound_sec is null)
    inbound_qs = LeadCall.objects.filter(
        is_outgoing=False,
        inbound_sec__isnull=True,
    ).exclude(
        call_id__isnull=True,
    ).exclude(
        call_id="",
    ).filter(
        placed_at__lte=cutoff,
        fetch_retry_count__lt=max_retries,
    ).order_by("placed_at").values_list("call_id", flat=True)

    call_ids = list(inbound_qs)

    if not ref_ids and not call_ids:
        return {
            "attempted": 0,
            "updated": 0,
            "skipped_pending": 0,
            "skipped_404": 0,
            "failed": 0,
            "inbound_attempted": 0,
            "inbound_updated": 0,
        }

    from apps.leads.services.calling import process_call_record_by_ref_id, process_inbound_call_record_by_call_id

    counts = {
        "updated": 0,
        "skipped_pending": 0,
        "skipped_404": 0,
        "failed": 0,
        "retried_out": 0,
        "inbound_updated": 0,
        "inbound_failed": 0,
        "inbound_skipped": 0,
    }

    # Process outbound calls
    if ref_ids:
        def _process_outbound(ref_id: str) -> str:
            try:
                result = process_call_record_by_ref_id(ref_id=ref_id, max_retries=max_retries)
                return result.get("outcome", "failed")
            except Exception as exc:
                logger.exception("fetch_missing_call_records_task (outbound): exception for ref_id=%s: %s", ref_id, exc)
                return "failed"

        if use_threads and len(ref_ids) > 1:
            with ThreadPoolExecutor(max_workers=thread_count) as executor:
                for outcome in executor.map(_process_outbound, ref_ids):
                    counts[outcome] = counts.get(outcome, 0) + 1
        else:
            for ref_id in ref_ids:
                outcome = _process_outbound(ref_id)
                counts[outcome] = counts.get(outcome, 0) + 1

    # Process inbound calls
    if call_ids:
        def _process_inbound(call_id: str) -> str:
            try:
                result = process_inbound_call_record_by_call_id(call_id=call_id, max_retries=max_retries)
                outcome = result.get("outcome", "failed")
                if outcome == "updated":
                    return "inbound_updated"
                elif outcome in ("skipped_pending", "skipped_max_retries", "skipped_404"):
                    return "inbound_skipped"
                else:
                    return "inbound_failed"
            except Exception as exc:
                logger.exception("fetch_missing_call_records_task (inbound): exception for call_id=%s: %s", call_id, exc)
                return "inbound_failed"

        if use_threads and len(call_ids) > 1:
            with ThreadPoolExecutor(max_workers=thread_count) as executor:
                for outcome in executor.map(_process_inbound, call_ids):
                    counts[outcome] = counts.get(outcome, 0) + 1
        else:
            for call_id in call_ids:
                outcome = _process_inbound(call_id)
                counts[outcome] = counts.get(outcome, 0) + 1

    counts["attempted"] = len(ref_ids)
    counts["inbound_attempted"] = len(call_ids)
    logger.info("fetch_missing_call_records_task: %s", counts)
    return counts


if shared_task:

    @shared_task(bind=True, max_retries=60, default_retry_delay=60)
    def assign_lead_task(self, lead_id: int) -> None:
        assigned = attempt_auto_assignment(lead_id=lead_id, trigger="celery")
        if not assigned:
            raise self.retry()

    @shared_task
    def retry_unassigned_leads_task(batch_size: int = 200) -> int:
        return retry_unassigned_leads(batch_size=batch_size)

    @shared_task
    def process_rollover_leads_task(batch_size: int = 500) -> int:
        return process_rollover_leads(batch_size=batch_size)

    @shared_task
    def process_online_agents_backlog_task(batch_size: int = 500) -> int:
        redis_conn = get_redis_connection()
        if redis_conn is None:
            return process_online_agents_backlog(batch_size=batch_size)
        lock_key = "lock:process_online_agents_backlog"
        locked = redis_conn.set(lock_key, "1", nx=True, ex=90)
        if not locked:
            return 0
        try:
            return process_online_agents_backlog(batch_size=batch_size)
        finally:
            redis_conn.delete(lock_key)

    @shared_task
    def cleanup_assignment_notification_consistency_task(batch_size: int = 1000) -> dict:
        backfilled = backfill_missing_assignment_rules(batch_size=batch_size)
        summary = cleanup_notification_consistency(batch_size=batch_size)
        summary["backfilled_rule_ids"] = int(backfilled)
        return summary

    @shared_task(bind=True, max_retries=5, default_retry_delay=30)
    def trigger_lead_reminder_task(self, reminder_id: int) -> bool:
        triggered = trigger_lead_reminder_due(reminder_id=int(reminder_id))
        if not triggered:
            return False
        return True

    @shared_task
    def fetch_missing_call_records_task() -> dict:
        """Poll Smartflo for call records that the webhook missed (both outbound and inbound)."""
        return _fetch_missing_call_records_impl(use_threads=True)

    @shared_task
    def send_lead_agent_webhook_task(lead_id: int, is_ftd: bool = False) -> bool:
        from apps.leads.services.webhooks import send_lead_agent_webhook
        return send_lead_agent_webhook(lead_id, is_ftd=is_ftd)

    @shared_task
    def retry_failed_lead_agent_webhooks_task() -> int:
        from apps.leads.services.webhooks import retry_failed_lead_agent_webhooks
        return retry_failed_lead_agent_webhooks()

else:

    def assign_lead_task(lead_id: int) -> None:
        attempt_auto_assignment(lead_id=lead_id, trigger="sync")

    def retry_unassigned_leads_task(batch_size: int = 200) -> int:
        return retry_unassigned_leads(batch_size=batch_size)

    def process_rollover_leads_task(batch_size: int = 500) -> int:
        return process_rollover_leads(batch_size=batch_size)

    def process_online_agents_backlog_task(batch_size: int = 500) -> int:
        return process_online_agents_backlog(batch_size=batch_size)

    def cleanup_assignment_notification_consistency_task(batch_size: int = 1000) -> dict:
        backfilled = backfill_missing_assignment_rules(batch_size=batch_size)
        summary = cleanup_notification_consistency(batch_size=batch_size)
        summary["backfilled_rule_ids"] = int(backfilled)
        return summary

    def trigger_lead_reminder_task(reminder_id: int) -> bool:
        return trigger_lead_reminder_due(reminder_id=int(reminder_id))

    def fetch_missing_call_records_task() -> dict:
        """Non-Celery fallback — same logic as the @shared_task version."""
        return _fetch_missing_call_records_impl(use_threads=False)

    def send_lead_agent_webhook_task(lead_id: int, is_ftd: bool = False) -> bool:
        from apps.leads.services.webhooks import send_lead_agent_webhook
        return send_lead_agent_webhook(lead_id, is_ftd=is_ftd)

    def retry_failed_lead_agent_webhooks_task() -> int:
        from apps.leads.services.webhooks import retry_failed_lead_agent_webhooks
        return retry_failed_lead_agent_webhooks()


def should_enqueue_assignment_async() -> bool:
    return bool(shared_task) and bool(getattr(settings, "LEADS_USE_CELERY", False))
