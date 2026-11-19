from __future__ import annotations

from django.contrib.auth import get_user_model
from django.db import transaction

from apps.main.models import AgentProfile
from apps.leads.models import Lead
from apps.notifications.models import Notification
from apps.utils.realtime import notify_group

User = get_user_model()


def _agent_group_name(user_id: int) -> str:
    return f"agent_{int(user_id)}"


def _lead_context(lead_id: int) -> dict[str, str]:
    lead = Lead.objects.select_related("source", "language").filter(id=lead_id).first()
    if not lead:
        return {
            "name": "-",
            "source": "-",
            "language": "-",
            "lead_id": f"LEAD-{lead_id}",
        }
    return {
        "name": lead.name or "-",
        "source": lead.source.name if lead.source_id and lead.source else "-",
        "language": lead.language.name if lead.language_id and lead.language else "-",
        "lead_id": lead.lead_code,
    }


def _can_user_place_call_for_lead_snapshot(
    *,
    user,
    lead_assigned_to_id: int | None,
    lead_assigned_team_id: int | None,
    has_mobile: bool,
) -> bool:
    if not user or not bool(getattr(user, "is_active", False)):
        return False

    if bool(getattr(user, "is_superuser", False)):
        return has_mobile

    group_names = set(user.groups.values_list("name", flat=True))
    is_manager_or_team_leader = bool({"Manager", "Team Leader"} & group_names)

    if lead_assigned_to_id is None and is_manager_or_team_leader:
        return has_mobile
    if lead_assigned_to_id == user.id:
        return has_mobile
    if lead_assigned_team_id and user.managed_teams.filter(id=lead_assigned_team_id).exists():
        return has_mobile
    if lead_assigned_team_id and user.led_teams.filter(id=lead_assigned_team_id).exists():
        return has_mobile
    return False


def create_lead_call_notification(user_id: int, lead_id: int) -> Notification:
    lead_context = _lead_context(lead_id)
    with transaction.atomic():
        # If a FailedFTD notification already exists for this lead, do not overwrite
        # its extra_data with a generic "New Lead Assigned" notification.
        existing_ftd = Notification.objects.filter(
            user_id=user_id,
            type="lead",
            action="call",
            reference_id=lead_id,
            extra_data__has_key="call_source",
        ).exists()
        if existing_ftd:
            return Notification.objects.filter(
                user_id=user_id,
                type="lead",
                action="call",
                reference_id=lead_id,
            ).first()

        notification, created = Notification.objects.update_or_create(
            user_id=user_id,
            type="lead",
            action="call",
            reference_id=lead_id,
            defaults={
                "title": "New Lead Assigned",
                "message": "Call this lead",
                "is_cleared": False,
            },
        )

    if created:
        notify_group(
            group_name=_agent_group_name(user_id),
            payload={
                "type": "notify",
                "event": "lead_call_required",
                "lead_id": lead_id,
                "title": notification.title,
                "message": notification.message,
                "action": "call",
                "lead_context": lead_context,
            },
        )
    return notification


BLOCKING_NOTIFICATION_ACTIONS = ("call", "remark_pending", "due")


def has_pending_notifications(*, user_id: int) -> bool:
    return Notification.objects.filter(
        user_id=user_id,
        is_cleared=False,
        action__in=BLOCKING_NOTIFICATION_ACTIONS,
    ).exists()


def create_remark_pending_notification(*, user_id: int, lead_id: int, call_id: int, followup_url: str, extra_data: dict | None = None) -> Notification:
    with transaction.atomic():
        defaults = {
            "title": "Call Remark Pending",
            "message": "Please submit call remark before placing new calls",
            "is_cleared": False,
        }
        if extra_data is not None:
            defaults["extra_data"] = extra_data

        notification, created = Notification.objects.update_or_create(
            user_id=user_id,
            type="lead",
            action="remark_pending",
            reference_id=lead_id,
            defaults=defaults,
        )

    notify_group(
        group_name=_agent_group_name(user_id),
        payload={
            "type": "remark_pending",
            "call_id": call_id,
            "lead_id": lead_id,
            "followup_url": followup_url,
        },
    )
    return notification


def clear_all_notifications_for_lead(*, user_id: int, lead_id: int, exclude_remark_pending: bool = False, action: str | None = None) -> int:
    qs = Notification.objects.filter(
        user_id=user_id,
        reference_id=lead_id,
        is_cleared=False,
    )
    if exclude_remark_pending:
        qs = qs.exclude(action="remark_pending")
    if action:
        qs = qs.filter(action=action)
    updated = qs.update(is_cleared=True)
    if updated:
        notify_group(
            group_name=_agent_group_name(user_id),
            payload={
                "type": "notify",
                "event": "lead_call_cleared",
                "lead_id": lead_id,
                "action": action or "call",
            },
        )
    return updated


