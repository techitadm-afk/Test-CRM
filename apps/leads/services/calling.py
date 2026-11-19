from __future__ import annotations

import logging
import re
from datetime import datetime, timezone as dt_timezone
from zoneinfo import ZoneInfo
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.leads.services.lead_reminders import complete_active_reminders_for_user
from apps.leads.constants import LeadActivityType
from apps.leads.models import Lead, LeadActivity, LeadCall, LeadCallWebhook
from apps.main.services.permissions import is_other_role
from apps.notifications.services.notification_service import (
    clear_all_notifications_for_lead,
    create_remark_pending_notification,
)
from apps.utils.calling import CallingProviderError, get_calling_provider
from django.urls import reverse

logger = logging.getLogger(__name__)


def format_india_number(raw: str) -> str:
    digits = re.sub(r"\D+", "", str(raw or ""))
    if len(digits) == 10:
        return f"+91{digits}"
    if len(digits) == 11 and digits.startswith("0"):
        return f"+91{digits[1:]}"
    if len(digits) == 12 and digits.startswith("91"):
        return f"+{digits}"
    if str(raw).startswith("+") and digits:
        return f"+{digits}"
    raise ValueError("Invalid mobile number format")


def _normalize_to_10_digits(raw: str) -> str:
    """Normalize an Indian phone number to a bare 10-digit string.

    Strips +91, 91, or leading 0 prefix. Returns the 10-digit result
    or empty string if normalization fails.
    """
    digits = re.sub(r"\D+", "", str(raw or ""))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if len(digits) == 10 else ""


def _map_call_status(value: str) -> str:
    status = str(value or "").strip().lower()
    if status == "answered":
        return LeadCall.Status.ANSWERED
    if status == "missed":
        return LeadCall.Status.MISSED
    if status:
        return LeadCall.Status.FAILED
    return LeadCall.Status.QUEUED


def _parse_outbound_sec(value) -> int | None:
    try:
        if value in (None, ""):
            return None
        parsed = int(float(value))
    except (TypeError, ValueError):
        return None
    if parsed < 0:
        return None
    return parsed


def _is_truthy_flag(value: Any) -> bool:
    raw = str(value or "").strip().lower()
    return raw in {"1", "true", "yes", "y"}


def _trim_for_field(model_cls, field_name: str, value: Any) -> str:
    text = str(value or "").strip()
    max_len = getattr(model_cls._meta.get_field(field_name), "max_length", None)
    if max_len:
        return text[: max_len]
    return text


def can_user_place_call_for_lead(*, lead: Lead, actor) -> tuple[bool, str]:
    if not actor or not getattr(actor, "is_authenticated", False):
        return False, "Authentication required"

    is_manager_or_team_leader = actor.groups.filter(name__in=["Manager", "Team Leader"]).exists()
    can_call = False
    if actor.is_superuser:
        can_call = True
    elif is_other_role(actor):
        can_call = actor.has_perm("leads.change_lead")
    elif lead.assigned_to_id is None and is_manager_or_team_leader:
        can_call = True
    elif lead.assigned_to_id == actor.id:
        can_call = True
    elif lead.assigned_team_id and actor.managed_teams.filter(id=lead.assigned_team_id).exists():
        can_call = True
    elif lead.assigned_team_id and actor.led_teams.filter(id=lead.assigned_team_id).exists():
        can_call = True

    if not can_call:
        return False, "You do not have permission to place a call for this lead"

    try:
        agent_profile = actor.agent_profile
    except Exception:  # pragma: no cover - defensive
        return False, "Agent profile is required to place calls"

    if not str(getattr(agent_profile, "mobile", "") or "").strip():
        return False, "Agent profile mobile number is required to place calls"

    return True, ""


