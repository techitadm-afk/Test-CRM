from __future__ import annotations

import logging
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, Q
from django.utils import timezone

from apps.main.models import AgentProfile, AgentSource, Grade
from apps.leads.constants import LeadActivityType, LeadStage, LeadStatus
from apps.leads.models import AssignmentRule, BulkLeadAction, BulkLeadActionItem, Lead, LeadActivity, LeadAssignment, LeadCall, LeadReminder
from apps.leads.services.assignment_consistency import reconcile_notifications_for_lead
from apps.notifications.services.notification_service import (
    clear_all_notifications_for_lead,
    create_lead_call_notification,
    has_pending_notifications,
)

User = get_user_model()

SOURCE_BUCKET_REFERRAL = {"referral"}
PER_RULE_CANDIDATE_LIMIT = 500


def _is_attempted(*, lead_id: int, agent_id: int) -> bool:
    return LeadCall.objects.filter(lead_id=lead_id, agent_id=agent_id).exists()


def _agent_grade_code(agent: AgentProfile) -> str:
    return agent.grade.code if hasattr(agent.grade, "code") else agent.grade


def _get_agent_claimed_count_today(agent_id: int) -> int:
    """Count today's claimed leads for capacity.

    Claimed means call_connected=True on leads that were assigned to the same
    agent today. Follow-up calls on older assignments are excluded.
    """
    today = timezone.localdate()
    tz = timezone.get_current_timezone()
    day_start = timezone.make_aware(timezone.datetime.combine(today, timezone.datetime.min.time()), timezone=tz)
    day_end = day_start + timedelta(days=1)

    mismatch_exists = Exists(
        LeadAssignment.objects.filter(
            lead_id=OuterRef("lead_id"),
            agent_id=agent_id,
            assigned_at__gte=day_start,
            assigned_at__lt=day_end,
            deactivation_reason="language_mismatch",
        )
    )

    return (
        LeadCall.objects.filter(
            agent_id=agent_id,
            call_connected=True,
            is_outgoing=True,
            placed_at__gte=day_start,
            placed_at__lt=day_end,
            lead__assignments__agent_id=agent_id,
            lead__assignments__assigned_at__gte=day_start,
            lead__assignments__assigned_at__lt=day_end,
        )
        .annotate(is_mismatch=mismatch_exists)
        .filter(is_mismatch=False)
        .values("lead_id")
        .distinct()
        .count()
    )


def _is_agent_at_capacity(agent: AgentProfile) -> bool:
    """Check if a specific agent has reached their grade's daily claimed lead limit."""
    max_active = agent.grade.max_active_leads
    if max_active == 0:
        return False
    claimed = _get_agent_claimed_count_today(agent.user_id)
    return claimed >= max_active


def _rule_matches_agent(*, rule: AssignmentRule, agent_grade: str) -> bool:
    grade = rule.grade.code if hasattr(rule.grade, "code") else rule.grade_id
    fallback_grade = rule.fallback_grade.code if rule.fallback_grade else rule.fallback_grade_id
    return agent_grade in {grade, fallback_grade}


def _rule_allows_language(*, rule: AssignmentRule, lead: Lead, language_ids: set[int]) -> bool:
    if not rule.use_language_filter:
        return True
    if lead.language_id is None:
        return True
    return lead.language_id in language_ids


def _rule_total_minutes_for_lead(*, lead_id: int, rule_id: int, now) -> float:
    total = 0.0
    rows = LeadAssignment.objects.filter(lead_id=lead_id, rule_id=rule_id).values("assigned_at", "unassigned_at")
    for row in rows:
        end_at = row["unassigned_at"] or now
        total += max((end_at - row["assigned_at"]).total_seconds() / 60, 0)
    return total


def _threshold_minutes_for_rule(rule: AssignmentRule) -> int | None:
    if rule.rollover_after_days is None:
        return None
    return max(int(rule.rollover_after_days), 1) * 24 * 60


