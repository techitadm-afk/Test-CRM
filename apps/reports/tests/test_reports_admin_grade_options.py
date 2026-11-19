from django.test import RequestFactory, TestCase

from apps.main.models import Grade
from apps.reports.admin import AGENT_SUMMARY, ReportsAdminView


class ReportsAdminGradeOptionsTests(TestCase):
    def test_grade_filter_options_are_dynamic_from_grade_model(self):
        Grade.objects.create(code="G9_CUSTOM")
        request = RequestFactory().get("/admin/reports/")

        payload = ReportsAdminView()._dynamic_filter_options_payload(
            request=request,
            key=AGENT_SUMMARY,
            columns=["agent_grade"],
        )

        values = [row["value"] for row in payload["agent_grade"]]
        self.assertIn("G9_CUSTOM", values)
