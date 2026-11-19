from __future__ import annotations

import logging
import time

from django.conf import settings

try:
    import redis
except Exception:  # pragma: no cover - optional dependency
    redis = None

logger = logging.getLogger(__name__)
_REDIS_CLIENT = None
_LAST_ATTEMPT_TS = 0.0
_RETRY_AFTER_SECONDS = 5.0


def reset_redis_connection() -> None:
    global _REDIS_CLIENT
    _REDIS_CLIENT = None


def get_redis_connection():
    global _REDIS_CLIENT
    global _LAST_ATTEMPT_TS

    if redis is None:
        return None
    if _REDIS_CLIENT is not None:
        return _REDIS_CLIENT
    if (time.monotonic() - _LAST_ATTEMPT_TS) < _RETRY_AFTER_SECONDS:
        return None

    url = str(getattr(settings, "REDIS_URL", "redis://127.0.0.1:6379/0")).strip()
    if not url:
        return None

    _LAST_ATTEMPT_TS = time.monotonic()
    try:
        client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=2, socket_connect_timeout=2)
        client.ping()
        _REDIS_CLIENT = client
        return _REDIS_CLIENT
    except Exception:
        logger.exception("Unable to connect to Redis for real-time services")
        _REDIS_CLIENT = None
        return None
