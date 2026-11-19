from django.db import connections
from django.db.utils import OperationalError
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from apps.utils.redis_client import get_redis_connection, reset_redis_connection


@require_GET
def healthz(request):
    """Liveness check used by Docker and by deploy.sh: database AND Redis must answer."""
    try:
        with connections["default"].cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except OperationalError:
        return JsonResponse({"ok": False, "status": "db_unavailable"}, status=503)

    client = get_redis_connection()
    try:
        if client is None or not client.ping():
            raise ConnectionError("no redis connection")
    except Exception:
        reset_redis_connection()
        return JsonResponse({"ok": False, "status": "redis_unavailable"}, status=503)

    return JsonResponse({"ok": True, "status": "healthy"}, status=200)
