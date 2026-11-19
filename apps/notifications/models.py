from django.conf import settings
from django.db import models


class Notification(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    type = models.CharField(max_length=32, db_index=True)
    action = models.CharField(max_length=32, db_index=True)
    reference_id = models.PositiveBigIntegerField(db_index=True)
    title = models.CharField(max_length=255)
    message = models.TextField(blank=True, default="")
    extra_data = models.JSONField(default=dict, blank=True)
    is_cleared = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("-created_at", "-id")
        indexes = [
            models.Index(fields=["user", "is_cleared", "created_at"]),
            models.Index(fields=["type", "action", "reference_id"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "type", "action", "reference_id"],
                condition=models.Q(is_cleared=False),
                name="notifications_unique_pending_action_per_reference",
            )
        ]

    def __str__(self) -> str:
        return f"{self.user_id}:{self.type}:{self.action}:{self.reference_id}"
