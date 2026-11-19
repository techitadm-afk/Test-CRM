from __future__ import annotations

from decimal import Decimal, InvalidOperation
from datetime import datetime, time, timezone as dt_timezone
from typing import Any

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date

from apps.main.models import AgentLanguage, AgentSource
from apps.leads.constants import LeadStage, LeadStatus
from apps.leads.models import Lead, LeadReminder
from apps.leads.tasks import process_online_agents_backlog_task


def _normalize_ftd_state(lead: Lead, update_fields: list[str]) -> None:
    if lead.ftd_amount is None or lead.ftd_amount <= 0:
        return
    if lead.stage != LeadStage.STOP:
        lead.stage = LeadStage.STOP
        update_fields.append("stage")
    if lead.status != LeadStatus.FTD:
        lead.status = LeadStatus.FTD
        update_fields.append("status")
    if lead.is_assignable:
        lead.is_assignable = False
        update_fields.append("is_assignable")


def _resolve_agent_source(source_value: Any) -> AgentSource | None:
    value = str(source_value or "").strip()
    if not value:
        return None

    source = AgentSource.objects.filter(name__iexact=value).first()
    if source:
        return source

    return AgentSource.objects.create(name=value)


def _resolve_agent_language(language_value: Any) -> AgentLanguage | None:
    value = str(language_value or "").strip()
    if not value:
        return None

    language = AgentLanguage.objects.filter(name__iexact=value).first()
    if language:
        return language

    return AgentLanguage.objects.create(name=value)


def _default_stage_for_account(ark_account_id: Any) -> str:
    return LeadStage.PROGRESS if str(ark_account_id or "").strip() else LeadStage.START


def _resolve_ftd_amount(value: Any) -> Decimal | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return Decimal(raw)
    except (InvalidOperation, TypeError, ValueError):
        return None


def _resolve_ftd_date(value: Any):
    if value in (None, "", 0, "0"):
        return None
    if isinstance(value, datetime):
        if timezone.is_naive(value):
            return timezone.make_aware(value, dt_timezone.utc)
        return value
    if isinstance(value, (int, float)):
        if value <= 0:
            return None
        ts = float(value)
        if ts > 1e11:
            ts = ts / 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=dt_timezone.utc)
        except (TypeError, ValueError, OSError):
            return None
    raw = str(value or "").strip()
    if not raw or raw == "0":
        return None
    if "T" in raw:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if timezone.is_naive(dt):
                return timezone.make_aware(dt, dt_timezone.utc)
            return dt
        except ValueError:
            pass
    if raw.isdigit():
        ts = float(raw)
        if ts <= 0:
            return None
        if ts > 1e11:
            ts = ts / 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=dt_timezone.utc)
        except (TypeError, ValueError, OSError):
            return None
    parsed_date = parse_date(raw)
    if not parsed_date:
        return None
    return timezone.make_aware(datetime.combine(parsed_date, time.min), dt_timezone.utc)


def _resolve_account_open_date(value: Any):
    if value in (None, "", 0, "0"):
        return None

    if isinstance(value, datetime):
        if timezone.is_naive(value):
            return timezone.make_aware(value, dt_timezone.utc)
        return value

    if isinstance(value, (int, float)):
        if value <= 0:
            return None
        ts = float(value)
        if ts > 1e11:
            ts = ts / 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=dt_timezone.utc)
        except (TypeError, ValueError, OSError):
            return None

    raw = str(value or "").strip()
    if not raw or raw == "0":
        return None

    if raw.isdigit():
        ts = float(raw)
        if ts <= 0:
            return None
        if ts > 1e11:
            ts = ts / 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=dt_timezone.utc)
        except (TypeError, ValueError, OSError):
            return None

    parsed_datetime = None
    if "T" in raw:
        try:
            parsed_datetime = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            parsed_datetime = None
    if parsed_datetime:
        if timezone.is_naive(parsed_datetime):
            return timezone.make_aware(parsed_datetime, timezone=dt_timezone.utc)
        return parsed_datetime

    parsed_date = parse_date(raw)
    if not parsed_date:
        return None
    return timezone.make_aware(datetime.combine(parsed_date, time.min), timezone=dt_timezone.utc)


