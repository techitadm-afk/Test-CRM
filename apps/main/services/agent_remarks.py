from __future__ import annotations

import logging

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from apps.main.models import AgentProfile

logger = logging.getLogger(__name__)
User = get_user_model()

MAX_REMARKS_PER_AGENT = 50
MAX_REMARK_LENGTH = 100


def add_remark(agent_profile: AgentProfile, author: User, message: str) -> AgentProfile:
    """
    Prepend a remark to the agent's daily_remarks JSONField.

    Entry shape: {message, author_id, author_name, created_at}
    Capped at MAX_REMARKS_PER_AGENT entries — oldest are dropped when exceeded.
    """
    message = message.strip()
    if not message:
        raise ValueError("Remark message cannot be empty.")
    if len(message) > MAX_REMARK_LENGTH:
        raise ValueError(f"Remark exceeds {MAX_REMARK_LENGTH} characters.")

    entry = {
        "message": message,
        "author_id": author.id,
        "author_name": author.name or author.email,
        "created_at": timezone.now().isoformat(),
    }

    with transaction.atomic():
        profile = AgentProfile.objects.select_for_update().get(pk=agent_profile.pk)
        remarks = list(profile.daily_remarks or [])
        remarks.insert(0, entry)
        if len(remarks) > MAX_REMARKS_PER_AGENT:
            remarks = remarks[:MAX_REMARKS_PER_AGENT]
        profile.daily_remarks = remarks
        profile.save(update_fields=["daily_remarks", "updated_at"])

    logger.info("AGENT_REMARK_ADDED agent_id=%s author_id=%s", agent_profile.agent_id, author.id)
    return profile


def clear_remarks() -> int:
    """
    Clear daily_remarks for all agent profiles.
    Returns the number of profiles updated.
    """
    count = AgentProfile.objects.exclude(daily_remarks=[]).update(daily_remarks=[])
    logger.info("AGENT_REMARKS_CLEARED count=%s", count)
    return count
