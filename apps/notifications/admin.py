from django.contrib import admin
from unfold.admin import ModelAdmin

from .models import Notification


@admin.register(Notification)
class NotificationAdmin(ModelAdmin):
    list_display = (
        "id",
        "user",
        "type",
        "action",
        "reference_id",
        "title",
        "is_cleared",
        "created_at",
    )
    list_filter = ("type", "action", "is_cleared", "created_at")
    search_fields = ("user__email", "user__name", "title", "message", "reference_id")
    autocomplete_fields = ("user",)
    readonly_fields = ("created_at",)
