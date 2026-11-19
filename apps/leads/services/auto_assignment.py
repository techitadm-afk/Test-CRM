from __future__ import annotations

from apps.leads.constants import LeadActivityType, LeadStage
from apps.leads.models import Lead, LeadActivity
from apps.leads.services.assignment import AssignmentService


def assign_team_by_source(lead: Lead) -> bool:
    # Source-to-team pre-assignment is intentionally disabled.
    # Team is derived from the finally selected agent profile.
    return False


def assign_new_lead(lead: Lead):
    return AssignmentService().assign_new_lead(lead=lead)


def attempt_auto_assignment(*, lead_id: int, trigger: str = "create") -> bool:
    lead = Lead.objects.select_related("source", "language").filter(id=lead_id).first()
    if not lead or lead.stage == LeadStage.STOP:
        return False
    if not lead.is_assignable:
        return False
    if lead.assigned_to_id:
        return True

    assignment = assign_new_lead(lead)
    if assignment:
        return True

    LeadActivity.objects.create(
        lead=lead,
        type=LeadActivityType.SYSTEM_EVENT,
        metadata={
            "event": "assignment_pending",
            "trigger": trigger,
        },
        created_by=None,
    )
    return False


def retry_unassigned_leads(*, batch_size: int = 200) -> int:
    # Moving assignment logic to one place, running every 15s for equal distribution.
    return 0
    # lead_ids = list(
    #     Lead.objects.filter(assigned_to__isnull=True)
    #     .filter(is_assignable=True)
    #     .exclude(stage=LeadStage.STOP)
    #     .order_by("created_at")
    #     .values_list("id", flat=True)[:batch_size]
    # )
    # assigned_count = 0
    # for lead_id in lead_ids:
    #     if attempt_auto_assignment(lead_id=lead_id, trigger="retry"):
    #         assigned_count += 1
    # return assigned_count
