from datetime import date
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from django.urls import reverse

from django.contrib.auth.models import Group
from apps.dashboard.widgets.account_open import AccountOpenWidget
from apps.leads.models import Lead
from apps.main.models import AgentSource

User = get_user_model()


class AccountOpenWidgetTests(TestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser(
            email="admin@example.com",
            name="Super Admin",
            password="pass",
        )
        self.agent = User.objects.create_user(
            email="agent@example.com",
            name="Test Agent",
            password="pass",
            is_staff=True,
        )
        agent_group, _ = Group.objects.get_or_create(name="Agent")
        self.agent.groups.add(agent_group)

        self.source_fb = AgentSource.objects.create(name="Facebook")
        self.source_google = AgentSource.objects.create(name="Google")

        # Today's date for consistent testing
        self.today = date.today()
        today_dt = timezone.now()
        yesterday_dt = today_dt - timezone.timedelta(days=1)

        # Lead 1: Account opened today, source Facebook, assigned to agent
        self.lead1 = Lead.objects.create(
            name="Lead 1",
            mobile="9876543210",
            account_open_date=today_dt,
            source=self.source_fb,
            assigned_to=self.agent,
        )

        # Lead 2: Account opened today, source Google, assigned to superuser
        self.lead2 = Lead.objects.create(
            name="Lead 2",
            mobile="9876543211",
            account_open_date=today_dt,
            source=self.source_google,
            assigned_to=self.superuser,
        )

        # Lead 3: Account opened yesterday, source Facebook, assigned to agent
        self.lead3 = Lead.objects.create(
            name="Lead 3",
            mobile="9876543212",
            account_open_date=yesterday_dt,
            source=self.source_fb,
            assigned_to=self.agent,
        )

        # Lead 4: No account opened
        self.lead4 = Lead.objects.create(
            name="Lead 4",
            mobile="9876543213",
            account_open_date=None,
            source=self.source_fb,
            assigned_to=self.agent,
        )

        self.widget = AccountOpenWidget()

    def test_widget_total_and_breakdown_for_superuser(self):
        filters = {
            "date_from": self.today,
            "date_to": self.today,
        }
        data = self.widget.get_data(filters, self.superuser)

        self.assertEqual(data["label"], "Account Open")
        self.assertEqual(data["total"], 2)  # lead1 and lead2
        self.assertEqual(len(data["breakdown"]), 2)

        # Breakdown items should match sources
        sources_in_breakdown = {item["source"]: item["count"] for item in data["breakdown"]}
        self.assertEqual(sources_in_breakdown.get("Facebook"), 1)
        self.assertEqual(sources_in_breakdown.get("Google"), 1)

    def test_widget_date_filtering(self):
        yesterday = self.today - timezone.timedelta(days=1)
        filters = {
            "date_from": yesterday,
            "date_to": self.today,
        }
        data = self.widget.get_data(filters, self.superuser)

        self.assertEqual(data["total"], 3)  # lead1, lead2, lead3

        sources_in_breakdown = {item["source"]: item["count"] for item in data["breakdown"]}
        self.assertEqual(sources_in_breakdown.get("Facebook"), 2)
        self.assertEqual(sources_in_breakdown.get("Google"), 1)

    def test_widget_role_scoping_for_agent(self):
        filters = {
            "date_from": self.today,
            "date_to": self.today,
        }
        # Agent should only see leads assigned to them (lead1)
        data = self.widget.get_data(filters, self.agent)

        self.assertEqual(data["total"], 1)
        self.assertEqual(len(data["breakdown"]), 1)
        self.assertEqual(data["breakdown"][0]["source"], "Facebook")
        self.assertEqual(data["breakdown"][0]["count"], 1)

    def test_widget_data_endpoint(self):
        self.client.force_login(self.superuser)
        url = reverse("admin:dashboard_widget_data", args=["account_open"])
        response = self.client.get(url, {"date_from": str(self.today), "date_to": str(self.today)})

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["widget_key"], "account_open")
        self.assertIn("html", payload)
        self.assertEqual(payload["data"]["total"], 2)
