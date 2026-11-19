from django.conf import settings
from django.db import models


class LiveReport(models.Model):
    class Meta:
        managed = False
        verbose_name = "Live Report"
        verbose_name_plural = "Live Report"

    def __str__(self) -> str:
        return "Live Report"


class HistoricalReport(models.Model):
    class Meta:
        managed = False
        verbose_name = "Historical Report"
        verbose_name_plural = "Historical Report"

    def __str__(self) -> str:
        return "Historical Report"


class ReportListPreference(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="report_list_preference",
    )
    report_key = models.CharField(max_length=50)
    columns = models.JSONField(default=list, blank=True)
    column_widths = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [["user", "report_key"]]
        indexes = [
            models.Index(fields=["user", "report_key"], name="reports_rlp_user_rep_idx"),
            models.Index(fields=["updated_at"], name="reports_rlp_updated_idx"),
        ]
