from __future__ import annotations

import logging
from typing import Optional

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.leads.constants import (
    LeadActivityType,
    LeadStage,
)
from apps.leads.models import LeadActivity, LeadAssignment
from apps.leads.services.assignment import AssignmentService
from apps.leads.services.notification_assignment import clear_agent_lead_workload

logger = logging.getLogger(__name__)


class RolloverService:
    """Rule-driven rollover (to grade or unassignable)."""

    def __init__(self, assignment_service: Optional[AssignmentService] = None):
        self.assignment_service = assignment_service or AssignmentService()

    def rollover_due_leads(self, *, now=None, batch_size: int = 500) -> int:
        now = now or timezone.now()

        active_assignments = (
            LeadAssignment.objects.filter(
                is_active=True,
                lead__is_assignable=True,
                rule__isnull=False,
                rule__rollover_after_days__isnull=False,
            )
            .exclude(lead__stage=LeadStage.STOP)
            .filter(Q(rule__rollover_grade__isnull=False) | Q(rule__rollover_make_unassignable=True))
            .select_related("lead", "agent", "agent__agent_profile", "rule")
            .order_by("assigned_at")[:batch_size]
        )

        rolled_over = 0
        for assignment in active_assignments:
            try:
                lead = assignment.lead
                profile = getattr(assignment.agent, "agent_profile", None)
                if profile is None:
                    continue

                threshold_minutes = self._threshold_minutes_for_assignment(assignment=assignment)
                if threshold_minutes is None:
                    continue

                age_minutes = (now - assignment.assigned_at).total_seconds() / 60
                if age_minutes < threshold_minutes:
                    continue

                rollover_rule = assignment.rule if assignment.rule_id else None
                next_grade_obj = getattr(rollover_rule, "rollover_grade", None)
                next_grade = next_grade_obj.code if next_grade_obj else None
                make_unassignable = bool(getattr(rollover_rule, "rollover_make_unassignable", False))
                if not next_grade and not make_unassignable:
                    continue
                if not lead.is_assignable:
                    continue
                if self._rollover_single(
                    assignment=assignment,
                    next_grade=next_grade,
                    make_unassignable=make_unassignable,
                    now=now,
                ):
                    rolled_over += 1
            except Exception:
                logger.exception("Rollover processing failed for assignment_id=%s", assignment.id)
                continue

        return rolled_over

    def process_rollover_leads(self, *, now=None, batch_size: int = 500) -> int:
        return self.rollover_due_leads(now=now, batch_size=batch_size)

    @transaction.atomic
    def _rollover_single(
        self,
        *,
        assignment: LeadAssignment,
        next_grade: Optional[str],
        make_unassignable: bool,
        now,
    ) -> bool:
        lead = assignment.lead
        if make_unassignable:
            LeadAssignment.objects.filter(lead=lead, is_active=True).update(
                is_active=False,
                unassigned_at=now,
            )
            lead.is_assignable = False
            lead.assigned_to = None
            lead.assigned_team = None
            lead.save(update_fields=["is_assignable", "assigned_to", "assigned_team", "updated_at"])
            clear_agent_lead_workload(lead_id=lead.id, agent_id=assignment.agent_id)
            LeadActivity.objects.create(
                lead=lead,
                type=LeadActivityType.SYSTEM_EVENT,
                metadata={
                    "event": "rollover_unassignable",
                    "from_agent_id": assignment.agent_id,
                },
                created_by=None,
            )
            return True
        if not next_grade:
            return False
        new_assignment = self.assignment_service.assign_lead(
            lead,
            created_by=None,
            required_grade=next_grade,
            visible_from=now,
        )
        if not new_assignment:
            # No agent of next_grade available right now.
            # Release to pool with required_grade so backlog can assign later.
            LeadAssignment.objects.filter(lead=lead, is_active=True).update(
                is_active=False, unassigned_at=now,
            )
            lead.required_grade_id = next_grade
            lead.assigned_to = None
            lead.assigned_team = None
            lead.save(update_fields=[
                "required_grade", "assigned_to", "assigned_team", "updated_at",
            ])
            clear_agent_lead_workload(lead_id=lead.id, agent_id=assignment.agent_id)
            LeadActivity.objects.create(
                lead=lead,
                type=LeadActivityType.SYSTEM_EVENT,
                metadata={
                    "event": "rollover_to_pool",
                    "from_agent_id": assignment.agent_id,
                    "required_grade": next_grade,
                },
                created_by=None,
            )
            return True

        LeadActivity.objects.create(
            lead=lead,
            type=LeadActivityType.SYSTEM_EVENT,
            metadata={
                "event": "rollover",
                "from_agent_id": assignment.agent_id,
                "to_agent_id": new_assignment.agent_id,
                "next_grade": next_grade,
            },
            created_by=None,
        )
        return True

    @staticmethod
    def _threshold_minutes_for_assignment(
        *,
        assignment: LeadAssignment,
    ) -> Optional[int]:
        if assignment.rule_id and assignment.rule and assignment.rule.rollover_after_days is not None:
            return max(int(assignment.rule.rollover_after_days), 1) * 24 * 60
        return None  # No rule or rule has no rollover config = no rollover


def manual_reassign_ftd_locked_lead(*, assignment: LeadAssignment, to_agent_profile: AgentProfile, actor):
    """
    Admin-only helper entry point.
    Permission checks should be enforced by caller.
    """
    assignment.is_active = False
    assignment.unassigned_at = timezone.now()
    assignment.save(update_fields=["is_active", "unassigned_at"])

    new_assignment = LeadAssignment.objects.create(
        lead=assignment.lead,
        agent=to_agent_profile.user,
        is_active=True,
        visible_from=timezone.now(),
    )

    assignment.lead.assigned_to = to_agent_profile.user
    assignment.lead.assigned_team = to_agent_profile.team
    assignment.lead.save(update_fields=["assigned_to", "assigned_team", "updated_at"])

    LeadActivity.objects.create(
        lead=assignment.lead,
        type=LeadActivityType.SYSTEM_EVENT,
        metadata={
            "event": "manual_reassign_ftd_locked",
            "from_agent_id": assignment.agent_id,
            "to_agent_id": to_agent_profile.user_id,
            "actor_id": getattr(actor, "id", None),
        },
        created_by=actor,
    )

    return new_assignment


def process_rollover_leads(*, now=None, batch_size: int = 500) -> int:
    return RolloverService().process_rollover_leads(now=now, batch_size=batch_size)
