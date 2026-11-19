from __future__ import annotations

from datetime import timedelta
import logging

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone

from apps.main.models import AgentProfile
from apps.leads.models import AssignmentRule, Lead, LeadAssignment, LeadCall, LeadReminder
from apps.notifications.models import Notification
from apps.notifications.services.notification_service import create_lead_call_notification

User = get_user_model()
logger = logging.getLogger(__name__)


def _is_attempted(*, lead_id: int, agent_id: int) -> bool:
    return LeadCall.objects.filter(
        lead_id=lead_id,
        agent_id=agent_id,
    ).exists()


def resolve_rule_for_lead_and_agent(*, lead: Lead, agent_user_id: int, create_manual_trace_rule: bool = True):
    if not lead.source_id or not agent_user_id:
        return None
    agent_profile = AgentProfile.objects.filter(user_id=agent_user_id).only("grade").first()
    if not agent_profile:
        return None

    matched = (
        AssignmentRule.objects.filter(is_active=True, sources__id=lead.source_id)
        .filter(Q(grade=agent_profile.grade) | Q(fallback_grade=agent_profile.grade))
        .order_by("-use_for_new_leads", "priority", "id")
        .first()
    )
    if matched or not create_manual_trace_rule:
        return matched

    manual_rule = AssignmentRule.objects.create(
        grade=agent_profile.grade,
        use_for_new_leads=False,
        rollover_after_days=None,
        use_language_filter=True,
        language_fallback_to_any=False,
        use_online_filter=True,
        online_fallback_to_offline=False,
        is_active=False,
        dynamic_filters={"manual_trace_rule": True},
    )
    manual_rule.sources.add(lead.source_id)
    return manual_rule


@transaction.atomic
def reconcile_notifications_for_lead(*, lead_id: int) -> dict[str, int]:
    active_assignment = (
        LeadAssignment.objects.select_for_update()
        .filter(lead_id=lead_id, is_active=True)
        .order_by("-assigned_at", "-id")
        .first()
    )
    active_agent_id = active_assignment.agent_id if active_assignment else None
    is_attempted = bool(
        active_agent_id and _is_attempted(lead_id=lead_id, agent_id=active_agent_id)
    )
    reason = "no_active_assignment"
    if active_agent_id and not is_attempted:
        reason = "active_unattempted"
    elif active_agent_id and is_attempted:
        reason = "active_attempted"

    # Consistency reconciliation is for assignment/call workload only.
    # Reminder and info notifications are user-managed and must not be auto-cleared here.
    stale_qs = Notification.objects.select_for_update().filter(reference_id=lead_id, is_cleared=False).exclude(type="reminder").exclude(action="info")
    if active_agent_id and not is_attempted:
        stale_qs = stale_qs.exclude(user_id=active_agent_id)
    cleared = stale_qs.update(is_cleared=True)

    call_created = 0
    if active_agent_id and not is_attempted:
        create_lead_call_notification(user_id=active_agent_id, lead_id=lead_id)
        call_created = 1
    else:
        Notification.objects.filter(
            reference_id=lead_id,
            is_cleared=False,
        ).exclude(type="reminder").exclude(action="info").update(is_cleared=True)
        if not active_agent_id:
            LeadReminder.objects.filter(
                lead_id=lead_id,
                is_triggered=False,
                is_completed=False,
            ).delete()
    logger.info(
        "ASSIGNMENT_CONSISTENCY_RECONCILE lead_id=%s active_agent_id=%s attempted=%s reason=%s cleared=%s call_created=%s",
        lead_id,
        active_agent_id,
        is_attempted,
        reason,
        int(cleared),
        call_created,
    )

    return {"cleared": int(cleared), "call_created": call_created}


@transaction.atomic
def cleanup_notification_consistency(*, batch_size: int = 1000) -> dict[str, int]:
    pending_ids = list(
        Notification.objects.filter(is_cleared=False)
        .order_by("id")
        .values_list("reference_id", flat=True)[:batch_size]
    )
    lead_ids = {int(v) for v in pending_ids if v is not None}
    lead_ids.update(
        LeadAssignment.objects.filter(is_active=True)
        .order_by("-assigned_at")
        .values_list("lead_id", flat=True)[:batch_size]
    )

    cleared = 0
    call_created = 0
    for lead_id in lead_ids:
        result = reconcile_notifications_for_lead(lead_id=int(lead_id))
        cleared += int(result["cleared"])
        call_created += int(result["call_created"])

    duplicates = (
        Notification.objects.filter(is_cleared=False)
        .values("user_id", "type", "action", "reference_id")
        .annotate(cnt=Count("id"))
        .filter(cnt__gt=1)
    )
    deduped = 0
    for row in duplicates:
        dup_qs = Notification.objects.filter(
            user_id=row["user_id"],
            type=row["type"],
            action=row["action"],
            reference_id=row["reference_id"],
            is_cleared=False,
        ).order_by("id")
        keep = dup_qs.first()
        if keep:
            deduped += dup_qs.exclude(id=keep.id).update(is_cleared=True)

    logger.info(
        "ASSIGNMENT_CONSISTENCY_CLEANUP batch_size=%s checked_leads=%s cleared_stale=%s created_call_notifications=%s deduped=%s",
        batch_size,
        len(lead_ids),
        int(cleared),
        int(call_created),
        int(deduped),
    )
    return {
        "checked_leads": len(lead_ids),
        "cleared_stale": int(cleared),
        "created_call_notifications": int(call_created),
        "deduped": int(deduped),
    }


@transaction.atomic
def backfill_missing_assignment_rules(*, batch_size: int = 1000) -> int:
    assignments = (
        LeadAssignment.objects.select_related("lead")
        .filter(rule_id__isnull=True)
        .order_by("id")[:batch_size]
    )
    updated = 0
    for assignment in assignments:
        rule = resolve_rule_for_lead_and_agent(
            lead=assignment.lead,
            agent_user_id=assignment.agent_id,
            create_manual_trace_rule=True,
        )
        if not rule:
            continue
        assignment.rule = rule
        assignment.save(update_fields=["rule"])
        updated += 1
    return updated


def assignment_notification_audit_queries() -> dict[str, object]:
    active_pair = LeadAssignment.objects.filter(
        is_active=True,
        lead_id=OuterRef("reference_id"),
        agent_id=OuterRef("user_id"),
    )
    orphan_notifications = Notification.objects.filter(is_cleared=False).annotate(
        has_active_pair=Exists(active_pair)
    ).filter(has_active_pair=False)
    duplicates = (
        Notification.objects.filter(is_cleared=False)
        .values("user_id", "reference_id", "type", "action")
        .annotate(cnt=Count("id"))
        .filter(cnt__gt=1)
    )
    stale_pending = Notification.objects.filter(
        is_cleared=False,
        created_at__lt=timezone.now() - timedelta(days=7),
    )
    missing_rule = LeadAssignment.objects.filter(rule_id__isnull=True)
    return {
        "orphan_notifications_qs": orphan_notifications,
        "duplicate_pending_qs": duplicates,
        "stale_pending_qs": stale_pending,
        "missing_rule_qs": missing_rule,
    }