def _mark_unassignable_from_rule(*, lead: Lead, assignment: LeadAssignment, now, elapsed_minutes: float) -> None:
    LeadAssignment.objects.filter(lead=lead, is_active=True).update(is_active=False, unassigned_at=now)
    lead.is_assignable = False
    lead.assigned_to = None
    lead.assigned_team = None
    lead.save(update_fields=["is_assignable", "assigned_to", "assigned_team", "updated_at"])
    clear_agent_lead_workload(lead_id=lead.id, agent_id=assignment.agent_id)
    reconcile_notifications_for_lead(lead_id=lead.id)
    LeadActivity.objects.create(
        lead=lead,
        type=LeadActivityType.SYSTEM_EVENT,
        metadata={
            "event": "rollover_unassignable",
            "from_agent_id": assignment.agent_id,
            "rule_id": assignment.rule_id,
            "elapsed_minutes": int(elapsed_minutes),
            "source": "notification_assignment",
        },
        created_by=None,
    )


def _next_rule_for_elapsed_assignment(*, lead: Lead, latest_assignment: LeadAssignment, now) -> AssignmentRule | None:
    rule = latest_assignment.rule
    if rule is None:
        return None

    threshold_minutes = _threshold_minutes_for_rule(rule)
    if threshold_minutes is None:
        return rule

    elapsed_minutes = _rule_total_minutes_for_lead(lead_id=lead.id, rule_id=rule.id, now=now)
    if elapsed_minutes < threshold_minutes:
        return rule

    if rule.rollover_make_unassignable:
        _mark_unassignable_from_rule(
            lead=lead,
            assignment=latest_assignment,
            now=now,
            elapsed_minutes=elapsed_minutes,
        )
        return None

    if not rule.rollover_grade_id:
        return rule

    return (
        AssignmentRule.objects.filter(
            is_active=True,
            grade_id=rule.rollover_grade_id,
            sources__id=lead.source_id,
        )
        .order_by("-use_for_new_leads", "priority", "id")
        .first()
    )


def _find_existing_lead_for_agent(*, agent: AgentProfile, language_ids: set[int], now) -> tuple[Lead, AssignmentRule] | None:
    agent_grade = _agent_grade_code(agent)
    rules = list(
        AssignmentRule.objects
        .filter(is_active=True)
        .filter(Q(grade_id=agent.grade_id) | Q(fallback_grade_id=agent.grade_id))
        .prefetch_related("sources")
        .order_by("-use_for_new_leads", "priority", "id")
    )
    if not rules:
        return None
    for rule in rules:
        source_ids = list(rule.sources.values_list("id", flat=True))
        if not source_ids:
            continue
        is_account_opened_unassigned = Q(
            account_open_date__isnull=False,
            stage=LeadStage.PROGRESS,
        ) & ~Q(ark_account_id="")
        is_lang_mismatch_reset = Exists(
            LeadAssignment.objects.filter(
                lead_id=OuterRef("pk"),
                deactivation_reason="language_mismatch",
            )
        )
        qs = (
            Lead.objects.select_for_update(skip_locked=True)
            .filter(is_assignable=True, assigned_to__isnull=True)
            .exclude(stage=LeadStage.STOP)
            .filter(source_id__in=source_ids)
            .filter(Q(required_grade__isnull=True) | Q(required_grade_id=agent.grade_id))
            .filter(Exists(LeadAssignment.objects.filter(lead_id=OuterRef("pk"))))
            .exclude(is_account_opened_unassigned)
            .exclude(is_lang_mismatch_reset)
        )
        if rule.use_language_filter:
            if language_ids:
                qs = qs.filter(Q(language__isnull=True) | Q(language_id__in=language_ids))
            else:
                qs = qs.filter(language__isnull=True)
        candidates = list(qs.order_by("created_at", "id")[:PER_RULE_CANDIDATE_LIMIT])
        if not candidates:
            continue
        for lead in candidates:
            if lead.required_grade_id and lead.required_grade_id != agent.grade_id:
                continue
            latest_assignment = (
                LeadAssignment.objects.filter(lead_id=lead.id)
                .select_related("rule", "rule__grade", "rule__fallback_grade", "rule__rollover_grade")
                .order_by("-assigned_at", "-id")
                .first()
            )
            if latest_assignment is None:
                continue
            effective_rule = _next_rule_for_elapsed_assignment(
                lead=lead, latest_assignment=latest_assignment, now=now,
            )
            if effective_rule is None:
                continue
            if not _rule_matches_agent(rule=effective_rule, agent_grade=agent_grade):
                continue
            if not effective_rule.sources.filter(id=lead.source_id).exists():
                continue
            if not _rule_allows_language(rule=effective_rule, lead=lead, language_ids=language_ids):
                continue
            return lead, effective_rule
    return None


