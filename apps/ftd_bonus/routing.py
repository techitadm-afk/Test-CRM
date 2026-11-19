from django.urls import path

from .consumers import FtdLeaderboardConsumer

websocket_urlpatterns = [path("ws/ftd-bonus/", FtdLeaderboardConsumer.as_asgi())]
