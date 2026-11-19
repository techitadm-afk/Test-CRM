from django.db import models
from django.utils import timezone

from apps.integrations.constants import WebhookSource, WebhookStatus


class WebhookEvent(models.Model):
    source = models.CharField(max_length=20, choices=WebhookSource.choices, db_index=True)
    lead_source = models.CharField(max_length=100, blank=True, db_index=True)
    mobile_number = models.CharField(max_length=20, blank=True, db_index=True)
    external_event_id = models.CharField(max_length=128, blank=True, db_index=True)
    idempotency_key = models.CharField(max_length=128, unique=True)
    payload = models.JSONField(default=dict, blank=True)
    received_at = models.DateTimeField(default=timezone.now, db_index=True)
    processed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    status = models.CharField(
        max_length=10,
        choices=WebhookStatus.choices,
        default=WebhookStatus.PENDING,
        db_index=True,
    )
    error_message = models.TextField(blank=True)

    class Meta:
        ordering = ("-received_at",)
        indexes = [
            models.Index(fields=["source", "received_at"]),
            models.Index(fields=["source", "lead_source"]),
            models.Index(fields=["source", "mobile_number"]),
            models.Index(fields=["source", "external_event_id"]),
            models.Index(fields=["status", "received_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.source}:{self.idempotency_key}"

# Create your models here.
