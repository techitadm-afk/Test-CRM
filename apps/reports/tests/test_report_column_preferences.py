import json
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from apps.reports.admin import reports_view
from apps.reports.models import ReportListPreference
from apps.reports.registry import AGENT_SUMMARY, ATTEMPT_DISTRIBUTION, HISTORICAL_SUMMARY, REPORTS

User = get_user_model()


class ReportColumnPreferencesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            email="admin@example.com",
            name="Admin",
            password="password123",
        )
        self.client = Client()
        self.client.force_login(self.user)
        self.pref_url = reverse("admin:reports_report_column_preferences")
        self.reports_url = reverse("admin:reports_index")

    def test_model_column_widths_default(self):
        pref = ReportListPreference.objects.create(
            user=self.user,
            report_key=AGENT_SUMMARY,
            columns=["sno", "agent_name"],
        )
        self.assertEqual(pref.column_widths, {})

    def test_sanitize_column_widths(self):
        # Normal valid values
        raw = {"agent_name": 200, "talktime": 150}
        sanitized = reports_view._sanitize_column_widths(raw, AGENT_SUMMARY)
        self.assertEqual(sanitized, {"agent_name": 200, "talktime": 150})

        # Clamping minimum (60) and maximum (1000)
        raw_bounds = {"agent_name": 20, "talktime": 5000}
        sanitized_bounds = reports_view._sanitize_column_widths(raw_bounds, AGENT_SUMMARY)
        self.assertEqual(sanitized_bounds, {"agent_name": 60, "talktime": 1000})

        # Filter out invalid keys
        raw_invalid = {"non_existent_field": 200, "agent_name": 180}
        sanitized_invalid = reports_view._sanitize_column_widths(raw_invalid, AGENT_SUMMARY)
        self.assertEqual(sanitized_invalid, {"agent_name": 180})

        # Non-dict values
        self.assertEqual(reports_view._sanitize_column_widths(None, AGENT_SUMMARY), {})
        self.assertEqual(reports_view._sanitize_column_widths("invalid", AGENT_SUMMARY), {})

    def test_user_column_widths_retrieval(self):
        # Default when no preference exists
        widths = reports_view._user_column_widths(
            type("Request", (), {"user": self.user})(), AGENT_SUMMARY
        )
        self.assertEqual(widths, {})

        # When preference exists
        ReportListPreference.objects.create(
            user=self.user,
            report_key=AGENT_SUMMARY,
            columns=["agent_name", "talktime"],
            column_widths={"agent_name": 250, "talktime": 120},
        )
        widths = reports_view._user_column_widths(
            type("Request", (), {"user": self.user})(), AGENT_SUMMARY
        )
        self.assertEqual(widths, {"agent_name": 250, "talktime": 120})

    def test_column_preferences_save_columns_and_widths(self):
        payload = {
            "report_key": AGENT_SUMMARY,
            "columns": ["sno", "agent_name", "talktime"],
            "column_widths": {"agent_name": 220, "talktime": 140},
        }
        response = self.client.post(
            self.pref_url,
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data.get("ok"))
        self.assertEqual(data.get("column_widths"), {"agent_name": 220, "talktime": 140})

        pref = ReportListPreference.objects.get(user=self.user, report_key=AGENT_SUMMARY)
        self.assertEqual(pref.column_widths, {"agent_name": 220, "talktime": 140})
        self.assertIn("agent_name", pref.columns)

    def test_column_preferences_autosave_widths_only(self):
        # First create an initial preference with custom columns
        ReportListPreference.objects.create(
            user=self.user,
            report_key=HISTORICAL_SUMMARY,
            columns=["agent_name", "average_calls", "average_talktime"],
            column_widths={"agent_name": 180},
        )

        # Send autosave payload with only column_widths
        payload = {
            "report_key": HISTORICAL_SUMMARY,
            "column_widths": {"agent_name": 300, "average_calls": 110},
        }
        response = self.client.post(
            self.pref_url,
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data.get("ok"))
        self.assertEqual(data.get("column_widths"), {"agent_name": 300, "average_calls": 110})

        pref = ReportListPreference.objects.get(user=self.user, report_key=HISTORICAL_SUMMARY)
        # Verify columns were preserved while widths were updated
        self.assertEqual(pref.columns, ["agent_name", "average_calls", "average_talktime"])
        self.assertEqual(pref.column_widths, {"agent_name": 300, "average_calls": 110})

    def test_column_preferences_reset(self):
        ReportListPreference.objects.create(
            user=self.user,
            report_key=AGENT_SUMMARY,
            columns=["agent_name", "talktime"],
            column_widths={"agent_name": 250},
        )

        payload = {"report_key": AGENT_SUMMARY, "reset": True}
        response = self.client.post(
            self.pref_url,
            data=json.dumps(payload),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data.get("ok"))
        self.assertTrue(data.get("is_default"))
        self.assertEqual(data.get("column_widths"), {})

        self.assertFalse(
            ReportListPreference.objects.filter(
                user=self.user, report_key=AGENT_SUMMARY
            ).exists()
        )

    def test_report_independence(self):
        # Save widths on Live Report (agent_summary)
        self.client.post(
            self.pref_url,
            data=json.dumps({
                "report_key": AGENT_SUMMARY,
                "column_widths": {"agent_name": 200},
            }),
            content_type="application/json",
        )

        # Save widths on Historical Report (historical_summary)
        self.client.post(
            self.pref_url,
            data=json.dumps({
                "report_key": HISTORICAL_SUMMARY,
                "column_widths": {"agent_name": 350},
            }),
            content_type="application/json",
        )

        pref_live = ReportListPreference.objects.get(user=self.user, report_key=AGENT_SUMMARY)
        pref_hist = ReportListPreference.objects.get(user=self.user, report_key=HISTORICAL_SUMMARY)

        self.assertEqual(pref_live.column_widths, {"agent_name": 200})
        self.assertEqual(pref_hist.column_widths, {"agent_name": 350})

    def test_reports_view_renders_widths_script(self):
        ReportListPreference.objects.create(
            user=self.user,
            report_key=AGENT_SUMMARY,
            columns=["agent_name", "talktime"],
            column_widths={"agent_name": 280, "talktime": 160},
        )
        response = self.client.get(f"{self.reports_url}?report={AGENT_SUMMARY}")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="report-column-widths-data"')
        self.assertEqual(
            json.loads(response.context["selected_column_widths_json"]),
            {"agent_name": 280, "talktime": 160}
        )
        self.assertTrue(response.context.get("has_custom_columns"))
