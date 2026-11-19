from __future__ import annotations

from django.conf import settings

from apps.integrations.services.processing import PROCESS_RETRY, process_webhook_event
from apps.leads.services.calling import ingest_smartflo_webhook

try:
    from celery import shared_task
except ImportError:  # pragma: no cover
    shared_task = None


if shared_task:

    @shared_task(bind=True, max_retries=30, default_retry_delay=30)
    def process_webhook_event_task(self, webhook_event_id: int) -> None:
        outcome = process_webhook_event(webhook_event_id=webhook_event_id)
        # An FTD or login can arrive before the signup that creates the lead: try again later.
        if outcome == PROCESS_RETRY and not self.request.is_eager and self.request.retries < self.max_retries:
            raise self.retry(countdown=min(60 * (2 ** self.request.retries), 600))

    @shared_task(bind=True, max_retries=30, default_retry_delay=10)
    def ingest_smartflo_webhook_task(self, payload: dict) -> None:
        ingest_smartflo_webhook(payload=payload)

else:

    def process_webhook_event_task(webhook_event_id: int) -> None:
        process_webhook_event(webhook_event_id=webhook_event_id)

    def ingest_smartflo_webhook_task(payload: dict) -> None:
        ingest_smartflo_webhook(payload=payload)


def should_enqueue_async() -> bool:
    return bool(shared_task) and bool(getattr(settings, "INTEGRATIONS_USE_CELERY", False))
