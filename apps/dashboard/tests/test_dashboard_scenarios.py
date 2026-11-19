from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.dashboard.models import DashboardLayout
from apps.dashboard.services.default_layout import DEFAULT_DASHBOARD_LAYOUT
from apps.dashboard.widgets.registry import WidgetRegistry


class DashboardScenarioTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.staff_user = user_model.objects.create_user(
            email="dashboard-admin@example.com",
            name="Dashboard Admin",
            password="pass1234",
            is_staff=True,
        )
        self.client.force_login(self.staff_user)

    def test_dashboard_index_accessible_for_staff(self):
        response = self.client.get(reverse("admin:dashboard_index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Dashboard")

    def test_widget_data_invalid_key_returns_404(self):
        response = self.client.get(reverse("admin:dashboard_widget_data", args=["not_real"]))
        self.assertEqual(response.status_code, 404)
        self.assertJSONEqual(response.content, {"ok": False, "error": "Widget not found"})

    def test_widget_data_valid_key_returns_html_and_payload(self):
        response = self.client.get(reverse("admin:dashboard_widget_data", args=["leads_created"]))
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["widget_key"], "leads_created")
        self.assertIn("html", payload)
        self.assertIn("data", payload)
        self.assertIn("total", payload["data"])

    def test_layout_put_persists_and_get_returns_saved_values(self):
        save_response = self.client.put(
            reverse("admin:dashboard_layout"),
            data='{"layout_json":[{"id":"leads_created","x":0,"y":0,"w":4,"h":2}],"widget_visibility":{"leads_created":true}}',
            content_type="application/json",
        )
        self.assertEqual(save_response.status_code, 200)
        self.assertEqual(save_response.json(), {"ok": True})

        layout = DashboardLayout.objects.get(user=self.staff_user)
        self.assertEqual(len(layout.layout_json), 1)
        self.assertEqual(layout.widget_visibility.get("leads_created"), True)

        get_response = self.client.get(reverse("admin:dashboard_layout"))
        self.assertEqual(get_response.status_code, 200)
        payload = get_response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["layout_json"][0]["id"], "leads_created")

    def test_layout_put_rejects_invalid_shape(self):
        response = self.client.put(
            reverse("admin:dashboard_layout"),
            data='{"layout_json":"bad","widget_visibility":{}}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["ok"], False)

    def test_layout_reset_deletes_saved_layout(self):
        DashboardLayout.objects.create(
            user=self.staff_user,
            layout_json=[{"id": "leads_created", "x": 1, "y": 1, "w": 2, "h": 2}],
            widget_visibility={"leads_created": True},
        )
        response = self.client.post(reverse("admin:dashboard_layout_reset"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertFalse(DashboardLayout.objects.filter(user=self.staff_user).exists())

    def test_widget_registry_contains_required_widgets(self):
        keys = set(WidgetRegistry.validate_key(k) for k in [
            "leads_created",
            "leads_pending_first_call",
            "avg_logged_in_time",
            "leads_claimed",
            "account_open",
            "total_unique_followup",
            "agent_call_metrics",
            "ftd_metrics",
        ])
        self.assertEqual(keys, {True})

    def test_saved_visibility_all_false_falls_back_to_default_visible(self):
        DashboardLayout.objects.create(
            user=self.staff_user,
            layout_json=[{"id": "leads_created", "x": 0, "y": 0, "w": 4, "h": 2}],
            widget_visibility={key: False for key in DEFAULT_DASHBOARD_LAYOUT["visibility"].keys()},
        )
        response = self.client.get(reverse("admin:dashboard_index"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["layout"]["visibility"]["leads_created"])

    def test_saved_layout_with_bad_coordinates_does_not_break_dashboard(self):
        DashboardLayout.objects.create(
            user=self.staff_user,
            layout_json=[{"id": "leads_created", "x": None, "y": "bad", "w": 0, "h": None}],
            widget_visibility={"leads_created": True},
        )
        response = self.client.get(reverse("admin:dashboard_index"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-widget-key="leads_created"')

    def test_saved_filters_endpoints(self):
        import json

        # 1. List is empty initially
        response = self.client.get(reverse("admin:dashboard_saved_filters"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["filters"], [])

        # 2. Create saved filter
        create_payload = {
            "name": "Test Preset",
            "filters": {
                "date_preset": "custom",
                "date_from": "2026-06-01",
                "date_to": "2026-06-05",
                "source": ["1", "2"],
            }
        }
        create_response = self.client.post(
            reverse("admin:dashboard_saved_filters"),
            data=json.dumps(create_payload),
            content_type="application/json",
        )
        self.assertEqual(create_response.status_code, 201)
        self.assertTrue(create_response.json()["ok"])
        filter_data = create_response.json()["filter"]
        self.assertEqual(filter_data["name"], "Test Preset")
        self.assertEqual(filter_data["filters"]["date_from"], "2026-06-01")

        # 3. List contains the created filter
        list_response = self.client.get(reverse("admin:dashboard_saved_filters"))
        self.assertEqual(list_response.status_code, 200)
        self.assertEqual(len(list_response.json()["filters"]), 1)
        self.assertEqual(list_response.json()["filters"][0]["name"], "Test Preset")

        # 4. Delete saved filter
        filter_id = filter_data["id"]
        delete_response = self.client.post(
            reverse("admin:dashboard_saved_filter_delete", args=[filter_id])
        )
        self.assertEqual(delete_response.status_code, 200)
        self.assertTrue(delete_response.json()["ok"])

        # 5. List is empty again
        list_response2 = self.client.get(reverse("admin:dashboard_saved_filters"))
        self.assertEqual(list_response2.status_code, 200)
        self.assertEqual(list_response2.json()["filters"], [])

    def test_leads_pending_first_call_ignores_null_lead_id_calls(self):
        from apps.dashboard.widgets.leads_pending_first_call import LeadsPendingFirstCallWidget
        from apps.leads.models import Lead, LeadCall

        # Create a lead with no calls
        lead = Lead.objects.create(name="Test Lead", status="New")
        # Create a LeadCall with call_connected=True but lead_id=None
        LeadCall.objects.create(call_connected=True, lead=None)

        # A staff user with no role group sees no leads by design (RoleScopingMixin fails closed),
        # so check the count as a superuser, who sees every lead.
        superuser = get_user_model().objects.create_superuser(
            email="dashboard-super@example.com", name="Dashboard Super", password="pass1234"
        )
        widget = LeadsPendingFirstCallWidget()
        data = widget.get_data({}, superuser)
        self.assertEqual(data["total"], 1)
        # And the role-less staff user still sees nothing.
        self.assertEqual(widget.get_data({}, self.staff_user)["total"], 0)


