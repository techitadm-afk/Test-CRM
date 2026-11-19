from __future__ import annotations

import logging
import time

from django.conf import settings
from django.utils import timezone

from apps.utils.redis_client import get_redis_connection, reset_redis_connection

logger = logging.getLogger(__name__)

ONLINE_COUNT_KEY = "agent_online_count:{user_id}"
LAST_SEEN_KEY = "agent_last_seen:{user_id}"


def _presence_ttl_seconds() -> int:
    value = int(getattr(settings, "PRESENCE_LAST_SEEN_TTL_SECONDS", 15) or 15)
    return max(1, value)


def _online_count_key(user_id: int) -> str:
    return ONLINE_COUNT_KEY.format(user_id=int(user_id))


def _last_seen_key(user_id: int) -> str:
    return LAST_SEEN_KEY.format(user_id=int(user_id))


def mark_connected(user_id: int) -> bool:
    client = get_redis_connection()
    if client is None:
        return False

    ttl_seconds = _presence_ttl_seconds()
    now_ts = int(time.time())
    try:
        pipe = client.pipeline()
        pipe.incr(_online_count_key(user_id))
        pipe.set(_last_seen_key(user_id), now_ts, ex=ttl_seconds)
        count_value, _ = pipe.execute()
        logger.info(
            "PRESENCE_REDIS_CONNECTED user_id=%s count=%s ttl=%s",
            user_id,
            int(count_value or 0),
            ttl_seconds,
        )
        from apps.main.models import AgentProfile

        profile = AgentProfile.objects.filter(user_id=user_id).only("id", "is_online", "last_active_at").first()
        if profile is not None and not profile.is_online:
            profile.is_online = True
            profile.last_active_at = timezone.now()
            profile.save(update_fields=["is_online", "last_active_at", "updated_at"])
        return True
    except Exception:
        reset_redis_connection()
        logger.exception("Failed to mark user connected for user_id=%s", user_id)
        return False


def mark_disconnected(user_id: int) -> int | None:
    client = get_redis_connection()
    if client is None:
        return None

    count_key = _online_count_key(user_id)
    ttl_seconds = _presence_ttl_seconds()
    try:
        current_raw = client.get(count_key)
        current = int(current_raw or 0)
        next_value = int(client.decr(count_key))
        if next_value < 0:
            next_value = 0
            client.set(count_key, next_value)
        client.expire(count_key, ttl_seconds)
        # Grace window: keep last_seen fresh on disconnect so transient socket churn
        # does not immediately flip DB presence offline before reconnect heartbeat.
        client.set(_last_seen_key(user_id), int(time.time()), ex=ttl_seconds)
        logger.info(
            "PRESENCE_REDIS_DISCONNECTED user_id=%s count_before=%s count_after=%s ttl=%s",
            user_id,
            current,
            next_value,
            ttl_seconds,
        )
        return next_value
    except Exception:
        reset_redis_connection()
        logger.exception("Failed to mark user disconnected for user_id=%s", user_id)
        return None


def heartbeat(user_id: int) -> bool:
    client = get_redis_connection()
    if client is None:
        return False

    ttl_seconds = _presence_ttl_seconds()
    now_ts = int(time.time())
    try:
        client.set(_last_seen_key(user_id), now_ts, ex=ttl_seconds)
        logger.debug("PRESENCE_REDIS_HEARTBEAT user_id=%s ttl=%s", user_id, ttl_seconds)
        return True
    except Exception:
        reset_redis_connection()
        logger.exception("Failed to record heartbeat for user_id=%s", user_id)
        return False


def is_user_online(user_id: int) -> bool:
    client = get_redis_connection()
    if client is None:
        return False

    try:
        now_ts = int(time.time())
        ttl_seconds = _presence_ttl_seconds()
        count_raw = client.get(_online_count_key(user_id))
        last_seen_raw = client.get(_last_seen_key(user_id))

        count = int(count_raw or 0)
        if count <= 0:
            return False

        last_seen = int(last_seen_raw or 0)
        if last_seen <= 0:
            return False

        return (now_ts - last_seen) <= ttl_seconds
    except Exception:
        reset_redis_connection()
        logger.exception("Failed to resolve online status for user_id=%s", user_id)
        return False