@transaction.atomic
def _clear_notifications_and_future_reminders(*, lead_id: int, agent_id: int) -> None:
    clear_all_notifications_for_lead(user_id=agent_id, lead_id=lead_id)
    LeadReminder.objects.filter(
        lead_id=lead_id,
        created_by_id=agent_id,
        is_triggered=False,
        is_completed=False,
    ).delete()


def clear_agent_lead_workload(*, lead_id: int, agent_id: int) -> None:
    _clear_notifications_and_future_reminders(lead_id=lead_id, agent_id=agent_id)


def _deactivate_active_assignments(*, lead_id: int, now=None) -> None:
    now = now or timezone.now()
    LeadAssignment.objects.filter(lead_id=lead_id, is_active=True).update(is_active=False, unassigned_at=now)


def _create_assignment(*, lead: Lead, rule: AssignmentRule, agent: AgentProfile, now) -> Lead:
    _deactivate_active_assignments(lead_id=lead.id, now=now)
    LeadAssignment.objects.create(
        lead=lead,
        rule=rule,
        agent_id=agent.user_id,
        is_active=True,
        visible_from=now,
    )
    lead.assigned_to_id = agent.user_id
    lead.assigned_team = agent.team
    lead.required_grade = None
    lead.save(update_fields=["assigned_to", "assigned_team", "required_grade", "updated_at"])
    create_lead_call_notification(user_id=agent.user_id, lead_id=lead.id)
    reconcile_notifications_for_lead(lead_id=lead.id)
    LeadActivity.objects.create(
        lead=lead,
        type=LeadActivityType.ASSIGNMENT,
        metadata={"agent_id": agent.user_id, "source": "notification_assignment", "rule_id": rule.id},
        created_by=None,
    )
    return lead


@transaction.atomic
def release_lead_from_agent(*, lead_id: int, agent_id: int, reason: str) -> bool:
    lead = Lead.objects.select_for_update().filter(id=lead_id).first()
    if not lead:
        return False
    if lead.assigned_to_id != agent_id:
        return False

    _deactivate_active_assignments(lead_id=lead.id)
    lead.assigned_to = None
    lead.assigned_team = None
    lead.save(update_fields=["assigned_to", "assigned_team", "updated_at"])
    _clear_notifications_and_future_reminders(lead_id=lead.id, agent_id=agent_id)
    reconcile_notifications_for_lead(lead_id=lead.id)
    LeadActivity.objects.create(
        lead=lead,
        type=LeadActivityType.SYSTEM_EVENT,
        metadata={"event": "unassigned", "trigger": reason, "agent_id": agent_id},
        created_by=None,
    )
    return True


def _pick_unassigned_lead_for_agent(*, agent: AgentProfile, language_ids: set[int]) -> tuple[Lead, AssignmentRule] | None:
    rules = (
        AssignmentRule.objects.filter(is_active=True, use_for_new_leads=True)
        .filter(Q(grade=agent.grade) | Q(fallback_grade=agent.grade))
        .prefetch_related("sources")
        .order_by("priority", "id")
    )
    for rule in rules:
        source_ids = list(rule.sources.values_list("id", flat=True))
        if not source_ids:
            continue
        has_connected_call = Exists(
            LeadCall.objects.filter(lead_id=OuterRef("pk"), call_connected=True)
        )
        is_lang_mismatch_reset = Exists(
            LeadAssignment.objects.filter(
                lead_id=OuterRef("pk"),
                deactivation_reason="language_mismatch",
            )
        )
        has_prior_assignment = Exists(
            LeadAssignment.objects.filter(lead_id=OuterRef("pk"))
        )
        is_account_opened_unassigned = Q(
            account_open_date__isnull=False,
            stage=LeadStage.PROGRESS,
        ) & ~Q(ark_account_id="")
        mode_qs = (
            Lead.objects.select_for_update(skip_locked=True)
            .filter(
                is_assignable=True,
                assigned_to__isnull=True,
                source_id__in=source_ids,
                required_grade__isnull=True,
            )
            .exclude(stage=LeadStage.STOP)
            .filter(
                (Q(~has_prior_assignment) & Q(~has_connected_call))
                | Q(is_lang_mismatch_reset)
                | is_account_opened_unassigned
            )
        )
        if rule.use_language_filter:
            if language_ids:
                mode_qs = mode_qs.filter(Q(language__isnull=True) | Q(language_id__in=language_ids))
            else:
                mode_qs = mode_qs.filter(language__isnull=True)
        candidate = mode_qs.order_by("-created_at", "-id").first()
        if candidate is not None:
            return candidate, rule
    return None