@transaction.atomic
def create_or_update_lead(*, mobile: str, data: dict[str, Any], source: str) -> Lead:
    source_obj = _resolve_agent_source(data.get("source") or source)
    language_obj = _resolve_agent_language(data.get("language"))
    defaults = {
        "name": str(data.get("name") or "").strip(),
        "email": str(data.get("email") or "").strip(),
        "event_id": str(data.get("event_id") or "").strip(),
        "ark_account_id": str(data.get("ark_account_id") or data.get("account_id") or "").strip(),
        "account_open_date": _resolve_account_open_date(data.get("account_open_date")),
        "campaign_name": str(data.get("campaign_name") or data.get("campaign") or "").strip(),
        "campaign_placement": str(data.get("campaign_placement") or "").strip(),
        "ad_name": str(data.get("ad_name") or "").strip(),
        "ad_set_name": str(data.get("ad_set_name") or "").strip(),
        "ftd_amount": _resolve_ftd_amount(data.get("ftd_amount")),
        "ftd_date": _resolve_ftd_date(data.get("ftd_date")),
        "status": LeadStatus.OPEN,
        "is_assignable": True,
        "source": source_obj,
        "language": language_obj,
    }
    defaults["stage"] = _default_stage_for_account(defaults["ark_account_id"])

    lead, created = Lead.objects.get_or_create(
        mobile=mobile,
        defaults=defaults,
    )

    if created:
        if lead.assigned_to_id and lead.ark_account_id and lead.account_open_date:
            is_ftd = bool((lead.ftd_amount is not None and lead.ftd_amount > 0) or lead.ftd_date is not None or lead.stage == LeadStage.STOP)
            if not is_ftd:
                from apps.notifications.services.notification_service import create_account_opened_notification
                create_account_opened_notification(
                    user_id=lead.assigned_to_id,
                    lead_id=lead.id,
                    account_id=lead.ark_account_id,
                    account_open_date=lead.account_open_date,
                )

        def _trigger_backlog_assignment():
            if hasattr(process_online_agents_backlog_task, "delay"):
                process_online_agents_backlog_task.delay()  # type: ignore[attr-defined]
                return
            process_online_agents_backlog_task()

        transaction.on_commit(_trigger_backlog_assignment)
        return lead

    update_fields: list[str] = []
    # Note: a routine update no longer makes an unassignable lead assignable again (that undid
    # rollover "stop" and managers' "mark unassignable"). A newly opened account still re-opens
    # an unassigned lead further below.
    for field in ("name", "email"):
        value = defaults[field]
        if value and getattr(lead, field) != value:
            setattr(lead, field, value)
            update_fields.append(field)

    incoming_ark_account_id = defaults["ark_account_id"]
    if incoming_ark_account_id and lead.ark_account_id != incoming_ark_account_id:
        lead.ark_account_id = incoming_ark_account_id
        update_fields.append("ark_account_id")
        if lead.stage != LeadStage.PROGRESS and lead.stage != LeadStage.STOP:
            lead.stage = LeadStage.PROGRESS
            update_fields.append("stage")

    if language_obj and lead.language_id != language_obj.id:
        lead.language = language_obj
        update_fields.append("language")

    for field in ("ftd_amount", "ftd_date", "account_open_date"):
        value = defaults[field]
        if value is not None and getattr(lead, field) != value:
            setattr(lead, field, value)
            update_fields.append(field)
    _normalize_ftd_state(lead, update_fields)

    # Source override: if incoming source has can_override=True, it replaces the current source.
    incoming_source = source_obj
    if incoming_source and lead.source_id is None:
        # A lead created without a source takes the first one a webhook supplies.
        lead.source = incoming_source
        update_fields.append("source")
    elif incoming_source and incoming_source.can_override and lead.source and lead.source_id != incoming_source.id:
        old_source_name = lead.source.name
        lead.source = incoming_source
        update_fields.append("source")
        if "language" not in update_fields and language_obj and lead.language_id != language_obj.id:
            lead.language = language_obj
            update_fields.append("language")
        try:
            from apps.leads.models import LeadActivity
            from apps.leads.constants import LeadActivityType
            LeadActivity.objects.create(
                lead=lead,
                type=LeadActivityType.SOURCE_CHANGE,
                metadata={"from": old_source_name, "to": incoming_source.name},
            )
        except Exception:
            import logging
            _src_override_log = logging.getLogger(__name__)
            _src_override_log.exception("Failed to create SOURCE_CHANGE activity for lead %s", lead.id)

    # Handle account_id and account_open_date receipt
    has_account_details = bool(lead.ark_account_id and lead.account_open_date)
    account_details_received = bool(
        (defaults["ark_account_id"] and defaults["account_open_date"])
        or ("ark_account_id" in update_fields or "account_open_date" in update_fields)
    )
    is_ftd = bool((lead.ftd_amount is not None and lead.ftd_amount > 0) or lead.ftd_date is not None or lead.stage == LeadStage.STOP)

    if has_account_details and account_details_received and not is_ftd:
        if lead.assigned_to_id is not None:
            # 1. assigned_to is not null and no ftd -> send an info non-blocking notification
            from apps.notifications.services.notification_service import create_account_opened_notification
            create_account_opened_notification(
                user_id=lead.assigned_to_id,
                lead_id=lead.id,
                account_id=lead.ark_account_id,
                account_open_date=lead.account_open_date,
            )
        else:
            # 2. assigned_to is null and no ftd -> treat as new lead, attach assignment rule accordingly
            if not lead.is_assignable:
                lead.is_assignable = True
                update_fields.append("is_assignable")
            if lead.stage != LeadStage.PROGRESS:
                lead.stage = LeadStage.PROGRESS
                update_fields.append("stage")
            if lead.status != LeadStatus.OPEN:
                lead.status = LeadStatus.OPEN
                update_fields.append("status")
            if lead.required_grade_id is not None:
                lead.required_grade = None
                update_fields.append("required_grade")

            # Deactivate any lingering active assignments and clear prior agent workload
            from apps.leads.models import LeadAssignment
            from apps.leads.services.notification_assignment import clear_agent_lead_workload
            from apps.leads.services.assignment_consistency import reconcile_notifications_for_lead
            active_assigns = list(LeadAssignment.objects.filter(lead=lead, is_active=True))
            if active_assigns:
                now_ts = timezone.now()
                for a in active_assigns:
                    if a.agent_id:
                        clear_agent_lead_workload(lead_id=lead.id, agent_id=a.agent_id)
                LeadAssignment.objects.filter(lead=lead, is_active=True).update(
                    is_active=False, unassigned_at=now_ts, deactivation_reason="account_opened"
                )
                reconcile_notifications_for_lead(lead_id=lead.id)

            try:
                from apps.leads.models import LeadActivity
                from apps.leads.constants import LeadActivityType
                LeadActivity.objects.create(
                    lead=lead,
                    type=LeadActivityType.SYSTEM_EVENT,
                    metadata={
                        "event": "account_opened_new_lead",
                        "account_id": lead.ark_account_id,
                        "account_open_date": lead.account_open_date.isoformat() if lead.account_open_date else None,
                    },
                )
            except Exception:
                import logging
                _act_log = logging.getLogger(__name__)
                _act_log.exception("Failed to create account_opened_new_lead activity for lead %s", lead.id)

            def _trigger_backlog_assignment():
                if hasattr(process_online_agents_backlog_task, "delay"):
                    process_online_agents_backlog_task.delay()  # type: ignore[attr-defined]
                    return
                process_online_agents_backlog_task()

            transaction.on_commit(_trigger_backlog_assignment)

    if update_fields:
        lead.save(update_fields=[*list(set(update_fields)), "updated_at"])

    return lead


