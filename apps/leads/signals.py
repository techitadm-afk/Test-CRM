from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from apps.leads.constants import LeadStage, LeadStatus
from apps.leads.models import FailedFTD, Lead, LeadAssignment
from apps.leads.services.assignment_consistency import reconcile_notifications_for_lead


@receiver(post_save, sender=Lead)
def auto_assign_lead_on_create(sender, instance: Lead, created: bool, **kwargs):
    return


@receiver(pre_save, sender=Lead)
def sync_stage_with_account_id(sender, instance: Lead, **kwargs):
    """
    Keep stage aligned with ark_account_id updates from any code path.
    - account id present => ACC_CREATED
    - account id empty   => ACC_PENDING
    - STOP stage is preserved
    """
    new_account_id = (instance.ark_account_id or "").strip()

    if instance._state.adding:
        if instance.stage != LeadStage.STOP:
            instance.stage = LeadStage.PROGRESS if new_account_id else LeadStage.START
        return

    old = Lead.objects.filter(id=instance.id).values("ark_account_id", "stage").first()
    if not old:
        return

    old_account_id = (old["ark_account_id"] or "").strip()
    old_stage = old["stage"]
    if old_stage == LeadStage.STOP:
        return
    if old_account_id == new_account_id:
        return

    instance.stage = LeadStage.PROGRESS if new_account_id else LeadStage.START


def _sync_lead_assignment_pointer(lead_id: int) -> None:
    lead = Lead.objects.filter(id=lead_id).first()
    if not lead:
        return

    active_assignment = (
        LeadAssignment.objects.filter(lead_id=lead_id, is_active=True)
        .select_related("agent", "agent__agent_profile")
        .order_by("-assigned_at", "-id")
        .first()
    )
    if not active_assignment:
        if lead.assigned_to_id or lead.assigned_team_id:
            lead.assigned_to = None
            lead.assigned_team = None
            lead.save(update_fields=["assigned_to", "assigned_team", "updated_at"])
        return

    try:
        assigned_team = active_assignment.agent.agent_profile.team
    except ObjectDoesNotExist:
        assigned_team = None

    if lead.assigned_to_id != active_assignment.agent_id or lead.assigned_team_id != getattr(assigned_team, "id", None):
        lead.assigned_to = active_assignment.agent
        lead.assigned_team = assigned_team
        lead.save(update_fields=["assigned_to", "assigned_team", "updated_at"])


@receiver(post_save, sender=LeadAssignment)
def sync_lead_pointer_on_assignment_save(sender, instance: LeadAssignment, **kwargs):
    _sync_lead_assignment_pointer(instance.lead_id)
    transaction.on_commit(lambda lead_id=instance.lead_id: reconcile_notifications_for_lead(lead_id=lead_id))


@receiver(post_delete, sender=LeadAssignment)
def sync_lead_pointer_on_assignment_delete(sender, instance: LeadAssignment, **kwargs):
    _sync_lead_assignment_pointer(instance.lead_id)
    transaction.on_commit(lambda lead_id=instance.lead_id: reconcile_notifications_for_lead(lead_id=lead_id))


@receiver(pre_save, sender=Lead)
def enforce_ftd_invariant(sender, instance: Lead, **kwargs):
    """
    Central invariant enforcer: when ftd_amount > 0, lead must be in FTD terminal state.
    Runs after sync_stage_with_account_id to override stage sync when ftd_amount > 0.
    """
    if instance.ftd_amount is None or instance.ftd_amount <= 0:
        return

    if instance.stage != LeadStage.STOP:
        instance.stage = LeadStage.STOP
    if instance.status != LeadStatus.FTD:
        instance.status = LeadStatus.FTD
    if instance.is_assignable:
        instance.is_assignable = False


@receiver(pre_save, sender=Lead)
def clear_failed_ftd_on_reassignment(sender, instance: Lead, **kwargs):
    """No-op: FailedFTD records are historical and must not be modified on reassignment."""
    return
