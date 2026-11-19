from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from apps.dashboard.widgets.ftd_metrics import FTDMetricsWidget
from apps.leads.models import Lead, LeadAssignment
from apps.testing.factories import (
    AgentUserFactory,
    LeadAssignmentFactory,
    LeadFactory,
    UserFactory,
)


class FTDMetricsWidgetTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.admin_user = user_model.objects.create_user(
            email="admin@example.com",
            name="Admin User",
            password="pass1234",
            is_staff=True,
            is_superuser=True,
        )
        self.agent_user = AgentUserFactory()

    def test_same_day_ftd_metrics_use_assignment_date(self):
        """Verify that same day FTD count and amount are calculated using assignment date,
        rather than lead creation date.
        """
        now = timezone.now()
        yesterday = now - timedelta(days=1)
        two_days_ago = now - timedelta(days=2)

        # Case 1: Lead created 2 days ago, assigned today, FTD date today.
        # This is a Same Day FTD (active assignment date == FTD date).
        lead_a = LeadFactory(
            created_at=two_days_ago,
            ftd_amount=Decimal("150.00"),
            ftd_date=now,
            assigned_to=self.agent_user,
        )
        # Note: LeadFactory uses auto_now_add, so we force-update created_at in DB
        Lead.objects.filter(id=lead_a.id).update(created_at=two_days_ago)
        LeadAssignment.objects.create(
            lead=lead_a,
            agent=self.agent_user,
            assigned_at=now,
            is_active=True,
        )

        # Case 2: Lead created today, assigned yesterday, FTD date today.
        # This is NOT a Same Day FTD (active assignment date != FTD date).
        lead_b = LeadFactory(
            created_at=now,
            ftd_amount=Decimal("200.00"),
            ftd_date=now,
            assigned_to=self.agent_user,
        )
        la_b = LeadAssignment.objects.create(
            lead=lead_b,
            agent=self.agent_user,
            is_active=True,
        )
        LeadAssignment.objects.filter(id=la_b.id).update(assigned_at=yesterday)

        # Case 3: Lead created today, assigned today, FTD date today.
        # This is a Same Day FTD.
        lead_c = LeadFactory(
            created_at=now,
            ftd_amount=Decimal("300.00"),
            ftd_date=now,
            assigned_to=self.agent_user,
        )
        LeadAssignment.objects.create(
            lead=lead_c,
            agent=self.agent_user,
            assigned_at=now,
            is_active=True,
        )

        # Case 4: Lead has no active assignment (auto FTD), FTD date today.
        # This is NOT a Same Day FTD (never assigned).
        lead_d = LeadFactory(
            created_at=now,
            ftd_amount=Decimal("500.00"),
            ftd_date=now,
            assigned_to=None,
        )

        # Invoke the widget
        widget = FTDMetricsWidget()
        data = widget.get_data({}, self.admin_user)
        metrics = data["metrics"]

        # Assertions
        # Total FTD leads: lead_a (150), lead_b (200), lead_c (300), lead_d (500) = 4 leads
        self.assertEqual(metrics["total_ftd_count"], 4)
        self.assertEqual(metrics["total_ftd_amount"], 1150.0)

        # Auto FTD leads: lead_d = 1 lead (500)
        self.assertEqual(metrics["auto_ftd_count"], 1)
        self.assertEqual(metrics["auto_ftd_amount"], 500.0)

        # Same Day FTD: lead_a (150), lead_c (300) = 2 leads (450)
        self.assertEqual(metrics["same_day_ftd_count"], 2)
        self.assertEqual(metrics["same_day_ftd_amount"], 450.0)



        # Average FTD: 1150 / 4 = 287.5
        self.assertEqual(metrics["avg_ftd_amount"], 287.5)
