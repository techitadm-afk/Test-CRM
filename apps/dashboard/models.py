from django.conf import settings
from django.db import models


class DashboardLayout(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="dashboard_layout",
    )
    layout_json = models.JSONField(
        default=list,
        help_text="GridStack positions [{id,x,y,w,h}, ...]",
    )
    widget_visibility = models.JSONField(
        default=dict,
        help_text="{widget_key: bool}",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Dashboard"
        verbose_name_plural = "Dashboard"

    def __str__(self):
        return f"DashboardLayout({self.user_id})"


class SavedDashboardFilter(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="dashboard_saved_filters",
    )
    name = models.CharField(max_length=255)
    filters = models.JSONField(default=dict, help_text="Saved filters dictionary")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["user", "-created_at"]),
        ]

    def __str__(self):
        return f"SavedDashboardFilter<{self.user_id}: {self.name}>"


class FtdLeaderboardPage(DashboardLayout):
    class Meta:
        proxy = True
        verbose_name = "FTD LeaderBoard"
        verbose_name_plural = "FTD LeaderBoard"