def place_call_for_lead(*, lead: Lead, actor, call_source: str = "") -> LeadCall:
    can_call, reason = can_user_place_call_for_lead(lead=lead, actor=actor)
    if not can_call:
        raise PermissionError(reason)

    try:
        agent_profile = actor.agent_profile
    except Exception as exc:  # pragma: no cover - defensive
        raise ValueError("Agent profile is required to place calls") from exc

    agent_number = format_india_number(agent_profile.mobile)
    destination_number = format_india_number(lead.mobile)
    caller_id = agent_number

    provider = get_calling_provider()
    try:
        result = provider.place_click_to_call(
            agent_number=agent_number,
            destination_number=destination_number,
            caller_id=caller_id,
        )
    except CallingProviderError as exc:
        call = LeadCall.objects.create(
            lead=lead,
            agent=actor,
            vendor=LeadCall.Vendor.SMARTFLO,
            status=LeadCall.Status.FAILED,
            remark="Call placement failed",
            agent_number=agent_number,
            caller_id=caller_id,
            destination_number=destination_number,
            error_message=str(exc),
            call_source=call_source,
        )
        LeadActivity.objects.create(
            lead=lead,
            type=LeadActivityType.CALL,
            metadata={
                "event": "call_failed",
                "error": str(exc),
                "call_id": call.id,
            },
            created_by=actor,
        )
        raise

    call = LeadCall.objects.create(
        lead=lead,
        agent=actor,
        vendor=LeadCall.Vendor.SMARTFLO,
        ref_id=result.ref_id or None,
        status=LeadCall.Status.QUEUED if result.success else LeadCall.Status.FAILED,
        remark=result.message,
        remark_pending=True,
        agent_number=agent_number,
        caller_id=caller_id,
        destination_number=destination_number,
        raw_response=result.raw or {},
        call_source=call_source,
    )
    LeadActivity.objects.create(
        lead=lead,
        type=LeadActivityType.CALL,
        metadata={
            "event": "call_placed",
            "call_id": call.id,
            "ref_id": call.ref_id,
            "vendor": call.vendor,
        },
        created_by=actor,
    )

    if call_source == "failed_ftd":
        followup_url = reverse("admin:leads_failedftdlead_call_followup_modal", args=[lead.id])
    elif call_source == "customer_login":
        followup_url = reverse("admin:leads_customerloginlead_call_followup_modal", args=[lead.id])
    else:
        followup_url = reverse("admin:leads_lead_call_followup_modal", args=[lead.id])
    create_remark_pending_notification(
        user_id=actor.id,
        lead_id=lead.id,
        call_id=call.id,
        followup_url=followup_url,
    )

    return call


def _resolve_lead_call(*, ref_id: str, call_id: str) -> LeadCall | None:
    if ref_id:
        call = LeadCall.objects.filter(ref_id=ref_id).select_related("lead", "agent").first()
        if call:
            return call
    if call_id:
        call = LeadCall.objects.filter(call_id=call_id).select_related("lead", "agent").order_by("-id").first()
        if call:
            return call
    return None


def _extract_record_payload(record_response: dict[str, Any], *, call_id: str) -> dict[str, Any]:
    results = record_response.get("results")
    if isinstance(results, list):
        for item in results:
            if isinstance(item, dict) and str(item.get("call_id") or "") == call_id:
                return item
        for item in results:
            if isinstance(item, dict):
                return item
    return {}