def clear_lead_call_notification(user_id: int, lead_id: int) -> int:
    return clear_all_notifications_for_lead(user_id=user_id, lead_id=lead_id, exclude_remark_pending=True)


def clear_remark_pending_notification(*, user_id: int, lead_id: int) -> int:
    return clear_all_notifications_for_lead(user_id=user_id, lead_id=lead_id, action="remark_pending")



def create_lead_reminder_due_notification(*, user_id: int, lead: Lead, note: str = "") -> Notification | None:
    lead_id = int(lead.id)
    clean_note = str(note or "").strip()
    message = "Call this lead"
    if clean_note:
        message = f"{message}. Note: {clean_note}"

    user = User.objects.filter(id=user_id).first()
    mobile_map = dict(AgentProfile.objects.filter(user_id=user_id).values_list("user_id", "mobile"))
    has_mobile = bool(str(mobile_map.get(user_id, "") or "").strip())
    if not _can_user_place_call_for_lead_snapshot(
        user=user,
        lead_assigned_to_id=lead.assigned_to_id,
        lead_assigned_team_id=lead.assigned_team_id,
        has_mobile=has_mobile,
    ):
        Notification.objects.filter(
            user_id=user_id,
            type="reminder",
            action__in=["call", "due"],
            reference_id=lead_id,
            is_cleared=False,
        ).update(is_cleared=True)
        return None

    with transaction.atomic():
        # Normalize legacy pending "due" reminders into call action to keep UI/actions consistent.
        has_pending_call = Notification.objects.filter(
            user_id=user_id,
            type="reminder",
            action="call",
            reference_id=lead_id,
            is_cleared=False,
        ).exists()
        legacy_due_qs = Notification.objects.filter(
            user_id=user_id,
            type="reminder",
            action="due",
            reference_id=lead_id,
            is_cleared=False,
        )
        if has_pending_call:
            legacy_due_qs.update(is_cleared=True)
        else:
            legacy_due_qs.update(
                action="call",
                title="Lead Reminder Due",
                message=message,
            )

        notification, created = Notification.objects.get_or_create(
            user_id=user_id,
            type="reminder",
            action="call",
            reference_id=lead_id,
            is_cleared=False,
            defaults={
                "title": "Lead Reminder Due",
                "message": message,
            },
        )
        if not created:
            updates: list[str] = []
            if notification.title != "Lead Reminder Due":
                notification.title = "Lead Reminder Due"
                updates.append("title")
            if notification.message != message:
                notification.message = message
                updates.append("message")
            if updates:
                notification.save(update_fields=updates)
    notify_group(
        group_name=_agent_group_name(user_id),
        payload={
            "type": "notify",
            "event": "lead_reminder_due",
            "lead_id": lead_id,
            "title": notification.title,
            "message": notification.message,
            "action": "call",
            "lead_context": _lead_context(lead_id),
            "note": clean_note,
        },
    )
    return notification


def clear_stale_call_notifications(*, user_id: int | None = None, batch_size: int = 2000) -> int:
    pending_qs = Notification.objects.filter(
        is_cleared=False,
        action="call",
        type__in=["lead", "reminder"],
    ).order_by("id")
    if user_id is not None:
        pending_qs = pending_qs.filter(user_id=int(user_id))

    rows = list(pending_qs.values("id", "user_id", "reference_id")[: max(1, int(batch_size))])
    if not rows:
        return 0

    user_ids = sorted({int(row["user_id"]) for row in rows})
    lead_ids = sorted({int(row["reference_id"]) for row in rows})

    user_map = {user.id: user for user in User.objects.filter(id__in=user_ids).prefetch_related("groups")}
    lead_map = {lead.id: lead for lead in Lead.objects.filter(id__in=lead_ids).only("id", "assigned_to_id", "assigned_team_id")}
    mobile_map = dict(AgentProfile.objects.filter(user_id__in=user_ids).values_list("user_id", "mobile"))

    stale_ids: list[int] = []
    for row in rows:
        n_id = int(row["id"])
        n_user_id = int(row["user_id"])
        n_lead_id = int(row["reference_id"])
        user = user_map.get(n_user_id)
        lead = lead_map.get(n_lead_id)
        has_mobile = bool(str(mobile_map.get(n_user_id, "") or "").strip())
        if not lead:
            stale_ids.append(n_id)
            continue
        can_call = _can_user_place_call_for_lead_snapshot(
            user=user,
            lead_assigned_to_id=lead.assigned_to_id,
            lead_assigned_team_id=lead.assigned_team_id,
            has_mobile=has_mobile,
        )
        if not can_call:
            stale_ids.append(n_id)

    if not stale_ids:
        return 0
    return Notification.objects.filter(id__in=stale_ids, is_cleared=False).update(is_cleared=True)


