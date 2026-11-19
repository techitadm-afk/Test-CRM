from __future__ import annotations

import logging
from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from apps.utils.realtime import notify_group

from .models import FtdDailyIncentive
from .services import recalculate_agent_daily_incentive
from .views import _all_leaderboard_payload

logger = logging.getLogger(__name__)


RECONCILE_LOOKBACK_DAYS = 7
LEADERBOARD_GROUP = "ftd_leaderboard"


@shared_task(name="apps.ftd_bonus.tasks.reconcile_stale_ftd_incentives_task")
def reconcile_stale_ftd_incentives_task(*, lookback_days: int = RECONCILE_LOOKBACK_DAYS, batch_size: int = 500) -> int:
    today = timezone.localdate()
    floor = today - timedelta(days=lookback_days - 1)
    pairs = list(
        FtdDailyIncentive.objects.filter(incentive_date__gte=floor)
        .order_by("-incentive_date", "agent_id")
        .values_list("agent_id", "incentive_date")[:batch_size]
    )
    recomputed = 0
    for agent_id, incentive_date in pairs:
        try:
            with transaction.atomic():
                _recalculate_by_ids(agent_id, incentive_date)
                recomputed += 1
        except Exception:
            logger.exception("Reconcile failed for agent_id=%s date=%s", agent_id, incentive_date)
    logger.info("FTD reconcile: recomputed=%s pairs=%s", recomputed, len(pairs))
    return recomputed


def _recalculate_by_ids(agent_id: int, incentive_date):
    from django.contrib.auth import get_user_model

    User = get_user_model()
    try:
        agent = User.objects.get(pk=agent_id)
    except User.DoesNotExist:
        return None
    return recalculate_agent_daily_incentive(agent, incentive_date)


@shared_task(name="apps.ftd_bonus.tasks.broadcast_ftd_leaderboard_task")
def broadcast_ftd_leaderboard_task() -> int:
    payload = {
        "type": "leaderboard_update",
        **_all_leaderboard_payload(),
    }
    sent = notify_group(group_name=LEADERBOARD_GROUP, payload=payload)
    logger.info("FTD leaderboard broadcast: sent=%s", sent)
    return 1 if sent else 0
