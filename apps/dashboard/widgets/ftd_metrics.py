from decimal import Decimal

from django.db.models import DecimalField, F, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce, TruncDate

from apps.dashboard.widgets.base import AbstractDashboardWidget
from apps.dashboard.widgets.mixins import RoleScopingMixin
from apps.ftd_bonus.services import compute_for_agent
from apps.leads.models import Lead, LeadAssignment


class FTDMetricsWidget(AbstractDashboardWidget, RoleScopingMixin):
    key = "ftd_metrics"
    label = "FTD Metrics"
    description = "FTD count and amount insights"
    default_width = 6
    default_height = 3
    template_name = "admin/dashboard/widgets/kpi_table.html"

    def get_data(self, filters: dict, user) -> dict:
        ftd_leads = self.scope_lead_queryset(
            Lead.objects.filter(ftd_amount__isnull=False, ftd_date__isnull=False),
            user,
            "assigned_to",
        )
        date_from = filters.get("date_from")
        date_to = filters.get("date_to")
        if date_from:
            ftd_leads = ftd_leads.filter(ftd_date__date__gte=date_from)
        if date_to:
            ftd_leads = ftd_leads.filter(ftd_date__date__lte=date_to)
        ftd_leads = self.apply_common_lead_filters(ftd_leads, filters)

        auto_ftd = ftd_leads.filter(assigned_to__isnull=True)
        active_assignment_subquery = (
            LeadAssignment.objects.filter(lead_id=OuterRef("pk"), is_active=True).order_by("-assigned_at", "-id")
        )
        same_day = ftd_leads.annotate(
            assignment_dt=Subquery(active_assignment_subquery.values("assigned_at")[:1])
        ).annotate(
            assignment_date_only=TruncDate("assignment_dt"),
            ftd_date_only=TruncDate("ftd_date"),
        ).filter(assignment_date_only=F("ftd_date_only"))

        total_count = ftd_leads.count()
        amount_field = DecimalField(max_digits=12, decimal_places=2)
        total_amount = ftd_leads.aggregate(
            v=Coalesce(Sum("ftd_amount"), Value(Decimal("0.00")), output_field=amount_field)
        )["v"]
        auto_count = auto_ftd.count()
        auto_amount = auto_ftd.aggregate(
            v=Coalesce(Sum("ftd_amount"), Value(Decimal("0.00")), output_field=amount_field)
        )["v"]
        same_day_count = same_day.count()
        same_day_amount = same_day.aggregate(
            v=Coalesce(Sum("ftd_amount"), Value(Decimal("0.00")), output_field=amount_field)
        )["v"]
        bonus = compute_for_agent(user)

        metrics = {
            "auto_ftd_count": auto_count,
            "total_ftd_count": total_count,
            "auto_ftd_amount": float(auto_amount or 0),
            "total_ftd_amount": float(total_amount or 0),
            "avg_ftd_amount": round(float(total_amount or 0) / total_count, 2) if total_count else 0,
            "same_day_ftd_count": same_day_count,
            "same_day_ftd_amount": float(same_day_amount or 0),
            "incentive": float(bonus.incentive_amount),
            "conversion_ratio": float(bonus.conversion_ratio)
        }
        return {"metrics": metrics, "label": self.label}