def create_failed_ftd_notification(user_id: int, lead_id: int, amount, failed_date, call_source: str = "") -> Notification:
    from apps.leads.models import FailedFTD
    from django.utils import timezone

    # Only create FTD notifications when a FailedFTD record actually exists for this lead+agent.
    if not FailedFTD.objects.filter(lead_id=lead_id, agent_id=user_id).exists():
        return Notification.objects.filter(
            user_id=user_id, type="lead", action="call", reference_id=lead_id
        ).first()

    lead_context = _lead_context(lead_id)
    date_str = timezone.localtime(failed_date).strftime("%Y-%m-%d %H:%M:%S")
    message = f"FTD failed for amount: {amount:.2f} on {date_str}"

    failed_ftd_extra = {"call_source": call_source} if call_source else {}

    with transaction.atomic():
        existing = Notification.objects.filter(
            user_id=user_id,
            type="lead",
            action="call",
            reference_id=lead_id,
        ).values("extra_data").first()

        if existing:
            merged_extra = {**existing["extra_data"], **failed_ftd_extra}
            notification, created = Notification.objects.update_or_create(
                user_id=user_id,
                type="lead",
                action="call",
                reference_id=lead_id,
                defaults={
                    "title": "FTD Payment Failed",
                    "message": message,
                    "is_cleared": False,
                    "extra_data": merged_extra,
                },
            )
        else:
            notification = Notification.objects.create(
                user_id=user_id,
                type="lead",
                action="call",
                reference_id=lead_id,
                title="FTD Payment Failed",
                message=message,
                is_cleared=False,
                extra_data=failed_ftd_extra,
            )

    notify_group(
        group_name=_agent_group_name(user_id),
        payload={
            "type": "notify",
            "event": "lead_call_required",
            "lead_id": lead_id,
            "title": notification.title,
            "message": notification.message,
            "action": "call",
            "lead_context": lead_context,
        },
    )
    return notification


def create_customer_login_notification(
    user_id: int, lead_id: int, login_date, call_source: str = "customer_login"
) -> Notification | None:
    from datetime import timedelta
    from apps.leads.models import CustomerLogin, Lead
    from django.db.models import Q
    from django.utils import timezone

    lead = Lead.objects.filter(id=lead_id).first()
    if not lead or lead.assigned_to_id != user_id:
        return None

    if not CustomerLogin.objects.filter(lead_id=lead_id, agent_id=user_id).exists():
        return None

    # Do not create notification if FTD is already completed
    if (lead.ftd_amount is not None and lead.ftd_amount > 0) or lead.ftd_date is not None:
        return None

    now = timezone.now()
    six_hours_ago = now - timedelta(hours=6)

    # 6 hour gap before 2nd notification for the same lead login
    recent_notif = (
        Notification.objects.filter(
            user_id=user_id,
            type="lead",
            action="call",
            reference_id=lead_id,
            extra_data__call_source=call_source,
        )
        .filter(
            Q(created_at__gte=six_hours_ago)
            | Q(extra_data__notified_at__gte=six_hours_ago.isoformat())
        )
        .exists()
    )
    if recent_notif:
        return None

    lead_context = _lead_context(lead_id)
    date_str = timezone.localtime(login_date).strftime("%Y-%m-%d %I:%M %p")
    message = f"Customer logged in on {date_str}"
    customer_login_extra = {
        "call_source": call_source,
        "notified_at": now.isoformat(),
    }

    with transaction.atomic():
        existing = (
            Notification.objects.filter(
                user_id=user_id,
                type="lead",
                action="call",
                reference_id=lead_id,
                is_cleared=False,
            )
            .values("extra_data")
            .first()
        )

        if existing:
            merged_extra = {**existing["extra_data"], **customer_login_extra}
            notification, _ = Notification.objects.update_or_create(
                user_id=user_id,
                type="lead",
                action="call",
                reference_id=lead_id,
                defaults={
                    "title": "Customer Logged In",
                    "message": message,
                    "is_cleared": False,
                    "extra_data": merged_extra,
                },
            )
        else:
            notification = Notification.objects.create(
                user_id=user_id,
                type="lead",
                action="call",
                reference_id=lead_id,
                title="Customer Logged In",
                message=message,
                is_cleared=False,
                extra_data=customer_login_extra,
            )

    notify_group(
        group_name=_agent_group_name(user_id),
        payload={
            "type": "notify",
            "event": "lead_call_required",
            "lead_id": lead_id,
            "title": notification.title,
            "message": notification.message,
            "action": "call",
            "lead_context": lead_context,
        },
    )
    return notification


