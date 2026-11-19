from django.db.models import Count

from apps.dashboard.widgets.base import AbstractDashboardWidget
from apps.dashboard.widgets.mixins import RoleScopingMixin
from apps.leads.models import Lead


class AccountOpenWidget(AbstractDashboardWidget, RoleScopingMixin):
    key = "account_open"
    label = "Account Open"
    description = "Leads with opened account in selected window"

    def get_data(self, filters: dict, user) -> dict:
        queryset = self.scope_lead_queryset(
            Lead.objects.filter(account_open_date__isnull=False),
            user,
            "assigned_to",
        )
        date_from = filters.get("date_from")
        date_to = filters.get("date_to")
        if date_from:
            queryset = queryset.filter(account_open_date__date__gte=date_from)
        if date_to:
            queryset = queryset.filter(account_open_date__date__lte=date_to)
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
