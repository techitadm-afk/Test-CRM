from apps.dashboard.widgets.account_open import AccountOpenWidget
from apps.dashboard.widgets.agent_call_metrics import AgentCallMetricsWidget
from apps.dashboard.widgets.avg_logged_in_time import AvgLoggedInTimeWidget
from apps.dashboard.widgets.ftd_metrics import FTDMetricsWidget
from apps.dashboard.widgets.leads_claimed import LeadsClaimedWidget
from apps.dashboard.widgets.leads_created import LeadsCreatedWidget
from apps.dashboard.widgets.leads_pending_first_call import LeadsPendingFirstCallWidget
from apps.dashboard.widgets.total_unique_followup import TotalUniqueFollowUpWidget

WIDGET_REGISTRY = {
    "leads_created": LeadsCreatedWidget(),
    "leads_pending_first_call": LeadsPendingFirstCallWidget(),
    "avg_logged_in_time": AvgLoggedInTimeWidget(),
    "leads_claimed": LeadsClaimedWidget(),
    "account_open": AccountOpenWidget(),
    "total_unique_followup": TotalUniqueFollowUpWidget(),
    "agent_call_metrics": AgentCallMetricsWidget(),
    "ftd_metrics": FTDMetricsWidget(),
}


class WidgetRegistry:
    @classmethod
    def all_widgets(cls):
        return [widget.registry_config for widget in WIDGET_REGISTRY.values()]

    @classmethod
    def get_widget(cls, key):
        return WIDGET_REGISTRY.get(key)

    @classmethod
    def validate_key(cls, key):
        return key in WIDGET_REGISTRY