def clear_customer_login_notification(*, lead_id: int, user_id: int | None = None) -> int:
    qs = Notification.objects.filter(
        reference_id=lead_id,
        type="lead",
        action="call",
        extra_data__call_source="customer_login",
        is_cleared=False,
    )
    if user_id is not None:
        qs = qs.filter(user_id=user_id)
    updated = qs.update(is_cleared=True)
    if updated and user_id is not None:
        notify_group(
            group_name=_agent_group_name(user_id),
            payload={
                "type": "notify",
                "event": "lead_call_cleared",
                "lead_id": lead_id,
                "action": "call",
            },
        )
    return updated


def create_account_opened_notification(
    *,
    user_id: int,
    lead_id: int,
    account_id: str,
    account_open_date: Any = None,
) -> Notification | None:
    from datetime import datetime
    from apps.leads.constants import LeadStage
    from apps.leads.models import Lead
    from django.utils import timezone

    lead = Lead.objects.filter(id=lead_id).first()
    if not lead or lead.assigned_to_id != user_id:
        return None

    # Do not create notification if FTD is already completed
    if (lead.ftd_amount is not None and lead.ftd_amount > 0) or lead.ftd_date is not None or lead.stage == LeadStage.STOP:
        return None

    lead_context = _lead_context(lead_id)
    if account_open_date:
        if isinstance(account_open_date, datetime):
            date_str = timezone.localtime(account_open_date).strftime("%Y-%m-%d %H:%M:%S")
            iso_date = account_open_date.isoformat()
        else:
            date_str = str(account_open_date)
            iso_date = str(account_open_date)
    else:
        date_str = "-"
        iso_date = ""

    message = f"Account {account_id} opened on {date_str}"
    extra_data = {
        "account_id": str(account_id or ""),
        "account_open_date": iso_date,
        "is_blocking": False,
        "call_source": "account_opened",
    }

    with transaction.atomic():
        notification, _ = Notification.objects.update_or_create(
            user_id=user_id,
            type="lead",
            action="info",
            reference_id=lead_id,
            defaults={
                "title": "Account Opened",
                "message": message,
                "is_cleared": False,
                "extra_data": extra_data,
            },
        )

    notify_group(
        group_name=_agent_group_name(user_id),
        payload={
            "type": "notify",
            "event": "lead_account_opened",
            "lead_id": lead_id,
            "title": notification.title,
            "message": notification.message,
            "action": "info",
            "lead_context": lead_context,
            "extra_data": extra_data,
        },
    )
    return notification


def create_call_audit_review_notification(*, lead_call, auditor_user, comment_text: str = "") -> list[Notification]:
    """
    Triggers review notifications for the call agent's Team Leaders and Managers when an Auditor comments on a call.
    """
    agent = lead_call.agent or (lead_call.lead.assigned_to if lead_call.lead else None)
    if not agent:
        return []

    # Find agent's team and its team leaders & managers
    team = getattr(getattr(agent, "agent_profile", None), "team", None)
    if not team and lead_call.lead:
        team = lead_call.lead.assigned_team

    if not team:
        return []

    reviewer_users = set(team.team_leaders.filter(is_active=True)) | set(team.managers.filter(is_active=True))
    # Do not notify the auditor if they happen to be in the team
    reviewer_users.discard(auditor_user)

    notifications = []
    auditor_name = getattr(auditor_user, "name", None) or auditor_user.email
    lead_id = lead_call.lead_id or 0
    title = "Call Audit Feedback Review"
    message = f"Auditor {auditor_name} added a comment on Call #{lead_call.id} (Lead #{lead_id})."

    extra_data = {
        "call_id": lead_call.id,
        "lead_id": lead_id,
        "auditor_id": auditor_user.id,
        "auditor_name": auditor_name,
        "comment": comment_text,
    }

    for reviewer in reviewer_users:
        with transaction.atomic():
            notification, _created = Notification.objects.update_or_create(
                user_id=reviewer.id,
                type="lead_call",
                action="audit_review",
                reference_id=lead_call.id,
                defaults={
                    "title": title,
                    "message": message,
                    "is_cleared": False,
                    "extra_data": extra_data,
                },
            )
            notifications.append(notification)

        notify_group(
            group_name=_agent_group_name(reviewer.id),
            payload={
                "type": "notify",
                "event": "lead_call_audit_review",
                "call_id": lead_call.id,
                "lead_id": lead_id,
                "title": title,
                "message": message,
                "action": "audit_review",
                "extra_data": extra_data,
            },
        )

    return notifications


