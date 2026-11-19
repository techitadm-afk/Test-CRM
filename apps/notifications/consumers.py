from __future__ import annotations

import logging

from asgiref.sync import sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from apps.main.services.presence_service import heartbeat, mark_connected, mark_disconnected

logger = logging.getLogger(__name__)


class AgentConsumer(AsyncJsonWebsocketConsumer):
    user_id: int | None = None
    group_name: str | None = None

    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close(code=4401)
            return

        self.user_id = int(user.id)
        self.group_name = f"agent_{self.user_id}"

        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()
        logger.info("PRESENCE_WS_CONNECTED user_id=%s channel=%s", self.user_id, self.channel_name)
        await sync_to_async(mark_connected, thread_sensitive=False)(self.user_id)

    async def disconnect(self, close_code):
        logger.info(
            "PRESENCE_WS_DISCONNECTED user_id=%s channel=%s close_code=%s",
            self.user_id,
            self.channel_name,
            close_code,
        )
        if self.user_id is not None:
            await sync_to_async(mark_disconnected, thread_sensitive=False)(self.user_id)

        if self.group_name:
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def receive_json(self, content, **kwargs):
        event_type = str((content or {}).get("type") or "").strip().lower()
        if event_type == "ping" and self.user_id is not None:
            logger.debug("PRESENCE_WS_PING user_id=%s", self.user_id)
            await sync_to_async(heartbeat, thread_sensitive=False)(self.user_id)
            await self.send_json({"type": "pong"})

    async def notify(self, event):
        payload = (event or {}).get("payload") or {}
        await self.send_json(payload)