# Assignment precedence:
# 1. Fresh unassigned leads (use_for_new_leads=True)
# 2. Rolled-Over Leads (rollover_grade for aged assignments)
@transaction.atomic
def attempt_assign_lead_to_agent(*, agent_id: int) -> Lead | None:
    agent = (
        AgentProfile.objects.select_related("user", "team", "grade")
        .prefetch_related("languages")
        .filter(user_id=agent_id, user__is_active=True, user__groups__name="Agent", user__last_login__isnull=False, is_online=True)
        .first()
    )
    if not agent:
        return None

    if has_pending_notifications(user_id=agent_id):
        return None

    if not agent.is_accepting_leads:
        return None

    if _is_agent_at_capacity(agent):
        return None

    has_active_call = LeadCall.objects.filter(
        agent_id=agent_id,
        ended_at__isnull=True,
        placed_at__gte=timezone.now() - timedelta(minutes=30),
    ).exists()
    if has_active_call:
        return None

    language_ids = set(agent.languages.values_list("id", flat=True))
    now = timezone.now()

    # --- TIER 1: Rolled-Over / Released Leads (rollover_grade for aged leads or backlog) ---
    existing_pick = _find_existing_lead_for_agent(agent=agent, language_ids=language_ids, now=now)
    if existing_pick is not None:
        lead, matched_rule = existing_pick
        return _create_assignment(lead=lead, rule=matched_rule, agent=agent, now=now)

    # --- TIER 2: Fresh New Leads (grade or fallback_grade with use_for_new_leads=True) ---
    tier1_pick = _pick_unassigned_lead_for_agent(agent=agent, language_ids=language_ids)
    if tier1_pick is not None:
        lead, matched_rule = tier1_pick
        return _create_assignment(lead=lead, rule=matched_rule, agent=agent, now=now)

    return None


def process_agent_online(*, agent_id: int) -> None:
    attempt_assign_lead_to_agent(agent_id=agent_id)


@transaction.atomic
def process_online_agents_backlog(*, batch_size: int = 200) -> int:
    """
    One scheduler cycle:
    - consider up to `batch_size` online agents
    - assign at most one lead per free agent
    - prioritize agents with lower claimed workload first
    """
    online_agents = list(
        AgentProfile.objects.filter(
            user__is_active=True,
            user__groups__name="Agent",
            is_online=True,
            is_accepting_leads=True,
        )
        .order_by("user_id")
        .values("user_id")
    )
    if not online_agents:
        return 0

    candidate_agent_ids = [int(row["user_id"]) for row in online_agents]

    today = timezone.localdate()
    tz = timezone.get_current_timezone()
    day_start = timezone.make_aware(timezone.datetime.combine(today, timezone.datetime.min.time()), timezone=tz)
    day_end = day_start + timedelta(days=1)

    workload_rows = (
        LeadCall.objects.filter(
            agent_id__in=candidate_agent_ids,
            call_connected=True,
            placed_at__gte=day_start,
            placed_at__lt=day_end,
            lead__assignments__agent_id=F("agent_id"),
            lead__assignments__assigned_at__gte=day_start,
            lead__assignments__assigned_at__lt=day_end,
        )
        .annotate(
            is_language_mismatched=Exists(
                LeadAssignment.objects.filter(
                    lead_id=OuterRef("lead_id"),
                    agent_id=OuterRef("agent_id"),
                    assigned_at__gte=day_start,
                    assigned_at__lt=day_end,
                    deactivation_reason="language_mismatch",
                )
            )
        )
        .filter(is_language_mismatched=False)
        .values("agent_id")
        .annotate(claimed=Count("lead_id", distinct=True))
    )
    claimed_by_agent = {int(r["agent_id"]): int(r["claimed"]) for r in workload_rows}

    max_active_rows = (
        AgentProfile.objects.filter(user_id__in=candidate_agent_ids)
        .values("user_id", "grade__max_active_leads")
    )
    max_active_by_agent = {
        int(r["user_id"]): int(r["grade__max_active_leads"] or 0) for r in max_active_rows
    }

    ordered_agent_ids = sorted(candidate_agent_ids, key=lambda aid: (claimed_by_agent.get(aid, 0), aid))

    assigned_count = 0
    for agent_id in ordered_agent_ids[:batch_size]:
        if has_pending_notifications(user_id=agent_id):
            continue
        max_active = max_active_by_agent.get(agent_id, 0)
        if max_active > 0 and claimed_by_agent.get(agent_id, 0) >= max_active:
            continue
        assigned_lead = attempt_assign_lead_to_agent(agent_id=agent_id)
        if assigned_lead is not None:
            assigned_count += 1
    return assigned_count


