from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import patch

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import RequestFactory, TestCase

from apps.leads.admin import LeadAdmin
from apps.leads.constants import LeadStatus
from apps.leads.models import Lead, LeadCall
from apps.leads.services.calling import place_call_for_lead
from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Team
from apps.notifications.models import Notification
from apps.notifications.services.notification_service import create_lead_call_notification
from apps.utils.calling import PROVIDER_TIMEOUT_MESSAGE

User = get_user_model()


@dataclass
class _FakeCallResult:
    success: bool = True
    ref_id: str = "ref-123"
    message: str = "queued"
    raw: dict | None = None


class _FakeProvider:
    def place_click_to_call(self, *, agent_number: str, destination_number: str, caller_id: str):
        return _FakeCallResult(raw={"ok": True})


class PendingRemarkWorkflowTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.site = AdminSite()

        Group.objects.get_or_create(name="Agent")
        Group.objects.get_or_create(name="Manager")

        self.manager = User.objects.create_user(
            email="mgr@example.test", password="x", name="Mgr", is_staff=True
        )
        self.manager.groups.add(Group.objects.get(name="Manager"))

        self.team = Team.objects.create(name="Team A", manager=self.manager)
        self.agent = User.objects.create_user(
            email="agent@example.test", password="x", name="Agent", is_staff=True
        )
        self.agent.groups.add(Group.objects.get(name="Agent"))
        AgentProfile.objects.create(
            user=self.agent,
            agent_id="A-1",
            mobile="9876543210",
            team=self.team,
            is_online=True,
            grade_id=AgentProfile.Grade.G1_WFO,
        )

        self.source = AgentSource.objects.create(name="Web")
        self.language = AgentLanguage.objects.create(name="English")
        self.lead = Lead.objects.create(
            name="Lead One",
            mobile="8123456789",
            source=self.source,
            language=self.language,
            assigned_to=self.agent,
            assigned_team=self.team,
        )

    @patch("apps.leads.services.calling.get_calling_provider", return_value=_FakeProvider())
    def test_place_call_sets_remark_pending_and_creates_notification(self, _provider):
        call = place_call_for_lead(lead=self.lead, actor=self.agent)
        call.refresh_from_db()

        self.assertTrue(call.remark_pending)
        self.assertTrue(
            Notification.objects.filter(
                user=self.agent,
                type="lead",
                action="remark_pending",
                reference_id=self.lead.id,
                is_cleared=False,
            ).exists()
        )

    def test_call_and_remark_pending_notifications_can_overlap(self):
        create_lead_call_notification(user_id=self.agent.id, lead_id=self.lead.id)
        Notification.objects.create(
            user=self.agent,
            type="lead",
            action="remark_pending",
            reference_id=self.lead.id,
            title="Call Remark Pending",
            message="Please submit call remark before placing new calls",
            is_cleared=False,
        )

        pending = Notification.objects.filter(user=self.agent, reference_id=self.lead.id, is_cleared=False)
        self.assertTrue(pending.filter(action="call").exists())
        self.assertTrue(pending.filter(action="remark_pending").exists())

    @patch("apps.leads.services.calling.get_calling_provider", return_value=_FakeProvider())
    def test_followup_clears_only_remark_pending_notification(self, _provider):
        call = place_call_for_lead(lead=self.lead, actor=self.agent)
        call.status = LeadCall.Status.ANSWERED
        call.save(update_fields=["status"])
        create_lead_call_notification(user_id=self.agent.id, lead_id=self.lead.id)

        request = self.factory.post(
            f"/admin/leads/lead/{self.lead.id}/call-followup/",
            data={
                "call_id": call.id,
                "status": LeadStatus.OPEN,
                "remark": "completed call",
            },
            content_type="application/json",
        )
        request.user = self.agent

        admin = LeadAdmin(Lead, self.site)
        response = admin.call_followup_view(request, self.lead.id)
        self.assertEqual(response.status_code, 200)

        call.refresh_from_db()
        self.assertFalse(call.remark_pending)

        self.assertFalse(
            Notification.objects.filter(
                user=self.agent,
                action="remark_pending",
                reference_id=self.lead.id,
                is_cleared=False,
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                user=self.agent,
                action="call",
                reference_id=self.lead.id,
                is_cleared=False,
            ).exists()
        )

    @patch("apps.leads.services.calling.get_calling_provider", return_value=_FakeProvider())
    def test_followup_succeeds_even_if_call_is_queued_and_incomplete(self, _provider):
        call = place_call_for_lead(lead=self.lead, actor=self.agent)
        # call.status is QUEUED and ended_at is None
        request = self.factory.post(
            f"/admin/leads/lead/{self.lead.id}/call-followup/",
            data={
                "call_id": call.id,
                "status": LeadStatus.OPEN,
                "remark": "incomplete call remark",
            },
            content_type="application/json",
        )
        request.user = self.agent

        admin = LeadAdmin(Lead, self.site)
        response = admin.call_followup_view(request, self.lead.id)
        self.assertEqual(response.status_code, 200)

        call.refresh_from_db()
        self.assertFalse(call.remark_pending)
        self.assertEqual(call.call_remark, "incomplete call remark")
        self.assertFalse(
            Notification.objects.filter(
                user=self.agent,
                action="remark_pending",
                reference_id=self.lead.id,
                is_cleared=False,
            ).exists()
        )

    def test_place_call_view_blocks_when_pending_remark_exists(self):
        Notification.objects.create(
            user=self.agent,
            type="lead",
            action="remark_pending",
            reference_id=self.lead.id,
            title="Call Remark Pending",
            message="Please submit call remark before placing new calls",
            is_cleared=False,
        )

        request = self.factory.post(f"/admin/leads/lead/{self.lead.id}/place-call/")
        request.user = self.agent

        admin = LeadAdmin(Lead, self.site)
        response = admin.place_call_view(request, self.lead.id)

        self.assertEqual(response.status_code, 400)
        self.assertIn(b'"blocked": true', response.content)

    @patch("apps.leads.admin.place_call_for_lead", side_effect=TimeoutError("The read operation timed out"))
    def test_place_call_view_returns_retry_message_on_timeout(self, _place_call):
        request = self.factory.post(f"/admin/leads/lead/{self.lead.id}/place-call/")
        request.user = self.agent

        admin = LeadAdmin(Lead, self.site)
        response = admin.place_call_view(request, self.lead.id)

        self.assertEqual(response.status_code, 502)
        self.assertIn(PROVIDER_TIMEOUT_MESSAGE.encode(), response.content)