@transaction.atomic
def _ingest_inbound_webhook(payload: dict[str, Any]) -> LeadCallWebhook:
    """Process an inbound call webhook from the vendor.

    Creates or updates a LeadCall with is_outgoing=False, resolving agent and lead
    by matching phone numbers.
    """
    call_id = _trim_for_field(LeadCallWebhook, "call_id", payload.get("call_id"))
    
    if call_id:
        from django.db import connection
        if connection.vendor == "postgresql":
            import hashlib
            lock_id = int(hashlib.md5(f"inbound_call_{call_id}".encode()).hexdigest()[:15], 16)
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_id])

    uuid_val = _trim_for_field(LeadCallWebhook, "uuid", payload.get("uuid"))
    call_status_raw = str(
        payload.get("call_status") or payload.get("status") or ""
    ).strip().lower()

    # --- Agent resolution: strip +91 → match AgentProfile.mobile (10-digit) ---
    agent_user = None
    agent_number_raw = ""
    answered_agent_obj = payload.get("answered_agent")
    if isinstance(answered_agent_obj, dict):
        agent_number_raw = str(answered_agent_obj.get("agent_number") or "").strip()

    if not agent_number_raw:
        agent_number_raw = str(
            payload.get("answer_agent_number")
            or payload.get("answered_agent_number")
            or payload.get("agent_number")
            or payload.get("agent_number_with_prefix")
            or ""
        ).strip()
    if agent_number_raw:
        agent_mobile_10 = _normalize_to_10_digits(agent_number_raw)
        if agent_mobile_10:
            from apps.main.models import AgentProfile

            profile = (
                AgentProfile.objects.filter(mobile=agent_mobile_10)
                .select_related("user")
                .first()
            )
            if profile:
                agent_user = profile.user
            else:
                logger.info(
                    "Inbound call: no AgentProfile for mobile=%s", agent_mobile_10
                )

    # --- Lead resolution: normalize caller number → match Lead.mobile (10-digit, unique) ---
    lead = None
    caller_number_raw = str(
        payload.get("caller_id_number")
        or payload.get("caller_id_num")
        or payload.get("caller_id")
        or payload.get("customer_no_with_prefix ")
        or payload.get("customer_no_with_prefix")
        or ""
    ).strip()
    caller_mobile_10 = ""
    if caller_number_raw:
        caller_mobile_10 = _normalize_to_10_digits(caller_number_raw)

    # --- Agent-leg deduplication: ignore if caller is a registered agent ---
    if caller_mobile_10:
        from apps.main.models import AgentProfile
        if AgentProfile.objects.filter(mobile=caller_mobile_10).exists():
            webhook = LeadCallWebhook.objects.create(
                lead_call=None,
                vendor=LeadCall.Vendor.SMARTFLO,
                call_id=call_id,
                uuid=uuid_val,
                call_status=call_status_raw,
                payload=payload,
            )
            logger.info("Ignored agent-leg call webhook: caller_id=%s, call_id=%s", caller_mobile_10, call_id)
            return webhook

    if caller_mobile_10:
        lead = Lead.objects.select_for_update().filter(mobile=caller_mobile_10).first()

    # --- Status mapping ---
    is_answered = call_status_raw == "answered"
    status = LeadCall.Status.ANSWERED if is_answered else LeadCall.Status.MISSED
    call_connected = is_answered

    # --- Duration (prioritize outbound_sec as conversation talktime) ---
    inbound_sec = _parse_outbound_sec(
        payload.get("outbound_sec")
        or payload.get("billsec")
        or payload.get("duration")
        or payload.get("call_duration")
    )

    # --- Recording URL ---
    recording_url = _trim_for_field(
        LeadCall, "recording_url", payload.get("recording_url")
    )

    # --- Ended at (parse IST timestamp) ---
    ended_at = None
    ended_stamp = payload.get("end_stamp") or payload.get("ended_at")
    if ended_stamp:
        try:
            ist_dt = datetime.fromisoformat(
                str(ended_stamp).replace(" ", "T")
            ).replace(tzinfo=ZoneInfo("Asia/Kolkata"))
            ended_at = ist_dt.astimezone(dt_timezone.utc)
        except (ValueError, TypeError):
            ended_at = timezone.now()

    # --- Find or Create LeadCall ---
    existing_call = None
    if call_id:
        existing_call = LeadCall.objects.filter(call_id=call_id, is_outgoing=False).first()

    if existing_call:
        updates = []
        if status != existing_call.status:
            existing_call.status = status
            updates.append("status")
        if call_connected and not existing_call.call_connected:
            existing_call.call_connected = True
            updates.append("call_connected")
        if inbound_sec is not None and existing_call.inbound_sec != inbound_sec:
            existing_call.inbound_sec = inbound_sec
            updates.append("inbound_sec")
        if recording_url and existing_call.recording_url != recording_url:
            existing_call.recording_url = recording_url
            updates.append("recording_url")
        if ended_at and existing_call.ended_at is None:
            existing_call.ended_at = ended_at
            updates.append("ended_at")
        
        # Merge raw response
        if isinstance(existing_call.raw_response, dict):
            existing_call.raw_response.update(payload)
            updates.append("raw_response")
        else:
            existing_call.raw_response = payload
            updates.append("raw_response")
            
        if updates:
            existing_call.save(update_fields=updates)
        lead_call = existing_call
        logger.info("Updated existing inbound call_id=%s status=%s", call_id, status)
    else:
        # Create LeadCall
        lead_call = LeadCall.objects.create(
            lead=lead,
            agent=agent_user,
            vendor=LeadCall.Vendor.SMARTFLO,
            call_id=call_id,
            status=status,
            call_connected=call_connected,
            is_outgoing=False,
            inbound_sec=inbound_sec,
            caller_id=_trim_for_field(LeadCall, "caller_id", caller_number_raw),
            destination_number=_trim_for_field(
                LeadCall,
                "destination_number",
                payload.get("destination_number") or payload.get("did_number") or "",
            ),
            agent_number=_trim_for_field(LeadCall, "agent_number", agent_number_raw),
            recording_url=recording_url,
            ended_at=ended_at,
            raw_response=payload,
            remark=call_status_raw,
        )

    # --- Create LeadCallWebhook (audit trail) ---
    webhook = LeadCallWebhook.objects.create(
        lead_call=lead_call,
        vendor=LeadCall.Vendor.SMARTFLO,
        call_id=call_id,
        uuid=uuid_val,
        call_status=call_status_raw,
        payload=payload,
    )

    # --- Create LeadActivity if lead was matched ---
    if lead and not existing_call:
        LeadActivity.objects.create(
            lead=lead,
            type=LeadActivityType.CALL_RECEIVED,
            metadata={
                "event": "call_received",
                "call_id": lead_call.id,
                "is_answered": is_answered,
                "inbound_sec": inbound_sec if inbound_sec is not None else 0,
                "agent_id": agent_user.id if agent_user else None,
                "caller_number": caller_mobile_10,
            },
            created_by=agent_user,
        )

    # --- Manage remark pending state & notifications ---
    if lead and agent_user:
        if lead_call.call_connected:
            is_completed = bool(ended_stamp or lead_call.ended_at)
            if is_completed:
                if lead.assigned_to_id == agent_user.id:
                    # Lead is assigned to calling agent -> remark is pending
                    if not lead_call.call_remark:
                        if not lead_call.remark_pending:
                            lead_call.remark_pending = True
                            lead_call.save(update_fields=["remark_pending"])
                        
                        try:
                            from apps.leads.models import FailedFTDLead
                            is_failed_ftd = FailedFTDLead.objects.filter(id=lead.id).exists()
                        except Exception:
                            is_failed_ftd = False
                        
                        if is_failed_ftd:
                            followup_url = reverse("admin:leads_failedftdlead_call_followup_modal", args=[lead.id])
                        else:
                            followup_url = reverse("admin:leads_lead_call_followup_modal", args=[lead.id])
                        
                        create_remark_pending_notification(
                            user_id=agent_user.id,
                            lead_id=lead.id,
                            call_id=lead_call.id,
                            followup_url=followup_url,
                            extra_data={"is_incoming": True},
                        )
                    else:
                        if lead_call.remark_pending:
                            lead_call.remark_pending = False
                            lead_call.save(update_fields=["remark_pending"])
                else:
                    # Lead is NOT assigned to calling agent -> auto-clear remark and notification
                    if lead_call.remark_pending:
                        lead_call.remark_pending = False
                        lead_call.save(update_fields=["remark_pending"])
                    
                    # Clear notification
                    from apps.notifications.models import Notification
                    from apps.utils.realtime import notify_group

                    Notification.objects.filter(
                        user=agent_user,
                        type="lead",
                        action="remark_pending",
                        reference_id=lead.id,
                        is_cleared=False,
                    ).update(is_cleared=True)
                    
                    # Notify WebSocket
                    notify_group(
                        group_name=f"agent_{agent_user.id}",
                        payload={
                            "type": "remark_cleared",
                            "call_id": lead_call.id,
                            "lead_id": lead.id,
                        },
                    )
            else:
                # Call is ongoing / answered but not completed yet
                if not lead_call.remark_pending:
                    lead_call.remark_pending = True
                    lead_call.save(update_fields=["remark_pending"])
                
                try:
                    from apps.leads.models import FailedFTDLead
                    is_failed_ftd = FailedFTDLead.objects.filter(id=lead.id).exists()
                except Exception:
                    is_failed_ftd = False
                
                if is_failed_ftd:
                    followup_url = reverse("admin:leads_failedftdlead_call_followup_modal", args=[lead.id])
                else:
                    followup_url = reverse("admin:leads_lead_call_followup_modal", args=[lead.id])
                
                create_remark_pending_notification(
                    user_id=agent_user.id,
                    lead_id=lead.id,
                    call_id=lead_call.id,
                    followup_url=followup_url,
                    extra_data={"is_incoming": True},
                )

    logger.info(
        "Inbound call processed: call_id=%s lead=%s agent=%s status=%s",
        call_id,
        lead.id if lead else None,
        agent_user.id if agent_user else None,
        status,
    )

    return webhook


