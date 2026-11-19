from __future__ import annotations

import logging

from apps.main.models import AgentProfile
from apps.main.services.presence_sync_service import sync_agent_presence_to_db

try:
    from celery import shared_task
except ImportError:  # pragma: no cover
    shared_task = None


if shared_task:

    @shared_task
    def sync_agent_presence_task() -> dict[str, int]:
        return sync_agent_presence_to_db()

    @shared_task
    def reset_daily_lead_acceptance_task() -> int:
        """Reset is_accepting_leads=True for all agents. Idempotent."""
        updated = AgentProfile.objects.filter(is_accepting_leads=False).update(is_accepting_leads=True)
        if updated:
            logging.info("reset_daily_lead_acceptance_task: reset %d agents", updated)
        return updated

    @shared_task
    def cleanup_agent_remarks_task() -> int:
        """Clear daily_remarks for all agents. Idempotent."""
        from apps.main.services.agent_remarks import clear_remarks
        return clear_remarks()

else:

    def sync_agent_presence_task() -> dict[str, int]:
        return sync_agent_presence_to_db()

    def reset_daily_lead_acceptance_task() -> int:
        """Reset is_accepting_leads=True for all agents. Idempotent."""
        return AgentProfile.objects.filter(is_accepting_leads=False).update(is_accepting_leads=True)
