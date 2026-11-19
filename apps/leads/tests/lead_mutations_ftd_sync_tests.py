from datetime import date, datetime

from django.test import TestCase

from apps.leads.constants import LeadStage, LeadStatus
from apps.leads.models import Lead
from apps.leads.services.lead_mutations import create_or_update_lead, update_ftd_by_mobile
from apps.main.models import AgentSource


class LeadMutationsFtdSyncTests(TestCase):
    def setUp(self):
        AgentSource.objects.get_or_create(name="Meta")

    def test_create_or_update_existing_lead_with_ftd_amount_forces_ftd_state(self):
        lead = Lead.objects.create(
            mobile="9999990001",
            source=AgentSource.objects.get(name="Meta"),
            stage=LeadStage.PROGRESS,
            status=LeadStatus.OPEN,
            is_assignable=True,
        )

        create_or_update_lead(
            mobile=lead.mobile,
            source="Meta",
            data={"ftd_amount": "1000", "ftd_date": "2026-05-20"},
        )

        lead.refresh_from_db()
        self.assertEqual(lead.stage, LeadStage.STOP)
        self.assertEqual(lead.status, LeadStatus.FTD)
        self.assertFalse(lead.is_assignable)
        self.assertEqual(str(lead.ftd_amount), "1000.00")
        self.assertEqual(lead.ftd_date.date(), date(2026, 5, 20))

    def test_update_ftd_by_mobile_forces_ftd_state(self):
        lead = Lead.objects.create(
            mobile="9999990002",
            source=AgentSource.objects.get(name="Meta"),
            stage=LeadStage.START,
            status=LeadStatus.OPEN,
            is_assignable=True,
        )

        update_ftd_by_mobile(
            mobile=lead.mobile,
            source="Meta",
            data={"ftd_amount": "501", "ftd_date": "2026-05-20"},
        )

        lead.refresh_from_db()
        self.assertEqual(lead.stage, LeadStage.STOP)
        self.assertEqual(lead.status, LeadStatus.FTD)
        self.assertFalse(lead.is_assignable)
        self.assertEqual(str(lead.ftd_amount), "501.00")
        self.assertEqual(lead.ftd_date.date(), date(2026, 5, 20))
