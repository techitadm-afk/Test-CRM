from __future__ import annotations

from typing import Any

from apps.integrations.constants import WebhookSource
from apps.integrations.services import lead_gateway
from apps.integrations.services.base_handler import BaseWebhookHandler, NormalizedPayload, LeadNotFoundError, PayloadValidationError, normalize_mobile


class WebSignupWebhookHandler(BaseWebhookHandler):
    source = WebhookSource.WEB

    def normalize_payload(self, payload: dict[str, Any]) -> NormalizedPayload:
        if not isinstance(payload, dict):
            raise PayloadValidationError("payload must be a json object")

        event = payload.get("event") or {}
        if not isinstance(event, dict):
            raise PayloadValidationError("event must be a json object")

        contact = event.get("contact") or {}
        if not isinstance(contact, dict):
            raise PayloadValidationError("event.contact must be a json object")

        campaign = event.get("campaign") or {}
        if not isinstance(campaign, dict):
            campaign = {}
        ads = campaign.get("ads") or {}
        if not isinstance(ads, dict):
            ads = {}

        raw_mobile = contact.get("mobile") or contact.get("phone")
        mobile = normalize_mobile(raw_mobile)

        external_event_id = str(event.get("id") or payload.get("event_id") or payload.get("signup_id") or "").strip()

        lead_data = {
            "name": contact.get("name") or "",
            "email": contact.get("email") or "",
            "language": contact.get("language") or "",
            "source": event.get("lead_source") or "",
            "event_id": external_event_id,
            "account_id": event.get("account_id") or "",
            "account_open_date": event.get("account_open_date"),
            "campaign_name": campaign.get("name") or "",
            "campaign_placement": campaign.get("placement") or "",
            "ad_name": ads.get("ad_name") or "",
            "ad_set_name": ads.get("ad_set_name") or "",
        }
        metadata = {}
        stage_payload = {}
        return NormalizedPayload(
            mobile=mobile,
            external_event_id=external_event_id,
            lead_data=lead_data,
            metadata=metadata,
            stage_payload=stage_payload,
        )


class FTDWebhookHandler(BaseWebhookHandler):
    source = WebhookSource.FTD

    def normalize_payload(self, payload: dict[str, Any]) -> NormalizedPayload:
        if not isinstance(payload, dict):
            raise PayloadValidationError("payload must be a json object")

        event = payload.get("event") or {}
        if not isinstance(event, dict):
            raise PayloadValidationError("event must be a json object")

        raw_mobile = event.get("mobile") or payload.get("mobile")
        mobile = normalize_mobile(raw_mobile)
        external_event_id = str(event.get("id") or payload.get("event_id") or "").strip()

        lead_data = {
            "ftd_amount": event.get("ftd_amount"),
            "ftd_date": event.get("ftd_date"),
        }
        return NormalizedPayload(
            mobile=mobile,
            external_event_id=external_event_id,
            lead_data=lead_data,
            metadata={},
            stage_payload={},
        )

    def process(self, payload: dict[str, Any]) -> None:
        normalized = self.normalize_payload(payload)
        lead = lead_gateway.update_ftd_by_mobile(
            mobile=normalized.mobile,
            data=normalized.lead_data,
            source=self.source,
        )
        if lead is None:
            raise LeadNotFoundError("Lead not found for mobile")
        if lead.ftd_amount is not None or lead.ftd_date is not None:
            lead_gateway.update_stage_if_needed(
                mobile=normalized.mobile,
                data={"ftd_completed": True},
                source=self.source,
            )
            from apps.leads.services.webhooks import trigger_lead_agent_webhook_on_ftd
            trigger_lead_agent_webhook_on_ftd(lead)


class FailedFTDWebhookHandler(BaseWebhookHandler):
    source = WebhookSource.FAILED_FTD

    def normalize_payload(self, payload: dict[str, Any]) -> NormalizedPayload:
        if not isinstance(payload, dict):
            raise PayloadValidationError("payload must be a json object")

        event = payload.get("event") or {}
        if not isinstance(event, dict):
            raise PayloadValidationError("event must be a json object")

        raw_mobile = event.get("mobile") or payload.get("mobile")
        mobile = normalize_mobile(raw_mobile)
        external_event_id = str(event.get("id") or payload.get("event_id") or "").strip()

        lead_data = {
            "failed_ftd_amount": event.get("failed_ftd_amount"),
            "failed_ftd_date": event.get("failed_ftd_date"),
            "account_id": event.get("account_id"),
        }
        return NormalizedPayload(
            mobile=mobile,
            external_event_id=external_event_id,
            lead_data=lead_data,
            metadata={},
            stage_payload={},
        )

    def process(self, payload: dict[str, Any]) -> None:
        normalized = self.normalize_payload(payload)
        lead = lead_gateway.handle_failed_ftd_by_mobile(
            mobile=normalized.mobile,
            data=normalized.lead_data,
            source=self.source,
        )
        if lead is None:
            raise LeadNotFoundError("Lead not found for mobile")


class CustomerLoginWebhookHandler(BaseWebhookHandler):
    source = WebhookSource.CUSTOMER_LOGIN

    def normalize_payload(self, payload: dict[str, Any]) -> NormalizedPayload:
        if not isinstance(payload, dict):
            raise PayloadValidationError("payload must be a json object")

        event = payload.get("event") or {}
        if not isinstance(event, dict):
            raise PayloadValidationError("event must be a json object")

        raw_mobile = event.get("mobile") or payload.get("mobile")
        mobile = normalize_mobile(raw_mobile)
        external_event_id = str(event.get("id") or payload.get("event_id") or "").strip()

        lead_data = {
            "account_id": event.get("account_id"),
            "login_date": event.get("login_date"),
        }
        return NormalizedPayload(
            mobile=mobile,
            external_event_id=external_event_id,
            lead_data=lead_data,
            metadata={},
            stage_payload={},
        )

    def process(self, payload: dict[str, Any]) -> None:
        normalized = self.normalize_payload(payload)
        lead = lead_gateway.handle_customer_login_by_mobile(
            mobile=normalized.mobile,
            data=normalized.lead_data,
            source=self.source,
        )
        if lead is None:
            raise LeadNotFoundError("Lead not found for mobile")


