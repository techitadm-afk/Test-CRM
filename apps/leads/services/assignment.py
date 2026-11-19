from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

from django.contrib.auth import get_user_model
from django.db import models, transaction
from django.db.models import Count
from django.db.models.functions import TruncDate
from django.utils import timezone

from apps.main.models import AgentProfile, Grade
from apps.leads.constants import LeadActivityType, LeadStage
from apps.leads.models import AssignmentRule, BulkLeadAction, BulkLeadActionItem, Lead, LeadActivity, LeadAssignment, LeadCall
from apps.leads.services.assignment_consistency import reconcile_notifications_for_lead
from apps.leads.services.notification_assignment import clear_agent_lead_workload

User = get_user_model()
logger = logging.getLogger(__name__)


def _enqueue_lead_call_notification(*, user_id: int, lead_id: int) -> None:
    def _on_commit():
        try:
            from apps.notifications.services.notification_service import create_lead_call_notification

            create_lead_call_notification(user_id=user_id, lead_id=lead_id)
        except Exception:
            logger.exception(
                "Failed to create lead call notification for lead_id=%s user_id=%s",
                lead_id,
                user_id,
            )

    transaction.on_commit(_on_commit)


class AssignmentService:
    """Rule-driven assignment engine (online-only, no round-robin)."""

    def _get_agent_claimed_count_today(self, agent_id: int) -> int:
        """Count claimed leads (call_connected=True) for a specific agent today."""
        today = timezone.localdate()
        tz = timezone.get_current_timezone()
        day_start = timezone.make_aware(timezone.datetime.combine(today, timezone.datetime.min.time()), timezone=tz)
        day_end = day_start + timedelta(days=1)

        mismatch_exists = models.Exists(
            LeadAssignment.objects.filter(
                lead_id=models.OuterRef("lead_id"),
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
            )
            .annotate(is_mismatch=mismatch_exists)
            .filter(is_mismatch=False)
            .values("lead_id")
            .distinct()
            .count()
        )

    def _is_agent_at_capacity(self, agent_profile: AgentProfile) -> bool:
        """Check if a specific agent has reached their grade's daily claimed lead limit."""
        max_active = agent_profile.grade.max_active_leads
        if max_active == 0:
            return False
        claimed = self._get_agent_claimed_count_today(agent_profile.user_id)
        return claimed >= max_active

    @transaction.atomic
    def assign_lead(
        self,
        lead: Lead,
        *,
        created_by: Optional[User] = None,
        required_grade: Optional[str] = None,
        visible_from=None,
        force_manual: bool = False,
    ) -> Optional[LeadAssignment]:
        try:
            lead = Lead.objects.select_for_update().get(pk=lead.pk)
        except Lead.DoesNotExist:
            return None

        if lead.stage == LeadStage.STOP and not force_manual:
            return None
        if not lead.is_assignable:
            return None

        rules = self._get_rules_for_lead(lead=lead, grade=required_grade)
        for rule in rules:
            try:
                candidate = self._pick_candidate_for_rule(rule=rule, lead=lead)
                if candidate is None:
                    continue
                return self._create_or_replace_assignment(
                    lead=lead,
                    agent_user=candidate.user,
                    created_by=created_by,
                    visible_from=visible_from or timezone.now(),
                    rule=rule,
                )
            except Exception:
                logger.exception("Assignment rule evaluation failed for lead_id=%s rule_id=%s", lead.id, rule.id)
                continue

        return None

    @transaction.atomic
    def force_assign_lead(
        self,
        lead: Lead,
        *,
        agent_user: User,
        created_by: Optional[User] = None,
        visible_from=None,
    ) -> Optional[LeadAssignment]:
        """Force-assign a lead to a specific agent, bypassing notification and workload checks."""
        try:
            lead = Lead.objects.select_for_update().get(pk=lead.pk)
        except Lead.DoesNotExist:
            return None

        rule = (
            AssignmentRule.objects.filter(is_active=True, sources__id=lead.source_id)
            .filter(
                models.Q(grade=agent_user.agent_profile.grade) |
                models.Q(fallback_grade=agent_user.agent_profile.grade)
            )
            .order_by("-use_for_new_leads", "priority", "id")
            .first()
        )
        if not rule:
            return None

        return self._create_or_replace_assignment(
            lead=lead,
            agent_user=agent_user,
            created_by=created_by,
            visible_from=visible_from or timezone.now(),
            rule=rule,
        )

    @transaction.atomic
    def assign_new_lead(self, lead: Lead, *, created_by: Optional[User] = None) -> Optional[LeadAssignment]:
        lead = Lead.objects.select_for_update().filter(pk=lead.pk).first()
        if not lead or lead.stage == LeadStage.STOP:
            return None
        if not lead.is_assignable:
            return None
        if lead.assigned_to_id:
            return (
                LeadAssignment.objects.filter(lead_id=lead.id, is_active=True)
                .select_related("agent", "lead")
                .order_by("-assigned_at", "-id")
                .first()
            )
        for rule in self._get_new_lead_rules(lead):
            try:
                candidate = self._pick_candidate_for_rule(rule=rule, lead=lead)
                if candidate is None:
                    continue
                return self._create_or_replace_assignment(
                    lead=lead,
                    agent_user=candidate.user,
                    created_by=created_by,
                    visible_from=timezone.now(),
                    rule=rule,
                )
            except Exception:
                logger.exception("New-lead rule evaluation failed for lead_id=%s rule_id=%s", lead.id, rule.id)
                continue
        return None

    def _get_new_lead_rules(self, lead: Lead) -> QuerySet[AssignmentRule]:
        if not lead.source_id:
            return AssignmentRule.objects.none()
        return (
            AssignmentRule.objects.filter(
                is_active=True,
                use_for_new_leads=True,
                sources__id=lead.source_id,
            )
            .distinct()
            .order_by("priority", "id")
        )

    def _get_rules_for_lead(self, *, lead: Lead, grade: Optional[str]) -> QuerySet[AssignmentRule]:
        if not lead.source_id:
            return AssignmentRule.objects.none()
        queryset = AssignmentRule.objects.filter(is_active=True, sources__id=lead.source_id).distinct()
        if grade:
            queryset = queryset.filter(grade__code=grade)
        return queryset.order_by("-use_for_new_leads", "priority", "id")

    def _get_candidate_agents_for_grade(self, *, grade: str, lead: Lead, use_language_filter: bool) -> QuerySet[AgentProfile]:
        candidates = (
            AgentProfile.objects.filter(
                user__is_active=True,
                user__groups__name="Agent",
                grade__code=grade,
                is_online=True,
                is_accepting_leads=True,
            )
            .exclude(
                user__notifications__is_cleared=False,
                user__notifications__action__in=["call", "remark_pending", "due"],
            )
            .select_related("user", "team", "grade")
        )
        candidates = candidates.distinct()

        if use_language_filter and lead.language_id:
            candidates = candidates.filter(languages__id=lead.language_id).distinct()
        return candidates.order_by("user_id")

    def _pick_candidate_for_rule(self, *, rule: AssignmentRule, lead: Lead) -> Optional[AgentProfile]:
        primary_candidates = self._get_candidate_agents_for_grade(
            grade=rule.grade.code,
            lead=lead,
            use_language_filter=rule.use_language_filter,
        )
        for agent in primary_candidates:
            if self._is_agent_at_capacity(agent):
                continue
            return agent
        if rule.fallback_grade:
            fallback_candidates = self._get_candidate_agents_for_grade(
                grade=rule.fallback_grade.code,
                lead=lead,
                use_language_filter=rule.use_language_filter,
            )
            for agent in fallback_candidates:
                if self._is_agent_at_capacity(agent):
                    continue
                return agent
        return None

    def _create_or_replace_assignment(
        self,
        *,
        lead: Lead,
        agent_user: User,
        created_by: Optional[User],
        visible_from,
        rule: AssignmentRule,
    ) -> LeadAssignment:
        active_assignment = (
            LeadAssignment.objects.filter(lead=lead, is_active=True)
            .select_related("agent")
            .order_by("-assigned_at", "-id")
            .first()
        )
        if active_assignment and active_assignment.agent_id == agent_user.id:
            if active_assignment.rule_id != rule.id:
                active_assignment.rule = rule
                active_assignment.save(update_fields=["rule"])
            if lead.assigned_to_id != agent_user.id:
                lead.assigned_to = agent_user
                lead.assigned_team = getattr(agent_user.agent_profile, "team", None)
                lead.required_grade = None
                lead.save(update_fields=["assigned_to", "assigned_team", "required_grade", "updated_at"])
            _enqueue_lead_call_notification(user_id=agent_user.id, lead_id=lead.id)
            reconcile_notifications_for_lead(lead_id=lead.id)
            return active_assignment

        LeadAssignment.objects.filter(lead=lead, is_active=True).update(
            is_active=False,
            unassigned_at=timezone.now(),
        )
        if active_assignment and active_assignment.agent_id:
            clear_agent_lead_workload(lead_id=lead.id, agent_id=active_assignment.agent_id)

        assignment = LeadAssignment.objects.create(
            lead=lead,
            rule=rule,
            agent=agent_user,
            is_active=True,
            visible_from=visible_from,
        )

        lead.assigned_to = agent_user
        lead.assigned_team = getattr(agent_user.agent_profile, "team", None)
        lead.required_grade = None
        lead.save(update_fields=["assigned_to", "assigned_team", "required_grade", "updated_at"])

        LeadActivity.objects.create(
            lead=lead,
            type=LeadActivityType.ASSIGNMENT,
            metadata={
                "agent_id": agent_user.id,
                "rule_id": rule.id,
                "visible_from": visible_from.isoformat(),
            },
            created_by=created_by,
        )
        _enqueue_lead_call_notification(user_id=agent_user.id, lead_id=lead.id)
        reconcile_notifications_for_lead(lead_id=lead.id)
        return assignment


