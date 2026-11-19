from django.db import transaction
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from apps.main.models import AgentProfile
from apps.leads.services.notification_assignment import attempt_assign_lead_to_agent
from .models import Notification


@receiver(pre_save, sender=Notification)
def track_notification_clear_transition(sender, instance: Notification, **kwargs):
    if not instance.pk:
        instance._previous_is_cleared = None
        return
    instance._previous_is_cleared = (
        Notification.objects.filter(pk=instance.pk).values_list("is_cleared", flat=True).first()
    )


@receiver(post_save, sender=Notification)
def trigger_assignment_when_agent_becomes_free(sender, instance: Notification, created: bool, **kwargs):
    if created:
        return
    previous_is_cleared = getattr(instance, "_previous_is_cleared", None)
    if previous_is_cleared is True or not instance.is_cleared:
        return
    if not AgentProfile.objects.filter(user_id=instance.user_id, is_online=True).exists():
        return
    # Moving assignment logic to one place, running every 15s for equal distribution.
    # transaction.on_commit(lambda agent_id=instance.user_id: attempt_assign_lead_to_agent(agent_id=agent_id))
