from django.db import transaction
from django.db.models.signals import m2m_changed, post_save, pre_save
from django.dispatch import receiver
from django.utils import timezone

from .models import AgentProfile, User


@receiver(pre_save, sender=AgentProfile)
def set_last_active_timestamp(sender, instance, **kwargs):
    if instance.pk:
        previous_online = (
            AgentProfile.objects.filter(pk=instance.pk).values_list("is_online", flat=True).first()
        )
        instance._previous_is_online = previous_online
    else:
        instance._previous_is_online = None
    if instance.is_online and instance.last_active_at is None:
        instance.last_active_at = timezone.now()


@receiver(post_save, sender=AgentProfile)
def handle_agent_presence_change(sender, instance: AgentProfile, created: bool, **kwargs):
    previous_online = getattr(instance, "_previous_is_online", None)
    if created:
        previous_online = False
    if previous_online == instance.is_online:
        return

    from apps.leads.services.notification_assignment import process_agent_offline, process_agent_online

    if instance.is_online:
        # Moving assignment logic to one place, running every 15s for equal distribution.
        # transaction.on_commit(lambda agent_id=instance.user_id: process_agent_online(agent_id=agent_id))
        return
    transaction.on_commit(lambda agent_id=instance.user_id: process_agent_offline(agent_id=agent_id))


@receiver(pre_save, sender=User)
def track_user_active_transition(sender, instance: User, **kwargs):
    if instance.pk:
        instance._previous_is_active = User.objects.filter(pk=instance.pk).values_list("is_active", flat=True).first()
    else:
        instance._previous_is_active = None


@receiver(post_save, sender=User)
def release_leads_on_user_deactivation(sender, instance: User, created: bool, **kwargs):
    if created:
        return
    previous_is_active = getattr(instance, "_previous_is_active", None)
    if previous_is_active is False or instance.is_active:
        return
    from apps.leads.services.notification_assignment import release_non_stop_leads_for_unavailable_user

    transaction.on_commit(
        lambda user_id=instance.id: release_non_stop_leads_for_unavailable_user(
            user_id=user_id,
            reason="user_inactive",
        )
    )


@receiver(m2m_changed, sender=User.groups.through)
def release_leads_on_agent_group_removal(sender, instance: User, action: str, pk_set=None, **kwargs):
    if action not in {"post_remove", "post_clear"}:
        return
    if not instance.pk:
        return
    if instance.groups.filter(name="Agent").exists():
        return
    from apps.leads.services.notification_assignment import release_non_stop_leads_for_unavailable_user

    transaction.on_commit(
        lambda user_id=instance.id: release_non_stop_leads_for_unavailable_user(
            user_id=user_id,
            reason="agent_group_removed",
        )
    )
