from __future__ import annotations

import time

from django.db import transaction
from django.utils import timezone

from apps.main.models import AgentProfile
from apps.main.services.presence_service import _last_seen_key, _online_count_key, _presence_ttl_seconds
from apps.utils.redis_client import get_redis_connection, reset_redis_connection


@transaction.atomic
def sync_agent_presence_to_db() -> dict[str, int]:
    profiles = list(
        AgentProfile.objects.select_related("user")
        .filter(user__groups__name="Agent")
        .distinct()
        .only("id", "user_id", "is_online", "last_active_at")
        .order_by("id")
    )

    if not profiles:
        return {"checked": 0, "updated": 0, "online": 0, "offline": 0}

    now = timezone.now()
    now_ts = int(time.time())
    ttl_seconds = _presence_ttl_seconds()

    client = get_redis_connection()
    presence_map: dict[int, bool] = {}
    if client is not None:
        try:
            keys: list[str] = []
            user_ids: list[int] = []
            for profile in profiles:
                user_ids.append(profile.user_id)
                keys.append(_online_count_key(profile.user_id))
                keys.append(_last_seen_key(profile.user_id))

            values = client.mget(keys)
            for index, user_id in enumerate(user_ids):
                count_raw = values[index * 2]
                last_seen_raw = values[index * 2 + 1]

                count = int(count_raw or 0)
                last_seen = int(last_seen_raw or 0)
                has_fresh_heartbeat = bool(last_seen > 0 and (now_ts - last_seen) <= ttl_seconds)
                # Keep online state heartbeat-driven to avoid transient websocket close/open flapping.
                presence_map[user_id] = has_fresh_heartbeat
        except Exception:
            reset_redis_connection()
            for profile in profiles:
                presence_map[profile.user_id] = False
    else:
        for profile in profiles:
            presence_map[profile.user_id] = False

    changed_profiles: list[AgentProfile] = []
    transitioned_offline_user_ids: list[int] = []
    online_count = 0
    offline_count = 0
    for profile in profiles:
        was_online = bool(profile.is_online)
        should_be_online = bool(presence_map.get(profile.user_id, False))
        if should_be_online:
            online_count += 1
        else:
            offline_count += 1

        if profile.is_online == should_be_online:
            continue

        profile.is_online = should_be_online
        if should_be_online:
            profile.last_active_at = now
        elif was_online:
            transitioned_offline_user_ids.append(profile.user_id)
        changed_profiles.append(profile)

    if changed_profiles:
        AgentProfile.objects.bulk_update(changed_profiles, ["is_online", "last_active_at"])
        if transitioned_offline_user_ids:
            from apps.leads.services.notification_assignment import process_agent_offline

            def _on_commit():
                for user_id in transitioned_offline_user_ids:
                    process_agent_offline(agent_id=user_id)

            transaction.on_commit(_on_commit)

    return {
        "checked": len(profiles),
        "updated": len(changed_profiles),
        "online": online_count,
        "offline": offline_count,
    }