@transaction.atomic
def update_stage_if_needed(*, mobile: str, data: dict[str, Any], source: str) -> Lead | None:
    lead = Lead.objects.filter(mobile=mobile).first()
    if not lead:
        return None

    event_type = str(data.get("event_type") or "").strip().upper()
    account_created = bool(data.get("account_created")) or event_type == "ACCOUNT_CREATED"
    ftd_completed = bool(data.get("ftd_completed")) or event_type == "FTD_COMPLETED"

    next_stage = lead.stage
    next_status = lead.status

    if ftd_completed:
        next_stage = LeadStage.STOP
        next_status = LeadStatus.FTD
    elif account_created:
        next_stage = LeadStage.PROGRESS

    updates: list[str] = []
    if lead.stage != next_stage:
        lead.stage = next_stage
        updates.append("stage")
    if lead.status != next_status:
        lead.status = next_status
        updates.append("status")
    if ftd_completed:
        lead.is_assignable = False
        updates.append("is_assignable")

    if updates:
        lead.save(update_fields=[*updates, "updated_at"])

    if ftd_completed and lead.stage == LeadStage.STOP:
        _clear_future_reminders_for_lead(lead_id=lead.id)

    return lead


def _clear_future_reminders_for_lead(*, lead_id: int) -> None:
    """Clear all future reminders when lead reaches STOP stage (FTD completed)."""
    LeadReminder.objects.filter(
        lead_id=lead_id,
        is_triggered=False,
        is_completed=False,
    ).delete()


