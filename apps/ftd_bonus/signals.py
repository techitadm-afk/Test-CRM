from django.db import transaction
from django.db.models import Q
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone

from apps.leads.models import Lead
from apps.utils.realtime import notify_group
from .services import recalculate_agent_daily_incentive


_FTD_FIELDS = ("ftd_amount", "ftd_date", "assigned_to_id")


def _has_ftd_state(instance: Lead) -> bool:
    return (
        instance.ftd_amount is not None
        or instance.ftd_date is not None
        or instance.assigned_to_id is not None
    )


@receiver(pre_save, sender=Lead)
def _stash_lead_ftd_state(sender, instance: Lead, **kwargs):
    if not instance.pk or not _has_ftd_state(instance):
        return
    try:
        old = sender.objects.only(*_FTD_FIELDS).get(pk=instance.pk)
    except sender.DoesNotExist:
        instance._ftd_state_changed = True
        return
    instance._ftd_state_changed = any(
        getattr(old, field) != getattr(instance, field) for field in _FTD_FIELDS
    )


def _get_ftd_sequence_no(ftd_date, lead_id) -> int:
    local_dt = timezone.localtime(ftd_date)
    start_of_day = local_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    end_of_day = local_dt.replace(hour=23, minute=59, second=59, microsecond=999999)

    lead = Lead.objects.filter(pk=lead_id).first()
    if not lead:
        return 1

    sequence_no = Lead.objects.filter(
        ftd_date__range=(start_of_day, end_of_day)
    ).filter(
        Q(ftd_date__lt=lead.ftd_date) | Q(ftd_date=lead.ftd_date, id__lte=lead.id)
    ).count()
    return max(1, sequence_no)


def _broadcast_ftd_toast(lead_id, lead_code, agent_id, agent_name, ftd_amount, ftd_date):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    sequence_no = _get_ftd_sequence_no(ftd_date, lead_id)

    payload = {
        "type": "ftd_completed_toast",
        "sequence_no": sequence_no,
        "agent_name": agent_name,
        "lead_code": lead_code,
        "ftd_amount": ftd_amount,
    }

    recipient_ids = set()
    if agent_id:
        recipient_ids.add(agent_id)

        try:
            agent_user = User.objects.filter(pk=agent_id).first()
            if agent_user and hasattr(agent_user, "agent_profile") and agent_user.agent_profile.team:
                team = agent_user.agent_profile.team
                for manager in team.managers.all():
                    recipient_ids.add(manager.id)
                for tl in team.team_leaders.all():
                    recipient_ids.add(tl.id)
        except Exception:
            pass

    # Superusers also receive notifications for all FTDs
    admins = User.objects.filter(is_active=True, is_superuser=True).values_list("id", flat=True)
    recipient_ids.update(admins)

    for user_id in recipient_ids:
        notify_group(
            group_name=f"agent_{user_id}",
            payload=payload,
        )


def _recalc_and_broadcast(agent, incentive_date, lead_id, lead_code, agent_name, ftd_amount, ftd_date):
    if agent:
        recalculate_agent_daily_incentive(agent, incentive_date)
        notify_group(
            group_name="ftd_leaderboard",
            payload={
                "type": "refresh",
                "reason": "ftd_saved",
                "agent_id": agent.id,
                "incentive_date": incentive_date.isoformat(),
            },
        )
    _broadcast_ftd_toast(
        lead_id=lead_id,
        lead_code=lead_code,
        agent_id=agent.id if agent else None,
        agent_name=agent_name,
        ftd_amount=ftd_amount,
        ftd_date=ftd_date,
    )


@receiver(post_save, sender=Lead)
def recalc_on_lead_save(sender, instance: Lead, created, **kwargs):
    if not (instance.ftd_amount is not None and instance.ftd_date):
        return
    if not created and getattr(instance, "_ftd_state_changed", True) is False:
        return
    agent = instance.assigned_to
    incentive_date = instance.ftd_date.date()

    # Capture fields to avoid lazy evaluation issues inside lambda
    lead_id = instance.id
    lead_code = instance.lead_code
    agent_id = agent.id if agent else None
    agent_name = (agent.name or agent.email or agent.username) if agent else "Unassigned"
    ftd_amount = float(instance.ftd_amount)
    ftd_date = instance.ftd_date

    transaction.on_commit(
        lambda: _recalc_and_broadcast(
            agent=agent,
            incentive_date=incentive_date,
            lead_id=lead_id,
            lead_code=lead_code,
            agent_name=agent_name,
            ftd_amount=ftd_amount,
            ftd_date=ftd_date,
        )
    )