def ingest_smartflo_webhook(*, payload: dict[str, Any]) -> LeadCallWebhook:
    # --- Inbound detection ---
    direction = str(payload.get("direction") or "").strip().lower()
    if direction == "inbound":
        return _ingest_inbound_webhook(payload)

    ref_id = _trim_for_field(LeadCallWebhook, "ref_id", payload.get("ref_id"))
    call_id = _trim_for_field(LeadCallWebhook, "call_id", payload.get("call_id"))
    uuid = _trim_for_field(LeadCallWebhook, "uuid", payload.get("uuid"))
    call_status = _trim_for_field(LeadCallWebhook, "call_status", payload.get("call_status"))

    lead_call = _resolve_lead_call(ref_id=ref_id, call_id=call_id)
    webhook = LeadCallWebhook.objects.create(
        lead_call=lead_call,
        vendor=LeadCall.Vendor.SMARTFLO,
        ref_id=ref_id,
        call_id=call_id,
        uuid=uuid,
        call_status=call_status,
        payload=payload,
    )

    if not lead_call:
        return webhook

    updates: list[str] = []
    if ref_id and lead_call.ref_id != ref_id:
        lead_call.ref_id = ref_id
        updates.append("ref_id")
    if call_id and lead_call.call_id != call_id:
        lead_call.call_id = call_id
        updates.append("call_id")

    call_connected = _is_truthy_flag(payload.get("call_connected"))
    mapped = LeadCall.Status.ANSWERED if call_connected else _map_call_status(call_status)
    # Race guard: only transition QUEUED -> final state via webhook.
    # If API fallback already finalized this call, skip the overwrite.
    if mapped != lead_call.status and lead_call.status == LeadCall.Status.QUEUED:
        lead_call.status = mapped
        updates.append("status")
    elif lead_call.status != LeadCall.Status.QUEUED:
        logger.warning(
            "Webhook skipped status overwrite for lead_call=%s: current=%s, incoming=%s",
            lead_call.id, lead_call.status, mapped,
        )

    # call_connected can only go False -> True, never reverse
    newly_connected = call_connected and not lead_call.call_connected
    if newly_connected:
        lead_call.call_connected = True
        updates.append("call_connected")

    remark = str(payload.get("reason_key") or call_status or "").strip()
    if remark and lead_call.remark != remark:
        lead_call.remark = remark[:2000]
        updates.append("remark")

    recording_url = _trim_for_field(LeadCall, "recording_url", payload.get("recording_url"))
    if recording_url and lead_call.recording_url != recording_url:
        lead_call.recording_url = recording_url
        updates.append("recording_url")

    ended_stamp = payload.get("end_stamp")
    if ended_stamp and lead_call.ended_at is None:
        lead_call.ended_at = timezone.now()
        updates.append("ended_at")

    outbound_sec = _parse_outbound_sec(payload.get("outbound_sec"))
    if outbound_sec is not None and lead_call.outbound_sec != outbound_sec:
        lead_call.outbound_sec = outbound_sec
        updates.append("outbound_sec")

    if updates:
        lead_call.save(update_fields=updates)

    if newly_connected and lead_call.agent_id and lead_call.lead_id:
        clear_all_notifications_for_lead(user_id=lead_call.agent_id, lead_id=lead_call.lead_id, exclude_remark_pending=True)
        lead = Lead.objects.filter(id=lead_call.lead_id).first()
        if lead:
            complete_active_reminders_for_user(lead=lead, actor=lead_call.agent)
            from apps.leads.services.webhooks import trigger_lead_agent_webhook_on_connection
            trigger_lead_agent_webhook_on_connection(lead, lead_call)
        # Assignment is handled by periodic scheduler (process_online_agents_backlog).
        # if lead and lead.assigned_to_id == lead_call.agent_id:
        #     transaction.on_commit(lambda agent_id=lead_call.agent_id: attempt_assign_lead_to_agent(agent_id=agent_id))

    # commented call/records to get details
    # as webhook has sufficient info
    # will activate in case required
    # if call_id:
    #     provider = get_calling_provider()
    #     try:
    #         record_response = provider.fetch_call_record(call_id=call_id)
    #     except CallingProviderError:
    #         return webhook

    #     record_payload = _extract_record_payload(record_response, call_id=call_id)
    #     status = str(record_payload.get("status") or "").strip()
    #     recording_url = str(record_payload.get("recording_url") or "").strip()
    #     ref = str(record_payload.get("ref_id") or ref_id or "").strip()

    #     record, created = LeadCallRecord.objects.get_or_create(
    #         lead_call=lead_call,
    #         defaults={
    #             "vendor": LeadCall.Vendor.SMARTFLO,
    #             "call_id": call_id,
    #             "ref_id": ref,
    #             "status": status,
    #             "recording_url": recording_url,
    #             "payload": record_payload or record_response,
    #             "synced_at": timezone.now(),
    #         },
    #     )
    #     if not created:
    #         record.call_id = call_id
    #         record.ref_id = ref
    #         record.status = status
    #         record.recording_url = recording_url
    #         record.payload = record_payload or record_response
    #         record.synced_at = timezone.now()
    #         record.save(update_fields=["call_id", "ref_id", "status", "recording_url", "payload", "synced_at"])

    return webhook


