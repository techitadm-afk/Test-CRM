from datetime import datetime, time

from django.utils import timezone

from apps.dashboard.widgets.base import AbstractDashboardWidget
from apps.dashboard.widgets.mixins import RoleScopingMixin
from apps.leads.models import Lead, LeadCall


class LeadsPendingFirstCallWidget(AbstractDashboardWidget, RoleScopingMixin):
    key = "leads_pending_first_call"
    label = "Leads Pending First Call"
    description = "Leads with no connected call ever, excluding FTD"

    def get_data(self, filters: dict, user) -> dict:
        connected_ids = (
            LeadCall.objects.filter(call_connected=True, lead_id__isnull=False)
            .values_list("lead_id", flat=True)
            .distinct()
        )
        queryset = Lead.objects.exclude(status="FTD").exclude(id__in=connected_ids)
        queryset = self.scope_lead_queryset(queryset, user, "assigned_to")
        date_from = filters.get("date_from")
        date_to = filters.get("date_to")
        if date_from:
            start = timezone.make_aware(datetime.combine(date_from, time.min))
            queryset = queryset.filter(created_at__gte=start)
        if date_to:
            end = timezone.make_aware(datetime.combine(date_to, time.max))
            queryset = queryset.filter(created_at__lte=end)
        queryset = self.apply_common_lead_filters(queryset, filters)
        return {"total": queryset.count(), "label": self.label}
