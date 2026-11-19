import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.leads.constants import LeadStatus
from apps.leads.models import Lead, SavedLeadFilter


User = get_user_model()


class SavedLeadFilterAdminTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            email="saved-filters-admin@example.com",
            password="password",
            name="Saved Filters Admin",
        )
        self.other_user = User.objects.create_superuser(
            email="saved-filters-other@example.com",
            password="password",
            name="Saved Filters Other",
        )
        self.client.force_login(self.user)
        self.url = reverse("admin:leads_lead_saved_filters")

    def test_create_read_and_delete_saved_filter(self):
        Lead.objects.create(name="Warm Lead", mobile="9000000001", status=LeadStatus.OPEN)
        Lead.objects.create(name="Cold Lead", mobile="9000000002", status=LeadStatus.FOLLOW_UP)

        response = self.client.post(
            self.url,
            data=json.dumps(
                {
                    "name": "New leads",
                    "filter_rows": [
                        {"field": "status", "op": "exact", "value": LeadStatus.OPEN, "value2": ""},
                        {"field": "", "op": "", "value": "ignored"},
                    ],
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["filter"]["name"], "New leads")
        self.assertEqual(payload["filter"]["count"], 1)
        self.assertEqual(len(payload["filter"]["filter_rows"]), 1)

        saved_filter = SavedLeadFilter.objects.get(user=self.user)
        SavedLeadFilter.objects.create(
            user=self.other_user,
            name="Other user's filter",
            filter_rows=[{"field": "status", "op": "exact", "value": LeadStatus.FOLLOW_UP, "value2": ""}],
        )

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual([item["id"] for item in payload["filters"]], [saved_filter.id])
        self.assertEqual(payload["filters"][0]["count"], 1)

        response = self.client.post(
            reverse("admin:leads_lead_saved_filter_delete", args=[saved_filter.id]),
            data=json.dumps({}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertFalse(SavedLeadFilter.objects.filter(id=saved_filter.id).exists())

    def test_changelist_renders_saved_filter_url_as_json_string(self):
        response = self.client.get(reverse("admin:leads_lead_changelist"))

        self.assertContains(
            response,
            '<script id="lead-saved-filter-form-url" type="application/json">"/admin/leads/lead/saved-filters/"</script>',
            html=True,
        )

    def test_saved_filter_with_previous_agent(self):
        Lead.objects.create(name="Warm Lead", mobile="9000000001", status=LeadStatus.OPEN)

        response = self.client.post(
            self.url,
            data=json.dumps(
                {
                    "name": "Previous Agent Filter",
                    "filter_rows": [
                        {"field": "previous_agent", "op": "is_not_empty", "value": "", "value2": ""},
                    ],
                }
            ),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 201)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["filter"]["count"], 0)