def process_agent_offline(*, agent_id: int) -> int:
    lead_ids = list(Lead.objects.filter(assigned_to_id=agent_id).values_list("id", flat=True))
    released_count = 0
    for lead_id in lead_ids:
        if _is_attempted(lead_id=lead_id, agent_id=agent_id):
            continue
        if release_lead_from_agent(lead_id=lead_id, agent_id=agent_id, reason="agent_offline"):
            released_count += 1
    return released_count


def release_non_stop_leads_for_unavailable_user(*, user_id: int, reason: str) -> int:
    lead_ids = list(
        Lead.objects.filter(assigned_to_id=user_id)
        .exclude(stage=LeadStage.STOP)
        .values_list("id", flat=True)
    )
    released = 0
    for lead_id in lead_ids:
        if release_lead_from_agent(lead_id=lead_id, agent_id=user_id, reason=reason):
            # Mark the lead as non‑assignable after it has been released back to the pool
            Lead.objects.filter(id=lead_id).update(is_assignable=False)
            released += 1
    return released


@transaction.atomic
def apply_lifecycle_rules(*, now=None, batch_size: int = 500) -> int:
    now = now or timezone.now()
    stale_count = 0
    candidate_ids = list(
        Lead.objects.filter(is_assignable=True, assigned_to__isnull=False)
        .order_by("created_at")
        .values_list("id", flat=True)[:batch_size]
    )
    if not candidate_ids:
        return 0

    leads = Lead.objects.filter(id__in=candidate_ids).order_by("created_at", "id")
    source_name_cache: dict[int, str] = {}
    for lead in leads:
        lead = Lead.objects.select_for_update(skip_locked=True).filter(id=lead.id).first()
        if not lead:
            continue
        source_name = source_name_cache.get(int(lead.source_id or 0), "")
        if lead.source_id and not source_name:
            source_name = (
                AgentSource.objects.filter(id=lead.source_id).values_list("name", flat=True).first() or ""
            )
            source_name_cache[int(lead.source_id)] = source_name
        source_name = str(source_name).strip().lower()
        if source_name in SOURCE_BUCKET_REFERRAL:
            continue
        if lead.ftd_amount is not None:
            continue
        age_days = (now - lead.created_at) / timedelta(days=1)
        if age_days >= 14:
            previous_agent_id = lead.assigned_to_id
            lead.is_assignable = False
            lead.assigned_to = None
            lead.assigned_team = None
            lead.save(update_fields=["is_assignable", "assigned_to", "assigned_team", "updated_at"])
            _deactivate_active_assignments(lead_id=lead.id, now=now)
            if previous_agent_id:
                _clear_notifications_and_future_reminders(lead_id=lead.id, agent_id=previous_agent_id)
            reconcile_notifications_for_lead(lead_id=lead.id)
            stale_count += 1
            continue
        if age_days >= 5:
            previous_agent_id = lead.assigned_to_id
            lead.assigned_to = None
            lead.assigned_team = None
            lead.save(update_fields=["assigned_to", "assigned_team", "updated_at"])
            _deactivate_active_assignments(lead_id=lead.id, now=now)
            if previous_agent_id:
                _clear_notifications_and_future_reminders(lead_id=lead.id, agent_id=previous_agent_id)
            reconcile_notifications_for_lead(lead_id=lead.id)
    return stale_count


