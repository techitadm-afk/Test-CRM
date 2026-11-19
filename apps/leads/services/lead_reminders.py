from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.leads.constants import LeadActivityType
from apps.leads.models import Lead, LeadActivity, LeadAssignment, LeadReminder
from apps.main.services.permissions import is_other_role
from apps.notifications.services.notification_service import create_lead_reminder_due_notification


def _get_allowed_reminder_days(*, lead: Lead, actor) -> tuple[int, LeadAssignment | None]:
    """Returns max days ahead a reminder can be set for this lead/actor.

    Managers/TLs/Superadmins/Other Roles: always MAX_REMINDER_DAYS regardless of assignment.
    Agents: capped by min(AssignmentRule.rollover_after_days, MAX_REMINDER_DAYS) - elapsed.
    Returns (allowed_days, assignment) — assignment may be None.
    """
    from django.conf import settings
    max_days = getattr(settings, 'MAX_REMINDER_DAYS', 15)

    # Managers/TLs/Superadmins/Other Roles get full window
    if actor.is_superuser or is_other_role(actor) or _actor_is_manager_or_team_leader(actor):
        return max_days, None

    assignment = (
        LeadAssignment.objects
        .filter(lead=lead, agent=actor, is_active=True)
        .select_related('rule')
        .first()
    )
    if not assignment:
        if lead.assigned_to_id == actor.id:
            return max_days, None
        return 0, None

    elapsed = (timezone.now() - assignment.assigned_at).days
    rollover_days = getattr(assignment.rule, 'rollover_after_days', None) or 0

    if rollover_days > 0:
        cap = min(rollover_days, max_days)
    else:
        cap = max_days

    return max(cap - elapsed, 0), assignment


def _actor_is_manager_or_team_leader(actor) -> bool:
    """Check if actor is a manager or team leader via Django groups."""
    return actor.groups.filter(name__in=["Manager", "Team Leader"]).exists()


def _schedule_reminder_task(reminder_id: int, remind_at):
    from apps.leads.tasks import trigger_lead_reminder_task

    if hasattr(trigger_lead_reminder_task, "apply_async"):
        trigger_lead_reminder_task.apply_async(args=[int(reminder_id)], eta=remind_at)
    return


@transaction.atomic
def create_lead_reminder(*, lead: Lead, actor, remind_at, note: str = "") -> LeadReminder:
    now = timezone.now()
    if remind_at <= now:
        raise ValueError("Reminder time must be in the future.")

    allowed_days, assignment = _get_allowed_reminder_days(lead=lead, actor=actor)
    if allowed_days <= 0:
        raise ValueError("No reminder window available for this lead.")
    max_remind_at = now + timedelta(days=allowed_days)
    if remind_at > max_remind_at:
        elapsed = (now - assignment.assigned_at).days if assignment else 0
        raise ValueError(
            f"Reminder cannot be set more than {allowed_days} days ahead "
            f"(assignment has been active for {elapsed} days)."
        )

    reminder = LeadReminder.objects.create(
        lead=lead,
        created_by=actor,
        remind_at=remind_at,
        note=str(note or "").strip(),
        is_triggered=False,
        is_completed=False,
    )
    transaction.on_commit(lambda reminder_id=reminder.id, eta=remind_at: _schedule_reminder_task(reminder_id, eta))
    return reminder


def list_lead_reminders(*, lead: Lead, actor) -> dict[str, list[dict[str, Any]]]:
    reminders = (
        LeadReminder.objects.filter(lead_id=lead.id, created_by_id=actor.id)
        .order_by("-remind_at", "-id")
    )
    now = timezone.now()
    upcoming: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []
    for item in reminders:
        row = {
            "id": item.id,
            "remind_at": timezone.localtime(item.remind_at).strftime("%Y-%m-%d %H:%M:%S"),
            "note": item.note or "",
            "is_triggered": bool(item.is_triggered),
            "is_completed": bool(item.is_completed),
            "triggered_at": timezone.localtime(item.triggered_at).strftime("%Y-%m-%d %H:%M:%S")
            if item.triggered_at
            else "-",
            "completed_at": timezone.localtime(item.completed_at).strftime("%Y-%m-%d %H:%M:%S")
            if item.completed_at
            else "-",
        }
        if (not item.is_triggered) and (not item.is_completed) and item.remind_at > now:
            row["can_delete"] = True
            upcoming.append(row)
        else:
            row["can_delete"] = False
            history.append(row)
    return {"upcoming": upcoming, "history": history}


@transaction.atomic
def delete_future_reminder(*, reminder: LeadReminder, actor) -> None:
    now = timezone.now()
    if reminder.created_by_id != actor.id:
        raise PermissionError("You can delete only your reminders.")
    if reminder.is_triggered:
        raise ValueError("Triggered reminder cannot be deleted.")
    if reminder.is_completed:
        raise ValueError("Completed reminder cannot be deleted.")
    if reminder.remind_at <= now:
        raise ValueError("Only future reminders can be deleted.")
    reminder.delete()


@transaction.atomic
def trigger_lead_reminder_due(*, reminder_id: int) -> bool:
    reminder = (
        LeadReminder.objects.select_for_update()
        .select_related("lead", "created_by")
        .filter(id=reminder_id)
        .first()
    )
    if not reminder:
        return False
    if reminder.is_triggered or reminder.is_completed:
        return False

    now = timezone.now()
    reminder.is_triggered = True
    reminder.triggered_at = now
    reminder.save(update_fields=["is_triggered", "triggered_at", "updated_at"])

    LeadActivity.objects.create(
        lead=reminder.lead,
        type=LeadActivityType.REMINDER_DUE,
        metadata={
            "event": "reminder_due",
            "reminder_id": reminder.id,
            "note": reminder.note or "",
            "remind_at": reminder.remind_at.isoformat(),
        },
        created_by=reminder.created_by,
    )
    transaction.on_commit(
        lambda user_id=reminder.created_by_id, lead=reminder.lead, note=reminder.note: create_lead_reminder_due_notification(
            user_id=user_id,
            lead=lead,
            note=note,
        )
    )
    return True


@transaction.atomic
def complete_active_reminders_for_user(*, lead: Lead, actor) -> int:
    now = timezone.now()
    return LeadReminder.objects.filter(
        lead_id=lead.id,
        created_by_id=actor.id,
        is_completed=False,
        is_triggered=True,
    ).update(
        is_completed=True,
        completed_at=now,
        updated_at=now,
    )