@transaction.atomic
def attach_metadata(*, mobile: str, metadata: dict[str, Any], source: str) -> Lead | None:
    lead = Lead.objects.filter(mobile=mobile).first()
    if not lead:
        return None

    if str(source or "").strip().upper() == "WEB":
        if lead.dynamic_data:
            lead.dynamic_data = {}
            lead.save(update_fields=["dynamic_data", "updated_at"])
        return lead

    # Preserve existing dynamic data and append only new metadata keys.
    merged = dict(lead.dynamic_data or {})
    incoming = dict(metadata or {})
    if not incoming:
        return lead

    merged.update(incoming)
    if merged != lead.dynamic_data:
        lead.dynamic_data = merged
        lead.save(update_fields=["dynamic_data", "updated_at"])
    return lead


@transaction.atomic
def update_ftd_by_mobile(*, mobile: str, data: dict[str, Any], source: str) -> Lead | None:
    lead = Lead.objects.select_for_update().filter(mobile=mobile).first()
    if not lead:
        return None

    ftd_amount = _resolve_ftd_amount(data.get("ftd_amount"))
    ftd_date = _resolve_ftd_date(data.get("ftd_date"))

    update_fields: list[str] = []
    if ftd_amount is not None and lead.ftd_amount != ftd_amount:
        lead.ftd_amount = ftd_amount
        update_fields.append("ftd_amount")
    if ftd_date is not None and lead.ftd_date != ftd_date:
        lead.ftd_date = ftd_date
        update_fields.append("ftd_date")

    _normalize_ftd_state(lead, update_fields)

    if update_fields:
        lead.save(update_fields=[*update_fields, "updated_at"])
    if (lead.ftd_amount is not None and lead.ftd_amount > 0) or lead.ftd_date is not None:
        from apps.notifications.services.notification_service import clear_customer_login_notification
        clear_customer_login_notification(lead_id=lead.id)
    return lead


@transaction.atomic
def handle_failed_ftd_by_mobile(*, mobile: str, data: dict[str, Any], source: str) -> Lead | None:
    lead = Lead.objects.select_for_update().filter(mobile=mobile).first()
    if not lead:
        return None

    failed_ftd_amount = _resolve_ftd_amount(data.get("failed_ftd_amount"))
    failed_ftd_date = _resolve_ftd_date(data.get("failed_ftd_date"))

    if failed_ftd_amount is None:
        raise ValueError("failed_ftd_amount is required")
    if failed_ftd_date is None:
        raise ValueError("failed_ftd_date is required")

    account_id = str(data.get("account_id") or "").strip()
    if account_id and not lead.ark_account_id:
        lead.ark_account_id = account_id
        lead.save(update_fields=["ark_account_id", "updated_at"])

    if lead.assigned_to_id:
        from apps.leads.models import FailedFTD
        FailedFTD.objects.create(
            lead=lead,
            agent=lead.assigned_to,
            failed_ftd_date=failed_ftd_date,
            failed_ftd_amount=failed_ftd_amount,
        )

        from apps.notifications.services.notification_service import create_failed_ftd_notification
        create_failed_ftd_notification(
            user_id=lead.assigned_to_id,
            lead_id=lead.id,
            amount=failed_ftd_amount,
            failed_date=failed_ftd_date,
            call_source="failed_ftd",
        )

    return lead


@transaction.atomic
def handle_customer_login_by_mobile(*, mobile: str, data: dict[str, Any], source: str) -> Lead | None:
    lead = Lead.objects.select_for_update().filter(mobile=mobile).first()
    if not lead:
        return None

    login_date = _resolve_ftd_date(data.get("login_date"))
    if login_date is None:
        raise ValueError("login_date is required")

    account_id = str(data.get("account_id") or "").strip()
    if account_id and not lead.ark_account_id:
        lead.ark_account_id = account_id
        lead.save(update_fields=["ark_account_id", "updated_at"])

    if lead.assigned_to_id:
        from apps.leads.models import CustomerLogin
        CustomerLogin.objects.create(
            lead=lead,
            agent=lead.assigned_to,
            account_id=account_id or lead.ark_account_id or "",
            login_date=login_date,
        )

        is_ftd_completed = (lead.ftd_amount is not None and lead.ftd_amount > 0) or (lead.ftd_date is not None)
        if not is_ftd_completed:
            from apps.notifications.services.notification_service import create_customer_login_notification
            create_customer_login_notification(
                user_id=lead.assigned_to_id,
                lead_id=lead.id,
                login_date=login_date,
                call_source="customer_login",
            )

    return lead