def _bulk_reset_single_lead(*, lead: Lead, performed_by, mode: str = "pool_to_reassign") -> dict:
    """Reset a single lead to the pool or mark as unassignable. Returns dict with lead_id, ok, error, before/after state."""
    stage_before = lead.stage
    status_before = lead.status
    assigned_to_before = lead.assigned_to
    is_assignable_before = lead.is_assignable

    result = {
        "lead_id": lead.id,
        "ok": True,
        "error": "",
        "stage_before": stage_before,
        "stage_after": lead.stage,
        "status_before": status_before,
        "status_after": lead.status,
        "assigned_to_before_id": assigned_to_before.id if assigned_to_before else None,
        "assigned_to_after_id": None,
        "is_assignable_before": is_assignable_before,
        "is_assignable_after": lead.is_assignable,
    }

    if mode == "unassignable":
        # Unassignable mode: set is_assignable=False, clear assignment, no stage/status change
        lead.is_assignable = False
        lead.assigned_to = None
        lead.assigned_team = None
        lead.save(update_fields=["is_assignable", "assigned_to", "assigned_team", "updated_at"])
        result["is_assignable_after"] = False
        result["assigned_to_after_id"] = None

        # Create LeadActivity for audit
        LeadActivity.objects.create(
            lead=lead,
            type=LeadActivityType.SYSTEM_EVENT,
            metadata={"event": "bulk_mark_unassignable", "mode": "unassignable", "bulk_action": True},
            created_by=performed_by,
        )
    elif lead.stage == LeadStage.STOP:
        # FTD leads: clear assignment, preserve stage/status
        lead.assigned_to = None
        lead.assigned_team = None
        lead.save(update_fields=["assigned_to", "assigned_team", "updated_at"])
        # FTD leads already have is_assignable=False typically
        result["assigned_to_after_id"] = None
    else:
        # Pool to reassign: reset to assignable state
        lead.is_assignable = True
        if lead.ark_account_id:
            lead.stage = LeadStage.PROGRESS
        else:
            lead.stage = LeadStage.START
        lead.status = LeadStatus.OPEN
        lead.assigned_to = None
        lead.assigned_team = None
        lead.save(update_fields=["is_assignable", "stage", "status", "assigned_to", "assigned_team", "updated_at"])
        result["stage_after"] = lead.stage
        result["status_after"] = lead.status
        result["is_assignable_after"] = True
        result["assigned_to_after_id"] = None

    active_assignment = (
        LeadAssignment.objects.filter(lead=lead, is_active=True)
        .select_related("agent")
        .order_by("-assigned_at", "-id")
        .first()
    )
    if active_assignment:
        if active_assignment.agent_id:
            clear_agent_lead_workload(lead_id=lead.id, agent_id=active_assignment.agent_id)
        _deactivate_active_assignments(lead_id=lead.id)

    reconcile_notifications_for_lead(lead_id=lead.id)

    # Create LeadActivity for pool_to_reassign mode only
    if mode == "pool_to_reassign":
        LeadActivity.objects.create(
            lead=lead,
            type=LeadActivityType.SYSTEM_EVENT,
            metadata={"event": "reset_to_pool", "bulk_action": True},
            created_by=performed_by,
        )

    return result