def _bulk_assign_single_lead(
    *,
    lead: Lead,
    agent_user,
    performed_by,
) -> dict:
    """Assign a single lead to a specific agent. Returns dict with lead_id, ok, error, before/after state."""
    from apps.leads.constants import LeadStatus

    stage_before = lead.stage
    status_before = lead.status
    assigned_to_before = lead.assigned_to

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
    }

    if lead.stage == LeadStage.STOP:
        result["ok"] = False
        result["error"] = "Lead is FTD and cannot be reassigned"
        result["stage_after"] = lead.stage
        result["status_after"] = lead.status
        result["assigned_to_after_id"] = lead.assigned_to_id
        return result

    lead.is_assignable = True
    if lead.ark_account_id:
        lead.stage = LeadStage.PROGRESS
    else:
        lead.stage = LeadStage.START
    lead.status = LeadStatus.OPEN
    lead.save(update_fields=["is_assignable", "stage", "status", "updated_at"])

    result["stage_after"] = lead.stage
    result["status_after"] = lead.status

    service = AssignmentService()

    # Find rules matching source and agent grade (including fallback grades)
    matching_rules = AssignmentRule.objects.filter(
        is_active=True,
        sources__id=lead.source_id,
    ).filter(
        models.Q(grade=agent_user.agent_profile.grade) |
        models.Q(fallback_grade=agent_user.agent_profile.grade)
    ).order_by("-use_for_new_leads", "priority", "id")
    rule = matching_rules.first()
    if not rule:
        result["ok"] = False
        source_name = lead.source.name if lead.source else str(lead.source_id)
        result["error"] = f"No matching assignment rule for source '{source_name}' with grade {agent_user.agent_profile.grade}"
        result["assigned_to_after_id"] = lead.assigned_to_id
        return result

    # Verify the selected agent can take this assignment
    agent_profile = AgentProfile.objects.filter(user=agent_user).select_related("user").prefetch_related("languages").first()
    if not agent_profile:
        result["ok"] = False
        result["error"] = f"Agent profile not found for '{agent_user.name}'"
        result["assigned_to_after_id"] = lead.assigned_to_id
        return result

    if not agent_profile.is_online:
        result["ok"] = False
        result["error"] = f"Agent '{agent_user.name}' is offline"
        result["assigned_to_after_id"] = lead.assigned_to_id
        return result

    if agent_profile.user.notifications.filter(is_cleared=False).exists():
        logger.warning(
            "Agent '%s' has pending notifications — proceeding with force_manual assignment for lead_id=%s",
            agent_user.name,
            lead.id,
        )

    if agent_profile.grade_id != rule.grade_id and agent_profile.grade_id != rule.fallback_grade_id:
        result["ok"] = False
        fallback_note = f" (fallback: {rule.fallback_grade})" if rule.fallback_grade else ""
        result["error"] = f"Agent grade '{agent_profile.grade}' does not match rule grade '{rule.grade}'{fallback_note}"
        result["assigned_to_after_id"] = lead.assigned_to_id
        return result

    if rule.use_language_filter and lead.language_id:
        agent_languages = set(agent_profile.languages.values_list("id", flat=True))
        if lead.language_id not in agent_languages:
            lang_name = lead.language.name if lead.language else str(lead.language_id)
            result["ok"] = False
            result["error"] = f"Agent does not have language '{lang_name}' required by rule"
            result["assigned_to_after_id"] = lead.assigned_to_id
            return result

    assignment = service.force_assign_lead(
        lead,
        agent_user=agent_user,
        created_by=performed_by,
    )

    if assignment is None:
        result["ok"] = False
        result["error"] = f"Assignment failed for '{agent_user.name}'"
        result["assigned_to_after_id"] = lead.assigned_to_id
        return result

    result["assigned_to_after_id"] = assignment.agent_id
    return result


