from __future__ import annotations

import json
import logging
import secrets
from typing import Any

from django.conf import settings
from django.db import transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from apps.integrations.constants import WebhookSource, WebhookStatus
from apps.integrations.services.processing import ingest_webhook_event, process_webhook_event
from apps.integrations.tasks import ingest_smartflo_webhook_task, process_webhook_event_task, should_enqueue_async
from apps.leads.services.calling import ingest_smartflo_webhook

logger = logging.getLogger(__name__)


def _get_expected_token(source: str) -> str:
    tokens = getattr(settings, "WEBHOOK_TOKENS", {})
    if isinstance(tokens, dict):
        source_token = tokens.get(source)
        if source_token:
            return str(source_token)
    return str(getattr(settings, "WEBHOOK_TOKEN", ""))


def _is_authorized(request: HttpRequest, source: str) -> bool:
    expected_token = _get_expected_token(source)
    if not expected_token:
        return False
    presented = request.headers.get("X-Webhook-Token", "")
    return secrets.compare_digest(str(presented), expected_token)


def _parse_payload(request: HttpRequest) -> dict[str, Any]:
    try:
        return json.loads(request.body.decode("utf-8") or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}


def _parse_form_payload(request: HttpRequest) -> dict[str, Any]:
    if request.POST:
        payload: dict[str, Any] = {}
        for key in request.POST.keys():
            values = request.POST.getlist(key)
            payload[key] = values if len(values) > 1 else (values[0] if values else "")
        return payload

    payload = _parse_payload(request)
    if payload:
        return payload

    payload = {}
    for key in request.GET.keys():
        values = request.GET.getlist(key)
        payload[key] = values if len(values) > 1 else (values[0] if values else "")
    return payload


def _enqueue_or_process_event(event_id: int) -> None:
    """Queue the event for Celery; if the queue (Redis) is unreachable, process it now."""
    try:
        process_webhook_event_task.delay(event_id)  # type: ignore[attr-defined]
    except Exception:
        logger.exception("Could not queue webhook event_id=%s; processing it inline", event_id)
        process_webhook_event(webhook_event_id=event_id)


def _enqueue_or_ingest_smartflo(payload: dict[str, Any]) -> None:
    """Queue the Smartflo payload; if the queue is unreachable, store and process it now so it is not lost."""
    try:
        ingest_smartflo_webhook_task.delay(payload)  # type: ignore[attr-defined]
    except Exception:
        logger.exception("Could not queue Smartflo webhook; processing it inline")
        ingest_smartflo_webhook(payload=payload)


def _receive_webhook(request: HttpRequest, *, source: str) -> HttpResponse:
    try:
        if not _is_authorized(request, source):
            logger.warning("Unauthorized webhook attempt for source=%s", source)
            return JsonResponse({"received": True, "accepted": False}, status=200)

        payload = _parse_payload(request)
        event, accepted = ingest_webhook_event(source=source, payload=payload)
        if not accepted:
            return JsonResponse({"received": True, "accepted": False}, status=200)

        if event and event.status != WebhookStatus.SUCCESS:
            if should_enqueue_async():
                transaction.on_commit(lambda event_id=event.id: _enqueue_or_process_event(event_id))
            else:
                process_webhook_event(webhook_event_id=event.id)
        return JsonResponse({"received": True, "accepted": bool(event)}, status=200)
    except Exception:
        logger.exception("Unhandled webhook failure for source=%s", source)
        return JsonResponse({"received": True, "accepted": False}, status=200)


@csrf_exempt
@require_POST
def web_signup_webhook_view(request: HttpRequest) -> HttpResponse:
    return _receive_webhook(request, source=WebhookSource.WEB)


@csrf_exempt
@require_POST
def ftd_webhook_view(request: HttpRequest) -> HttpResponse:
    return _receive_webhook(request, source=WebhookSource.FTD)


@csrf_exempt
@require_POST
def failed_ftd_webhook_view(request: HttpRequest) -> HttpResponse:
    return _receive_webhook(request, source=WebhookSource.FAILED_FTD)


@csrf_exempt
@require_POST
def customer_login_webhook_view(request: HttpRequest) -> HttpResponse:
    return _receive_webhook(request, source=WebhookSource.CUSTOMER_LOGIN)



@csrf_exempt
@require_POST
def smartflo_call_details_webhook_view(request: HttpRequest) -> HttpResponse:
    try:
        if not _is_authorized(request, WebhookSource.SMARTFLO):
            logger.warning("Unauthorized webhook attempt for source=%s", WebhookSource.SMARTFLO)
            return JsonResponse({"received": True, "accepted": False}, status=200)

        payload = _parse_form_payload(request)
        if should_enqueue_async():
            transaction.on_commit(lambda payload_copy=dict(payload): _enqueue_or_ingest_smartflo(payload_copy))
        else:
            ingest_smartflo_webhook(payload=payload)
        return JsonResponse({"received": True, "accepted": True}, status=200)
    except Exception:
        logger.exception("Unhandled Smartflo webhook failure")
        return JsonResponse({"received": True, "accepted": False}, status=200)
