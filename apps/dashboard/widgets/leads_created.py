from datetime import datetime, time

from django.db.models import Count
from django.utils import timezone

from apps.dashboard.widgets.base import AbstractDashboardWidget
from apps.dashboard.widgets.mixins import RoleScopingMixin
from apps.leads.models import Lead


class LeadsCreatedWidget(AbstractDashboardWidget, RoleScopingMixin):
    key = "leads_created"
    label = "Leads Created"
    description = "Total new leads in selected window"

    def get_data(self, filters: dict, user) -> dict:
        queryset = self.scope_lead_queryset(Lead.objects.all(), user, "assigned_to")
        date_from = filters.get("date_from")
        date_to = filters.get("date_to")
        if date_from:
            start = timezone.make_aware(datetime.combine(date_from, time.min))
            queryset = queryset.filter(created_at__gte=start)
        if date_to:
            end = timezone.make_aware(datetime.combine(date_to, time.max))
            queryset = queryset.filter(created_at__lte=end)
        queryset = self.apply_common_lead_filters(queryset, filters)
        total = queryset.count()
        breakdown = list(
            queryset.filter(source__isnull=False)
            .values("source__name")
            .annotate(count=Count("id", distinct=True))
            .order_by("-count")
        )
        return {
            "total": total,
            "breakdown": [{"source": row["source__name"], "count": row["count"]} for row in breakdown],
            "label": self.label,
        }
