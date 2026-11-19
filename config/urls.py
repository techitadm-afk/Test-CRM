from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from config.health import healthz

urlpatterns = [
    path("healthz", healthz),
    path("admin/", admin.site.urls),
    path("webhooks/", include("apps.integrations.urls")),
    path("", include("apps.leads.urls")),
    path("notifications/", include("apps.notifications.urls")),
    path("utils/", include("apps.utils.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

