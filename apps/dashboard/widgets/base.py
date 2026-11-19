from django.template.loader import render_to_string


class AbstractDashboardWidget:
    key = ""
    label = ""
    description = ""
    icon = "dashboard"
    default_width = 3
    default_height = 2
    min_width = 1
    min_height = 1
    template_name = "admin/dashboard/widgets/kpi_card.html"

    def get_data(self, filters: dict, user) -> dict:
        raise NotImplementedError

    def render_html(self, data: dict) -> str:
        return render_to_string(self.template_name, {"widget": self, "data": data})

    @property
    def registry_config(self):
        return {
            "key": self.key,
            "label": self.label,
            "description": self.description,
            "icon": self.icon,
            "default_width": self.default_width,
            "default_height": self.default_height,
            "min_width": self.min_width,
            "min_height": self.min_height,
        }
