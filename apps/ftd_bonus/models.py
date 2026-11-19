from __future__ import annotations

from django.conf import settings
from django.db import models
from apps.main.models import Grade


class FtdBonusConfig(models.Model):
    name = models.CharField(max_length=128, default="Default")
    is_active = models.BooleanField(default=True, db_index=True)
    grade = models.ForeignKey(Grade, to_field="code", db_column="grade", on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    minimum_ftd_count = models.PositiveIntegerField(default=5)
    minimum_average_ftd_amount = models.DecimalField(max_digits=12, decimal_places=2, default=2500)
    conversion_ratio_threshold = models.DecimalField(max_digits=7, decimal_places=2, default=20)
    above_threshold_start_count = models.PositiveIntegerField(default=10)
    above_threshold_increment_amount = models.DecimalField(max_digits=12, decimal_places=2, default=500)
    slabs = models.JSONField(default=list, blank=True)
    cache_ttl_seconds = models.PositiveIntegerField(default=60)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-is_active", "id")

    def __str__(self):
        return self.name


class FtdDailyIncentive(models.Model):
    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="ftd_daily_incentives",
        limit_choices_to={"groups__name": "Agent"},
    )
    incentive_date = models.DateField(db_index=True)
    total_ftd = models.PositiveIntegerField(default=0)
    total_ftd_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    average_ftd_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    conversion_ratio = models.DecimalField(max_digits=7, decimal_places=2, default=0)
    incentive_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    agent_color_status = models.CharField(
        max_length=16,
        default="red",
        choices=(("red", "Red"), ("blue", "Blue"), ("green", "Green")),
        db_index=True,
    )
    locked_at = models.DateTimeField(null=True, blank=True)
    recalculated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-incentive_date", "-id")
        constraints = [
            models.UniqueConstraint(fields=["agent", "incentive_date"], name="ftd_daily_incentive_agent_date_uniq")
        ]
        indexes = [
            models.Index(fields=["incentive_date", "-incentive_amount"]),
            models.Index(fields=["agent", "incentive_date"]),
            models.Index(fields=["incentive_date", "agent_color_status", "-incentive_amount"]),
        ]