@transaction.atomic
def bulk_assign_leads_to_agent(
    *,
    lead_ids: list[int],
    agent_user,
    performed_by,
) -> tuple[list[dict], BulkLeadAction]:
    """Assign multiple leads to a specific agent."""
    leads = Lead.objects.select_for_update().filter(id__in=lead_ids)
    lead_map = {l.id: l for l in leads}

    bulk_action = BulkLeadAction.objects.create(
        action_type=BulkLeadAction.ActionType.ASSIGN_TO_AGENT,
        performed_by=performed_by,
        target_agent=agent_user,
        lead_count=len(lead_ids),
    )

    results = []
    for lead_id in lead_ids:
        lead = lead_map.get(lead_id)
        if not lead:
            results.append({"lead_id": lead_id, "ok": False, "error": "Lead not found"})
            continue

        try:
            r = _bulk_assign_single_lead(
                lead=lead,
                agent_user=agent_user,
                performed_by=performed_by,
            )
            results.append(r)
        except Exception as e:
            logger.exception("bulk_assign_leads_to_agent failed for lead_id=%s", lead_id)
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
    bulk_action.results_summary = {"succeeded": succeeded, "failed": failed}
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


def preview_bulk_assign_to_agent(*, lead_ids: list[int], agent_user) -> list[dict]:
    """Preview bulk assign without executing."""
    from apps.leads.constants import LeadStatus

    leads = Lead.objects.filter(id__in=lead_ids)
    lead_map = {l.id: l for l in leads}
    results = []
    for lead_id in lead_ids:
        lead = lead_map.get(lead_id)
        if not lead:
            results.append({"lead_id": lead_id, "ok": False, "error": "Lead not found"})
            continue
        if lead.stage == LeadStage.STOP:
            results.append({
                "lead_id": lead_id,
                "ok": False,
                "error": "Lead is FTD and cannot be reassigned",
                "current_stage": lead.stage,
                "current_status": lead.status,
            })
            continue

        rules = AssignmentRule.objects.filter(
            is_active=True,
            sources__id=lead.source_id,
        ).filter(
            models.Q(grade=agent_user.agent_profile.grade) |
            models.Q(fallback_grade=agent_user.agent_profile.grade)
        ).order_by("-use_for_new_leads", "priority", "id")
        rule = rules.first()

        if not rule:
            source_name = lead.source.name if lead.source else str(lead.source_id)
            results.append({
                "lead_id": lead_id,
                "ok": False,
                "error": f"No matching assignment rule for source '{source_name}' with grade {agent_user.agent_profile.grade}",
                "current_stage": lead.stage,
                "current_status": lead.status,
            })
            continue

        # Fetch the selected agent's profile
        selected_profile = AgentProfile.objects.filter(user=agent_user).select_related("user").prefetch_related("languages").first()
        if not selected_profile:
            results.append({
                "lead_id": lead_id,
                "ok": False,
                "error": f"Agent '{agent_user.name}' profile not found",
                "current_stage": lead.stage,
                "current_status": lead.status,
            })
            continue

        # Check if agent is online
        if not selected_profile.is_online:
            results.append({
                "lead_id": lead_id,
                "ok": False,
                "error": f"Agent '{agent_user.name}' is offline",
                "current_stage": lead.stage,
                "current_status": lead.status,
            })
            continue

        # Check for pending notifications — log warning but don't block for force_manual
        has_pending = selected_profile.user.notifications.filter(is_cleared=False).exists()
        if has_pending:
            logger.warning(
                "Agent '%s' has pending notifications — force_manual override for lead_ids=%s",
                agent_user.name,
                lead_ids,
            )

        if selected_profile.grade_id != rule.grade_id and selected_profile.grade_id != rule.fallback_grade_id:
            fallback_note = f" (fallback: {rule.fallback_grade})" if rule.fallback_grade else ""
            results.append({
                "lead_id": lead_id,
                "ok": False,
                "error": f"Agent grade '{selected_profile.grade}' does not match rule grade '{rule.grade}'{fallback_note}",
                "current_stage": lead.stage,
                "current_status": lead.status,
            })
            continue

        if rule.use_language_filter and lead.language_id:
            agent_languages = set(selected_profile.languages.values_list("id", flat=True))
            if lead.language_id not in agent_languages:
                lang_name = lead.language.name if lead.language else str(lead.language_id)
                results.append({
                    "lead_id": lead_id,
                    "ok": False,
                    "error": f"Agent does not have language '{lang_name}' required by rule",
                    "current_stage": lead.stage,
                    "current_status": lead.status,
                })
                continue

        results.append({
            "lead_id": lead_id,
            "ok": True,
            "error": "",
            "current_stage": lead.stage,
            "current_status": lead.status,
            "new_stage": LeadStage.PROGRESS if lead.ark_account_id else LeadStage.START,
            "new_status": LeadStatus.OPEN,
        })
    return results
