from __future__ import annotations

import logging

from django.db import transaction
from django.utils import timezone

from apps.integrations.constants import WebhookStatus
from apps.integrations.models import WebhookEvent
from apps.integrations.services.base_handler import (
    LeadNotFoundError,
    PayloadValidationError,
    build_idempotency_key,
    normalize_mobile,
)
from apps.integrations.services.handlers import get_handler

logger = logging.getLogger(__name__)


def _extract_lead_source(payload: dict) -> str:
    event = payload.get("event")
    if isinstance(event, dict):
        return str(event.get("lead_source") or "").strip()
    return str(payload.get("lead_source") or payload.get("source") or "").strip()


def _extract_mobile_for_failed_payload(payload: dict) -> str:
    for key in ("mobile", "phone", "msisdn"):
        raw_mobile = payload.get(key)
        if raw_mobile:
            return str(raw_mobile)

    event = payload.get("event")
    if isinstance(event, dict):
        contact = event.get("contact")
        if isinstance(contact, dict):
            for key in ("mobile", "phone", "msisdn"):
                raw_mobile = contact.get(key)
                if raw_mobile:
                    return str(raw_mobile)
    return ""


def ingest_webhook_event(*, source: str, payload: dict) -> tuple[WebhookEvent | None, bool]:
    """
    Returns (event, accepted). accepted=False means validation failed.
    """
    handler = get_handler(source)
    lead_source = _extract_lead_source(payload)
    try:
        identity = handler.extract_identity(payload)
    except PayloadValidationError as exc:
        fallback_mobile = ""
        raw_mobile = _extract_mobile_for_failed_payload(payload)
        if raw_mobile:
            try:
                fallback_mobile = normalize_mobile(raw_mobile)
            except PayloadValidationError:
                fallback_mobile = ""
        key = build_idempotency_key(
            source=source,
            mobile=fallback_mobile or "UNKNOWN",
            external_event_id="",
            payload=payload,
        )
        event, _ = WebhookEvent.objects.get_or_create(
            idempotency_key=key,
            defaults={
                "source": source,
                "lead_source": lead_source,
                "mobile_number": fallback_mobile,
                "external_event_id": "",
                "payload": payload,
                "status": WebhookStatus.FAILED,
                "processed_at": timezone.now(),
                "error_message": str(exc)[:2000],
            },
        )
        if event.lead_source != lead_source:
            event.lead_source = lead_source
            event.save(update_fields=["lead_source"])
        logger.warning("Webhook payload validation failed for source=%s event_id=%s: %s", source, event.id, exc)
        return event, False

    event, _ = WebhookEvent.objects.get_or_create(
        idempotency_key=identity.idempotency_key,
        defaults={
            "source": source,
            "lead_source": lead_source,
            "mobile_number": identity.mobile,
            "external_event_id": identity.external_event_id,
            "payload": payload,
            "status": WebhookStatus.PENDING,
        },
    )
    if event.lead_source != lead_source:
        event.lead_source = lead_source
        event.save(update_fields=["lead_source"])
    return event, True


PROCESS_SUCCESS = "success"
PROCESS_FAILED = "failed"
PROCESS_RETRY = "retry"


def process_webhook_event(*, webhook_event_id: int) -> str:
    """Process one stored webhook. Returns PROCESS_SUCCESS, PROCESS_FAILED, or PROCESS_RETRY
    (failed for a reason that may resolve itself, such as the lead not existing yet)."""
    with transaction.atomic():
        event = WebhookEvent.objects.select_for_update().get(id=webhook_event_id)
        if event.status == WebhookStatus.SUCCESS:
            return PROCESS_SUCCESS
        event.status = WebhookStatus.PENDING
        event.error_message = ""
        event.save(update_fields=["status", "error_message"])

    handler = get_handler(event.source)
    try:
        handler.process(event.payload or {})
    except LeadNotFoundError as exc:
        logger.warning("Webhook event_id=%s source=%s: %s (will retry)", event.id, event.source, exc)
        WebhookEvent.objects.filter(id=event.id).update(
            status=WebhookStatus.FAILED,
            processed_at=timezone.now(),
            error_message=str(exc)[:2000],
        )
        return PROCESS_RETRY
    except Exception as exc:
        logger.exception("Webhook processing failed for event_id=%s source=%s", event.id, event.source)
        WebhookEvent.objects.filter(id=event.id).update(
            status=WebhookStatus.FAILED,
            processed_at=timezone.now(),
            error_message=str(exc)[:2000],
        )
        return PROCESS_FAILED

    WebhookEvent.objects.filter(id=event.id).update(
        status=WebhookStatus.SUCCESS,
        processed_at=timezone.now(),
        error_message="",
    )
    return PROCESS_SUCCESS
