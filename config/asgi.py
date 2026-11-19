import os

from django.conf import settings
from django.contrib.staticfiles.handlers import ASGIStaticFilesHandler
from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

django_asgi_app = get_asgi_application()
http_asgi_app = ASGIStaticFilesHandler(django_asgi_app) if settings.DEBUG else django_asgi_app

try:
    from channels.auth import AuthMiddlewareStack
    from channels.routing import ProtocolTypeRouter, URLRouter

    from apps.notifications.routing import websocket_urlpatterns
    from apps.ftd_bonus.routing import websocket_urlpatterns as ftd_websocket_urlpatterns
except Exception:
    application = http_asgi_app
else:
    application = ProtocolTypeRouter(
        {
            "http": http_asgi_app,
            "websocket": AuthMiddlewareStack(URLRouter(websocket_urlpatterns + ftd_websocket_urlpatterns)),
        }
    )
