from apps.dashboard.widgets.base import AbstractDashboardWidget
from apps.dashboard.widgets.mixins import RoleScopingMixin
from apps.leads.models import LeadReminder


class TotalUniqueFollowUpWidget(AbstractDashboardWidget, RoleScopingMixin):
    key = "total_unique_followup"
    label = "Total Unique Follow Up"
    description = "Unique leads with triggered+completed reminders"

    def get_data(self, filters: dict, user) -> dict:
        reminders = LeadReminder.objects.filter(triggered_at__isnull=False, completed_at__isnull=False)
        date_from = filters.get("date_from")
        date_to = filters.get("date_to")
        if date_from:
            reminders = reminders.filter(created_at__date__gte=date_from)
        if date_to:
            reminders = reminders.filter(created_at__date__lte=date_to)

        visible_user_ids = filters.get("visible_user_ids")
        if visible_user_ids is not None:
            reminders = reminders.filter(created_by_id__in=visible_user_ids)
        reminders = self.apply_common_lead_filters(reminders, filters, "lead")

        return {"total": reminders.values("lead_id").distinct().count(), "label": self.label}