def _normalize_api_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Map Smartflo API field names to internal keys.

    Scans all results to find the first record with a completed status
    (answered or missed). Smartflo may return multiple records per ref_id
    and results[0] may not be the completed one.
    """
    results = raw.get("results")
    if not isinstance(results, list) or not results:
        return {}

    # Find first record with a completed status
    record = None
    for item in results:
        if isinstance(item, dict):
            status = str(item.get("status") or "").strip().lower()
            if status in ("answered", "missed"):
                record = item
                break

    # Fall back to results[0] if no completed record found
    if record is None:
        record = results[0]
    if not isinstance(record, dict):
        return {}

    normalized: dict[str, Any] = {"_raw_record": record}

    # Status
    normalized["call_status"] = str(record.get("status") or "").strip().lower()

    # Call connected derived from answered_seconds
    try:
        normalized["call_connected"] = int(record.get("answered_seconds") or 0) > 0
    except (TypeError, ValueError):
        normalized["call_connected"] = False

    # Reason, duration, timestamps
    normalized["reason_key"] = str(record.get("reason") or "").strip()
    
    # Prioritize answered_seconds (actual conversation duration) for answered calls,
    # fallback to call_duration (total duration) for missed/failed calls or if answered_seconds is absent.
    call_status = str(record.get("status") or "").strip().lower()
    if call_status == "answered":
        answered_seconds = record.get("answered_seconds")
        if answered_seconds is not None and answered_seconds != "":
            normalized["outbound_sec"] = _parse_outbound_sec(answered_seconds)
        else:
            normalized["outbound_sec"] = _parse_outbound_sec(record.get("call_duration"))
    else:
        normalized["outbound_sec"] = _parse_outbound_sec(record.get("call_duration"))
        
    normalized["end_stamp"] = record.get("end_stamp")
    normalized["recording_url"] = _trim_for_field(LeadCall, "recording_url", record.get("recording_url"))

    # Identifiers
    normalized["ref_id"] = _trim_for_field(LeadCallWebhook, "ref_id", record.get("ref_id"))
    normalized["call_id"] = _trim_for_field(LeadCallWebhook, "call_id", record.get("call_id"))
    normalized["uuid"] = _trim_for_field(LeadCallWebhook, "uuid", record.get("uuid"))

    # Metadata
    normalized["agent_number"] = _trim_for_field(LeadCall, "agent_number", record.get("agent_number_with_prefix"))
    normalized["caller_id"] = _trim_for_field(LeadCall, "caller_id", record.get("caller_id_num"))
    normalized["destination_number"] = _trim_for_field(LeadCall, "destination_number", record.get("client_number"))

    return normalized


def _apply_call_record_to_lead(
    lead_call: LeadCall,
    normalized: dict[str, Any],
) -> tuple[list[str], bool]:
    """Apply a normalized API record to a LeadCall row.

    Returns (updated_fields, newly_connected).
    Raises ValueError if the call is not in a final (answered/missed) state.
    """
    call_status = str(normalized.get("call_status") or "").strip().lower()
    if call_status not in ("answered", "missed"):
        raise ValueError(f"Call not completed yet: status={call_status}")

    # Must be QUEUED to accept this update for outbound calls.
    # For inbound calls, we only fetch after final state is set by webhook, so allow updating.
    if lead_call.is_outgoing and lead_call.status != LeadCall.Status.QUEUED:
        logger.info(
            "Skipping API update for lead_call=%s: already status=%s",
            lead_call.id, lead_call.status,
        )
        return [], False

    updates: list[str] = []
    call_connected = bool(normalized.get("call_connected", False))
    mapped = LeadCall.Status.ANSWERED if call_connected else _map_call_status(call_status)

    if mapped != lead_call.status:
        lead_call.status = mapped
        updates.append("status")

    newly_connected = call_connected and not lead_call.call_connected
    if newly_connected:
        lead_call.call_connected = True
        updates.append("call_connected")

    remark = str(normalized.get("reason_key") or call_status or "").strip()
    if remark and lead_call.remark != remark:
        lead_call.remark = remark[:2000]
        updates.append("remark")

    recording_url = str(normalized.get("recording_url") or "").strip()
    if recording_url and lead_call.recording_url != recording_url:
        lead_call.recording_url = recording_url
        updates.append("recording_url")

    call_id = str(normalized.get("call_id") or "").strip()
    if call_id and lead_call.call_id != call_id:
        lead_call.call_id = call_id
        updates.append("call_id")

    ended_stamp = normalized.get("end_stamp")
    if ended_stamp and lead_call.ended_at is None:
        try:
            # Smartflo sends IST (Asia/Kolkata) — parse as IST, then convert to UTC for storage
            ist_dt = datetime.fromisoformat(ended_stamp.replace(" ", "T")).replace(
                tzinfo=ZoneInfo("Asia/Kolkata")
            )
            lead_call.ended_at = ist_dt.astimezone(dt_timezone.utc)
        except (ValueError, TypeError):
            lead_call.ended_at = timezone.now()
        updates.append("ended_at")

    duration_sec = _parse_outbound_sec(normalized.get("outbound_sec"))
    if duration_sec is not None:
        if lead_call.is_outgoing:
            if lead_call.outbound_sec != duration_sec:
                lead_call.outbound_sec = duration_sec
                updates.append("outbound_sec")
        else:
            if lead_call.inbound_sec != duration_sec:
                lead_call.inbound_sec = duration_sec
                updates.append("inbound_sec")

    agent_number = str(normalized.get("agent_number") or "").strip()
    if agent_number and lead_call.agent_number != agent_number:
        lead_call.agent_number = agent_number
        updates.append("agent_number")

    caller_id = str(normalized.get("caller_id") or "").strip()
    if caller_id and lead_call.caller_id != caller_id:
        lead_call.caller_id = caller_id
        updates.append("caller_id")

    dest = str(normalized.get("destination_number") or "").strip()
    if dest and lead_call.destination_number != dest:
        lead_call.destination_number = dest
        updates.append("destination_number")

    return updates, newly_connected


def process_call_record_by_ref_id(
    *,
    ref_id: str,
    max_retries: int,
    now: Any = None,
) -> dict[str, Any]:
    """Fetch, normalize, and apply a Smartflo call record by ref_id.

    Args:
        ref_id: The call's ref_id on Smartflo.
        max_retries: Skip the call if its fetch_retry_count already >= this.
        now: Override for testing; defaults to timezone.now().

    Returns a result dict with keys:
        outcome: "updated" | "skipped_pending" | "skipped_404" | "skipped_max_retries" | "failed"
        call_id: The LeadCall.id if resolved, else None
        error: Error message if outcome is "failed"

    Retry-count semantics:
        - 404 (not yet on Smartflo): NO increment — re-checked next cycle
        - Empty results (200 OK, call pending): increment
        - 5xx / connection error: increment
        - Non-completed status (still ongoing): NO increment (counted as pending)
    """
    from apps.utils.calling import get_calling_provider

    now = now or timezone.now()
    provider = get_calling_provider()

    # Resolve the LeadCall row
    lead_call = LeadCall.objects.filter(ref_id=ref_id).select_related("lead", "agent").first()
    if not lead_call:
        return {"outcome": "failed", "call_id": None, "error": f"No LeadCall found for ref_id={ref_id}"}

    # Skip if already finalized or max retries reached
    if lead_call.status != LeadCall.Status.QUEUED:
        return {"outcome": "skipped_pending", "call_id": lead_call.id, "error": None}
    if lead_call.fetch_retry_count >= max_retries:
        return {"outcome": "skipped_max_retries", "call_id": lead_call.id, "error": None}

    # Fetch from Smartflo API — only increment retry count on actual failures
    raw_response = None
    api_error: str | None = None
    try:
        raw_response = provider.fetch_call_record_by_ref_id(ref_id=ref_id)
    except CallingProviderError as exc:
        api_error = str(exc)
        logger.warning("Smartflo API error for ref_id=%s: %s", ref_id, exc)

    # Always update last_fetched_at so admins see the last attempt
    lead_call.last_fetched_at = now

    if api_error:
        # 5xx / connection error — increment retry, do NOT update call
        lead_call.fetch_retry_count += 1
        lead_call.save(update_fields=["last_fetched_at", "fetch_retry_count"])
        return {"outcome": "failed", "call_id": lead_call.id, "error": api_error}

    if raw_response is None:
        # HTTP 404 — record not yet on Smartflo, do NOT count as a failure retry
        lead_call.save(update_fields=["last_fetched_at"])
        logger.debug("Smartflo 404 for ref_id=%s — call not yet processed", ref_id)
        return {"outcome": "skipped_404", "call_id": lead_call.id, "error": None}

    results = raw_response.get("results", [])
    if not results:
        # 200 OK but empty results — call pending, count as failure
        lead_call.fetch_retry_count += 1
        lead_call.save(update_fields=["last_fetched_at", "fetch_retry_count"])
        logger.warning("Smartflo returned empty results for ref_id=%s", ref_id)
        return {"outcome": "failed", "call_id": lead_call.id, "error": "Empty results"}

    normalized = _normalize_api_payload(raw_response)
    matched_record = normalized.get("_raw_record", {})  # the record we actually matched

    # Create webhook audit entry — store only the matched record, not the full response
    LeadCallWebhook.objects.create(
        lead_call=lead_call,
        vendor=LeadCall.Vendor.SMARTFLO,
        ref_id=str(normalized.get("ref_id") or "").strip(),
        call_id=str(normalized.get("call_id") or "").strip(),
        uuid=str(normalized.get("uuid") or "").strip(),
        call_status=str(normalized.get("call_status") or "").strip(),
        payload=matched_record if matched_record else {},
    )

    try:
        updates, newly_connected = _apply_call_record_to_lead(lead_call, normalized)
    except ValueError:
        # Call not completed yet (status not answered/missed) — no retry increment
        logger.debug("Call for ref_id=%s not yet completed on Smartflo", ref_id)
        lead_call.save(update_fields=["last_fetched_at"])
        return {"outcome": "skipped_pending", "call_id": lead_call.id, "error": None}

    if updates:
        update_fields = set(updates)
        update_fields.add("last_fetched_at")
        lead_call.save(update_fields=list(update_fields))
    else:
        lead_call.save(update_fields=["last_fetched_at"])

    if newly_connected and lead_call.agent_id and lead_call.lead_id:
        clear_all_notifications_for_lead(user_id=lead_call.agent_id, lead_id=lead_call.lead_id)
        lead = Lead.objects.filter(id=lead_call.lead_id).first()
        if lead:
            complete_active_reminders_for_user(lead=lead, actor=lead_call.agent)
            from apps.leads.services.webhooks import trigger_lead_agent_webhook_on_connection
            trigger_lead_agent_webhook_on_connection(lead, lead_call)

    logger.info("Call fallback updated ref_id=%s: fields=%s", ref_id, updates)
    return {"outcome": "updated", "call_id": lead_call.id, "error": None}


def process_inbound_call_record_by_call_id(
    *,
    call_id: str,
    max_retries: int,
    now: Any = None,
) -> dict[str, Any]:
    """Fetch, normalize, and apply a Smartflo inbound call record by call_id."""
    from apps.utils.calling import get_calling_provider

    now = now or timezone.now()
    provider = get_calling_provider()

    lead_call = LeadCall.objects.filter(call_id=call_id, is_outgoing=False).select_related("lead", "agent").first()
    if not lead_call:
        return {"outcome": "failed", "call_id": None, "error": f"No LeadCall found for call_id={call_id}"}

    if lead_call.inbound_sec is not None:
        return {"outcome": "skipped_pending", "call_id": lead_call.id, "error": None}
    if lead_call.fetch_retry_count >= max_retries:
        return {"outcome": "skipped_max_retries", "call_id": lead_call.id, "error": None}

    raw_response = None
    api_error: str | None = None
    try:
        raw_response = provider.fetch_call_record(call_id=call_id)
    except CallingProviderError as exc:
        api_error = str(exc)
        logger.warning("Smartflo API error for call_id=%s: %s", call_id, exc)

    lead_call.last_fetched_at = now

    if api_error:
        lead_call.fetch_retry_count += 1
        lead_call.save(update_fields=["last_fetched_at", "fetch_retry_count"])
        return {"outcome": "failed", "call_id": lead_call.id, "error": api_error}

    results = raw_response.get("results", [])
    if not results:
        lead_call.fetch_retry_count += 1
        lead_call.save(update_fields=["last_fetched_at", "fetch_retry_count"])
        logger.warning("Smartflo returned empty results for call_id=%s", call_id)
        return {"outcome": "failed", "call_id": lead_call.id, "error": "Empty results"}

    normalized = _normalize_api_payload(raw_response)
    matched_record = normalized.get("_raw_record", {})

    LeadCallWebhook.objects.create(
        lead_call=lead_call,
        vendor=LeadCall.Vendor.SMARTFLO,
        ref_id=str(normalized.get("ref_id") or "").strip(),
        call_id=str(normalized.get("call_id") or "").strip(),
        uuid=str(normalized.get("uuid") or "").strip(),
        call_status=str(normalized.get("call_status") or "").strip(),
        payload=matched_record if matched_record else {},
    )

    try:
        updates, newly_connected = _apply_call_record_to_lead(lead_call, normalized)
    except ValueError:
        lead_call.save(update_fields=["last_fetched_at"])
        return {"outcome": "skipped_pending", "call_id": lead_call.id, "error": None}

    if updates:
        update_fields = set(updates)
        update_fields.add("last_fetched_at")
        lead_call.save(update_fields=list(update_fields))
    else:
        lead_call.save(update_fields=["last_fetched_at"])

    if newly_connected and lead_call.agent_id and lead_call.lead_id:
        clear_all_notifications_for_lead(user_id=lead_call.agent_id, lead_id=lead_call.lead_id)
        lead = Lead.objects.filter(id=lead_call.lead_id).first()
        if lead:
            complete_active_reminders_for_user(lead=lead, actor=lead_call.agent)
            from apps.leads.services.webhooks import trigger_lead_agent_webhook_on_connection
            trigger_lead_agent_webhook_on_connection(lead, lead_call)

    logger.info("Call fallback updated inbound call_id=%s: fields=%s", call_id, updates)
    return {"outcome": "updated", "call_id": lead_call.id, "error": None}
