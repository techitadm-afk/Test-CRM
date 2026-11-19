from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from apps.integrations.constants import WebhookSource
from apps.integrations.services import lead_gateway


class PayloadValidationError(ValueError):
    pass


class LeadNotFoundError(PayloadValidationError):
    """The webhook refers to a mobile number with no lead yet (for example an FTD or login
    arriving before the signup webhook). Retried automatically for a few hours."""



@dataclass(frozen=True)
class EventIdentity:
    source: str
    mobile: str
    external_event_id: str
    idempotency_key: str


@dataclass(frozen=True)
class NormalizedPayload:
    mobile: str
    external_event_id: str
    lead_data: dict[str, Any]
    metadata: dict[str, Any]
    stage_payload: dict[str, Any]


def normalize_mobile(raw_mobile: Any) -> str:
    digits = re.sub(r"\D+", "", str(raw_mobile or ""))
    if not digits:
        raise PayloadValidationError("mobile number is required")

    # Canonicalize common India prefixes and persist only local 10-digit mobile.
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]

    if len(digits) != 10:
        raise PayloadValidationError("mobile number must be a valid 10-digit number")

    return digits


def stable_payload_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_idempotency_key(*, source: str, mobile: str, external_event_id: str, payload: dict[str, Any]) -> str:
    payload_hash = stable_payload_hash(payload)
    # Use payload hash even when external_event_id exists so lifecycle updates for the
    # same mobile/event id are accepted while exact retries are still idempotent.
    base = f"{source}:{mobile}:{external_event_id}:{payload_hash}"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()


class BaseWebhookHandler:
    source: WebhookSource

    def extract_identity(self, payload: dict[str, Any]) -> EventIdentity:
        normalized = self.normalize_payload(payload)
        key = build_idempotency_key(
            source=self.source,
            mobile=normalized.mobile,
            external_event_id=normalized.external_event_id,
            payload=payload,
        )
        return EventIdentity(
            source=self.source,
            mobile=normalized.mobile,
            external_event_id=normalized.external_event_id,
            idempotency_key=key,
        )

    def normalize_payload(self, payload: dict[str, Any]) -> NormalizedPayload:
        raise NotImplementedError

    def process(self, payload: dict[str, Any]) -> None:
        normalized = self.normalize_payload(payload)
        lead_gateway.create_or_update_lead(
            mobile=normalized.mobile,
            data=normalized.lead_data,
            source=self.source,
        )
        lead_gateway.update_stage_if_needed(
            mobile=normalized.mobile,
            data=normalized.stage_payload,
            source=self.source,
        )
        lead_gateway.attach_metadata(
            mobile=normalized.mobile,
            metadata=normalized.metadata,
            source=self.source,
        )
