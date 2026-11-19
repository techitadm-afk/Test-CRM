from __future__ import annotations
from django.db import transaction
import logging

from asgiref.sync import async_to_sync

logger = logging.getLogger(__name__)


def notify_group(*, group_name: str, payload: dict) -> bool:
    try:
        from channels.layers import get_channel_layer
    except Exception:
        return False

    channel_layer = get_channel_layer()
    if channel_layer is None:
        return False

    def send():
        try:
            async_to_sync(channel_layer.group_send)(
                group_name,
                {
                    "type": "notify",
                    "payload": payload,
                },
            )
        except Exception:
            logger.exception("Failed to dispatch websocket event to group=%s", group_name)

    try:
        transaction.on_commit(send)
        return True
    except Exception:
        logger.exception("Failed to schedule websocket dispatch to group=%s", group_name)
        return False
