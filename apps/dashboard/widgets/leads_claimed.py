from django.db.models import Count, F
from django.db.models.functions import TruncDate

from apps.dashboard.widgets.base import AbstractDashboardWidget
from apps.dashboard.widgets.mixins import RoleScopingMixin
from apps.leads.models import Lead, LeadCall, LeadAssignment


class LeadsClaimedWidget(AbstractDashboardWidget, RoleScopingMixin):
    key = "leads_claimed"
    label = "Leads Claimed"
    description = "Unique leads with a connected call"

    def get_data(self, filters: dict, user) -> dict:
        # Determine claimed leads using the same logic as the historical report.
        # A lead is considered claimed if it has a connected call on the same day
        # as it was assigned within the selected date window.
        date_from = filters.get("date_from")
        date_to = filters.get("date_to")
        # Build assignment queryset within date range
        assignments_qs = LeadAssignment.objects.exclude(deactivation_reason="language_mismatch")
        if date_from:
            assignments_qs = assignments_qs.filter(assigned_at__date__gte=date_from)
        if date_to:
            assignments_qs = assignments_qs.filter(assigned_at__date__lte=date_to)
        # Annotate the assignment date and ensure there is a connected call on that date
        claimed_assignments = (
            assignments_qs.filter(
                lead__calls__call_connected=True,
            )
            .annotate(assigned_date=TruncDate("assigned_at"))
            .filter(lead__calls__placed_at__date=F("assigned_date"))
            .values_list("lead_id", flat=True)
            .distinct()
        )
        queryset = self.scope_lead_queryset(
            Lead.objects.filter(id__in=claimed_assignments),
            user,
            "assigned_to",
        )
        # Apply any additional filters (source etc.)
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
