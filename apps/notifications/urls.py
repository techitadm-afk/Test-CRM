from django.urls import path

from apps.notifications.views import notification_list_view, notification_dismiss_view

urlpatterns = [
    path("list/", notification_list_view, name="notifications_list"),
    path("clear/<int:notification_id>/", notification_dismiss_view, name="notification_clear"),
]
