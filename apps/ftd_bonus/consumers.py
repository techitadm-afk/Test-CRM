from channels.generic.websocket import AsyncJsonWebsocketConsumer


class FtdLeaderboardConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close(code=4401)
            return
        await self.channel_layer.group_add("ftd_leaderboard", self.channel_name)
        await self.accept()

    async def disconnect(self, close_code):
        await self.channel_layer.group_discard("ftd_leaderboard", self.channel_name)

    async def notify(self, event):
        await self.send_json(event.get("payload") or {})