@transaction.atomic
def reset_leads_to_pool(*, lead_ids: list[int], performed_by, mode: str = "pool_to_reassign") -> tuple[list[dict], BulkLeadAction]:
    """Reset multiple leads to the assignment pool or mark as unassignable."""
    logger = logging.getLogger(__name__)

    leads = Lead.objects.select_for_update().filter(id__in=lead_ids)
    lead_map = {l.id: l for l in leads}

    bulk_action = BulkLeadAction.objects.create(
        action_type=BulkLeadAction.ActionType.RESET_TO_POOL,
        performed_by=performed_by,
        lead_count=len(lead_ids),
    )

    results = []
    for lead_id in lead_ids:
        lead = lead_map.get(lead_id)
        if not lead:
            results.append({"lead_id": lead_id, "ok": False, "error": "Lead not found"})
            continue

        try:
            r = _bulk_reset_single_lead(lead=lead, performed_by=performed_by, mode=mode)
            results.append(r)
        except Exception as e:
            logger.exception("bulk_reset_to_pool failed for lead_id=%s", lead_id)
            results.append({
                "lead_id": lead_id,
                "ok": False,
                "error": str(e),
                "stage_before": lead.stage,
                "stage_after": lead.stage,
                "status_before": lead.status,
                "status_after": lead.status,
                "assigned_to_before_id": lead.assigned_to_id,
                "assigned_to_after_id": lead.assigned_to_id,
            })

    succeeded = sum(1 for r in results if r.get("ok"))
    failed = len(results) - succeeded
    bulk_action.results_summary = {"succeeded": succeeded, "failed": failed, "mode": mode}
    bulk_action.save(update_fields=["results_summary"])

    for r in results:
        BulkLeadActionItem.objects.create(
            bulk_action=bulk_action,
            lead_id=r["lead_id"],
            success=r.get("ok", False),
            error_message=r.get("error", ""),
            stage_before=r.get("stage_before", ""),
            stage_after=r.get("stage_after", ""),
            status_before=r.get("status_before", ""),
            status_after=r.get("status_after", ""),
            assigned_to_before_id=r.get("assigned_to_before_id"),
            assigned_to_after_id=r.get("assigned_to_after_id"),
        )

    return results, bulk_action


def preview_bulk_reset_to_pool(lead_ids: list[int], mode: str = "pool_to_reassign") -> list[dict]:
    """Preview reset-to-pool or unassignable for leads without executing."""
    leads = Lead.objects.filter(id__in=lead_ids)
    lead_map = {l.id: l for l in leads}
    results = []
    for lead_id in lead_ids:
        lead = lead_map.get(lead_id)
        if not lead:
            results.append({"lead_id": lead_id, "ok": False, "error": "Lead not found", "mode": mode})
            continue
        active_assign = LeadAssignment.objects.filter(lead=lead, is_active=True).exists()
        # In unassignable mode, we don't need an existing assignment - we just set is_assignable=False
        has_assignment = bool(active_assign or lead.assigned_to_id)
        if not has_assignment and lead.is_assignable and lead.stage != LeadStage.STOP:
            if mode == "unassignable":
                # Unassignable mode: mark as ok even without existing assignment
                results.append({
                    "lead_id": lead_id,
                    "ok": True,
                    "error": "",
                    "current_stage": lead.stage,
                    "current_status": lead.status,
                    "is_assigned": False,
                    "new_is_assignable": False,
                    "note": "Will be marked as unassignable",
                    "mode": mode,
                })
            else:
                results.append({
                    "lead_id": lead_id,
                    "ok": False,
                    "error": "No assignment to reset",
                    "current_stage": lead.stage,
                    "current_status": lead.status,
                    "is_assigned": False,
                    "mode": mode,
                })
        else:
            if mode == "unassignable":
                new_stage = lead.stage
                new_status = lead.status
                new_is_assignable = False
                note = "Will be marked as unassignable"
            elif lead.stage == LeadStage.STOP:
                new_stage = lead.stage
                new_status = lead.status
                new_is_assignable = False
                note = "FTD lead — only assigned_to cleared; stage and status preserved"
            else:
                new_stage = LeadStage.PROGRESS if lead.ark_account_id else LeadStage.START
                new_status = LeadStatus.OPEN
                new_is_assignable = True
                note = None
            results.append({
                "lead_id": lead_id,
                "ok": True,
                "error": "",
                "current_stage": lead.stage,
                "current_status": lead.status,
                "is_assigned": bool(active_assign or lead.assigned_to_id),
                "new_stage": new_stage,
                "new_status": new_status,
                "new_is_assignable": new_is_assignable,
                "note": note,
                "mode": mode,
            })
    return results
