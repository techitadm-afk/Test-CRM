from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, Client, override_settings
from django.urls import reverse
from django.utils import timezone as django_tz

from apps.integrations.constants import WebhookSource, WebhookStatus
from apps.integrations.models import WebhookEvent
from apps.integrations.services.processing import ingest_webhook_event, process_webhook_event
from apps.leads.models import CustomerLogin, CustomerLoginLead, Lead, LeadCall
from apps.leads.services.calling import place_call_for_lead
from apps.leads.services.lead_mutations import handle_customer_login_by_mobile, update_ftd_by_mobile
from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Grade, Team
from apps.notifications.models import Notification
from apps.notifications.services.notification_service import (
    create_customer_login_notification,
    clear_customer_login_notification,
)

User = get_user_model()


@override_settings(WEBHOOK_TOKEN="change-me")
class CustomerLoginTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email="manager@example.test",
            password="password",
            name="Manager",
        )
        self.manager.groups.add(Group.objects.get_or_create(name="Manager")[0])
        self.team = Team.objects.create(name="Login Test Team", manager=self.manager)

        self.agent = User.objects.create_user(
            email="agent@example.test",
            password="password",
            name="Agent",
        )
        self.agent.groups.add(Group.objects.get_or_create(name="Agent")[0])
        self.grade = Grade.objects.get_or_create(code=AgentProfile.Grade.G1_WFO)[0]
        self.agent_profile = AgentProfile.objects.create(
            user=self.agent,
            agent_id="agent123",
            mobile="9876543210",
            team=self.team,
            grade=self.grade,
        )
        self.source = AgentSource.objects.get_or_create(name="Meta")[0]
        self.language = AgentLanguage.objects.get_or_create(name="English")[0]
        self.client = Client()

    def test_customer_login_webhook_endpoint(self):
        lead = Lead.objects.create(
            name="Login Lead",
            mobile="9999990001",
            source=self.source,
            language=self.language,
            assigned_to=self.agent,
        )

        payload = {
            "event": {
                "id": "1078752000026992837",
                "mobile": "9999990001",
                "account_id": "67697",
                "login_date": 1738474628,
            }
        }

        url = reverse("webhook-customer-login-details")
        response = self.client.post(
            url,
            data=payload,
            content_type="application/json",
            HTTP_X_WEBHOOK_TOKEN="change-me",
        )

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data.get("received"))
        self.assertTrue(data.get("accepted"))

        # Check WebhookEvent
        event = WebhookEvent.objects.filter(source=WebhookSource.CUSTOMER_LOGIN, mobile_number="9999990001").first()
        self.assertIsNotNone(event)
        if event.status != WebhookStatus.SUCCESS:
            process_webhook_event(webhook_event_id=event.id)
            event.refresh_from_db()
        self.assertEqual(event.status, WebhookStatus.SUCCESS)

        # Check CustomerLogin record
        login_record = CustomerLogin.objects.filter(lead=lead).first()
        self.assertIsNotNone(login_record)
        self.assertEqual(login_record.agent, self.agent)
        self.assertEqual(login_record.account_id, "67697")

        # Check Lead account_id updated
        lead.refresh_from_db()
        self.assertEqual(lead.ark_account_id, "67697")

        # Check Notification created for assigned agent
        notification = Notification.objects.filter(user=self.agent, reference_id=lead.id).first()
        self.assertIsNotNone(notification)
        self.assertEqual(notification.title, "Customer Logged In")
        self.assertEqual(notification.action, "call")
        self.assertEqual(notification.extra_data.get("call_source"), "customer_login")

    def test_proxy_model_filtering(self):
        lead_a = Lead.objects.create(
            name="Lead A",
            mobile="9999990002",
            source=self.source,
            assigned_to=self.agent,
        )
        lead_b = Lead.objects.create(
            name="Lead B",
            mobile="9999990003",
            source=self.source,
            assigned_to=self.agent,
        )

        handle_customer_login_by_mobile(
            mobile=lead_a.mobile,
            data={
                "account_id": "acc-a",
                "login_date": "2026-06-12T12:00:00Z",
            },
            source=WebhookSource.CUSTOMER_LOGIN,
        )

        # CustomerLoginLead queryset contains only Lead A
        leads = list(CustomerLoginLead.objects.all())
        self.assertIn(lead_a, leads)
        self.assertNotIn(lead_b, leads)

        # Reassign Lead A to another agent
        other_agent = User.objects.create_user(
            email="other@example.test",
            password="password",
            name="Other Agent",
        )
        other_agent.groups.add(Group.objects.get_or_create(name="Agent")[0])
        lead_a.assigned_to = other_agent
        lead_a.save()

        # CustomerLogin is for self.agent, so Lead A no longer in other_agent's CustomerLoginLead
        leads_after = list(CustomerLoginLead.objects.all())
        self.assertNotIn(lead_a, leads_after)

    def test_six_hour_notification_throttle(self):
        lead = Lead.objects.create(
            name="Throttle Lead",
            mobile="9999990004",
            source=self.source,
            assigned_to=self.agent,
        )

        login_time_1 = django_tz.now() - timedelta(hours=10)
        handle_customer_login_by_mobile(
            mobile=lead.mobile,
            data={
                "account_id": "acc-throttle",
                "login_date": login_time_1.isoformat(),
            },
            source=WebhookSource.CUSTOMER_LOGIN,
        )

        notifs = Notification.objects.filter(user=self.agent, reference_id=lead.id)
        self.assertEqual(notifs.count(), 1)
        self.assertEqual(CustomerLogin.objects.filter(lead=lead).count(), 1)

        # Simulate 2nd login 2 hours after the 1st notification (less than 6 hours gap)
        notif = notifs.first()
        two_hours_ago = django_tz.now() - timedelta(hours=2)
        Notification.objects.filter(id=notif.id).update(created_at=two_hours_ago)
        notif.extra_data["notified_at"] = two_hours_ago.isoformat()
        notif.save(update_fields=["extra_data"])

        # 2nd login happens NOW (only 2 hours after last notification)
        handle_customer_login_by_mobile(
            mobile=lead.mobile,
            data={
                "account_id": "acc-throttle",
                "login_date": django_tz.now().isoformat(),
            },
            source=WebhookSource.CUSTOMER_LOGIN,
        )

        # CustomerLogin count should now be 2
        self.assertEqual(CustomerLogin.objects.filter(lead=lead).count(), 2)
        # Notification count should still be 1 (suppressed because 2h < 6h)
        self.assertEqual(Notification.objects.filter(user=self.agent, reference_id=lead.id).count(), 1)

        # Simulate 3rd login 7 hours after the last notification (more than 6 hours gap)
        seven_hours_ago = django_tz.now() - timedelta(hours=7)
        Notification.objects.filter(id=notif.id).update(created_at=seven_hours_ago)
        notif.extra_data["notified_at"] = seven_hours_ago.isoformat()
        notif.save(update_fields=["extra_data"])

        # 3rd login happens NOW
        handle_customer_login_by_mobile(
            mobile=lead.mobile,
            data={
                "account_id": "acc-throttle",
                "login_date": django_tz.now().isoformat(),
            },
            source=WebhookSource.CUSTOMER_LOGIN,
        )

        # CustomerLogin count should now be 3
        self.assertEqual(CustomerLogin.objects.filter(lead=lead).count(), 3)
        # Notification should be refreshed/sent
        notif.refresh_from_db()
        self.assertEqual(notif.title, "Customer Logged In")

    def test_ftd_completion_rules(self):
        # 1. Lead already completed FTD -> No notification on customer login
        lead_done = Lead.objects.create(
            name="FTD Done Lead",
            mobile="9999990005",
            source=self.source,
            assigned_to=self.agent,
            ftd_date=django_tz.now(),
            ftd_amount=Decimal("5000.00"),
        )

        handle_customer_login_by_mobile(
            mobile=lead_done.mobile,
            data={
                "account_id": "acc-done",
                "login_date": django_tz.now().isoformat(),
            },
            source=WebhookSource.CUSTOMER_LOGIN,
        )

        self.assertEqual(CustomerLogin.objects.filter(lead=lead_done).count(), 1)
        self.assertEqual(Notification.objects.filter(user=self.agent, reference_id=lead_done.id).count(), 0)

        # 2. Lead receives login notification first, then completes FTD -> Notification is auto-cleared
        lead_pending = Lead.objects.create(
            name="FTD Pending Lead",
            mobile="9999990006",
            source=self.source,
            assigned_to=self.agent,
        )

        handle_customer_login_by_mobile(
            mobile=lead_pending.mobile,
            data={
                "account_id": "acc-pending",
                "login_date": django_tz.now().isoformat(),
            },
            source=WebhookSource.CUSTOMER_LOGIN,
        )

        notif = Notification.objects.filter(user=self.agent, reference_id=lead_pending.id).first()
        self.assertIsNotNone(notif)
        self.assertFalse(notif.is_cleared)

        # Complete FTD on lead
        update_ftd_by_mobile(
            mobile=lead_pending.mobile,
            data={
                "ftd_amount": "5000.00",
                "ftd_date": "2026-06-15",
            },
            source=WebhookSource.FTD,
        )

        notif.refresh_from_db()
        self.assertTrue(notif.is_cleared)

    def test_customer_login_admin_columns_and_call_scoping(self):
        lead = Lead.objects.create(
            name="Admin Test Lead",
            mobile="9999990007",
            source=self.source,
            language=self.language,
            assigned_to=self.agent,
            ftd_date=datetime(2026, 6, 11, 10, 0, 0, tzinfo=timezone.utc),
            ftd_amount=Decimal("3000.00"),
        )

        CustomerLogin.objects.create(
            lead=lead,
            agent=self.agent,
            account_id="ark-123",
            login_date=datetime(2026, 6, 12, 14, 30, 0, tzinfo=timezone.utc),
        )
        CustomerLogin.objects.create(
            lead=lead,
            agent=self.agent,
            account_id="ark-123",
            login_date=datetime(2026, 6, 13, 10, 0, 0, tzinfo=timezone.utc),
        )

        # Call with customer_login call_source
        call_login = LeadCall.objects.create(
            lead=lead,
            agent=self.agent,
            call_source="customer_login",
            call_connected=True,
            call_remark="Discussed recent login issues",
        )
        LeadCall.objects.filter(id=call_login.id).update(placed_at=datetime(2026, 6, 13, 11, 0, 0, tzinfo=timezone.utc))

        # Call with different call_source (should be ignored in customer login view)
        call_other = LeadCall.objects.create(
            lead=lead,
            agent=self.agent,
            call_source="failed_ftd",
            call_connected=True,
            call_remark="Different flow call",
        )
        LeadCall.objects.filter(id=call_other.id).update(placed_at=datetime(2026, 6, 13, 12, 0, 0, tzinfo=timezone.utc))

        superuser = User.objects.create_superuser(
            email="admin@example.test",
            password="password",
            name="Admin",
        )

        class DummyRequest:
            def __init__(self, user, get_params=None):
                self.user = user
                self.GET = get_params or {}
                self.path = "/admin/leads/customerloginlead/"

        from apps.leads.admin import (
            CustomerLoginDateFilter,
            CustomerLoginCounterFilter,
            CustomerLoginLeadAdmin,
        )
        from django.contrib.admin import AdminSite

        site = AdminSite()
        admin_instance = CustomerLoginLeadAdmin(CustomerLoginLead, site)

        request = DummyRequest(superuser)
        qs = admin_instance.get_queryset(request)
        self.assertEqual(qs.count(), 1)

        obj = qs.first()
        self.assertEqual(admin_instance.lead_id_display(obj), lead.lead_code)
        self.assertEqual(admin_instance.account_id_display(obj), "ark-123" if obj.ark_account_id else "-")
        self.assertEqual(admin_instance.language_display(obj), "English")
        self.assertEqual(admin_instance.ftd_amount_display(obj), "3000.00")
        self.assertEqual(admin_instance.login_counter_display(obj), "2")
        self.assertIn("2026-06-13", admin_instance.latest_login_time_display(obj))
        # Scoped call count should be 1 (only the customer_login call)
        self.assertIn("1", admin_instance.call_attempts_display(obj))
        self.assertEqual(admin_instance.latest_remark_display(obj), "Discussed recent login issues")
        self.assertIn("2026-06-13", admin_instance.last_called_at_display(obj))

        # Test place_call with call_source
        with patch("apps.utils.calling.SmartfloCallingProvider._request_json") as mock_req:
            mock_req.return_value = {"success": True, "ref_id": "mock-ref-login-123"}
            call = place_call_for_lead(lead=lead, actor=self.agent, call_source="customer_login")
        self.assertEqual(call.call_source, "customer_login")

        # Test CSV export
        export_response = admin_instance.export_to_csv(request, qs)
        self.assertEqual(export_response.status_code, 200)
        self.assertIn("customer_login_export", export_response["Content-Disposition"])
