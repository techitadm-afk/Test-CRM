from datetime import datetime, timezone
from decimal import Decimal
from django.test import TestCase
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from apps.main.models import AgentProfile, AgentSource, Team, Grade
from apps.leads.models import Lead, FailedFTD, FailedFTDLead
from apps.leads.services.lead_mutations import handle_failed_ftd_by_mobile
from apps.leads.services.calling import place_call_for_lead
from apps.notifications.models import Notification
from apps.integrations.constants import WebhookSource
from apps.integrations.services.processing import ingest_webhook_event, process_webhook_event
from apps.notifications.services.notification_service import create_failed_ftd_notification

User = get_user_model()

class FailedFTDTests(TestCase):
    def setUp(self):
        self.manager = User.objects.create_user(
            email="manager@example.test",
            password="password",
            name="Manager",
        )
        self.manager.groups.add(Group.objects.get_or_create(name="Manager")[0])
        self.team = Team.objects.create(name="Test Team", manager=self.manager)
        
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

    def test_failed_ftd_webhook_flow(self):
        # Create lead assigned to agent
        lead = Lead.objects.create(
            name="Test Lead",
            mobile="9999990001",
            source=self.source,
            assigned_to=self.agent,
        )

        payload = {
            "event": {
                "id": "event123",
                "mobile": "+919999990001",
                "failed_ftd_date": 1781234784,
                "account_id": 67697,
                "failed_ftd_amount": "5001.00"
            }
        }

        # Ingest and process webhook
        event, accepted = ingest_webhook_event(source=WebhookSource.FAILED_FTD, payload=payload)
        self.assertTrue(accepted)
        self.assertIsNotNone(event)
        
        process_webhook_event(webhook_event_id=event.id)
        event.refresh_from_db()
        self.assertEqual(event.status, "SUCCESS")

        # Verify FailedFTD record
        failed_record = FailedFTD.objects.filter(lead=lead).first()
        self.assertIsNotNone(failed_record)
        self.assertEqual(failed_record.agent, self.agent)
        self.assertEqual(failed_record.failed_ftd_amount, Decimal("5001.00"))
        
        # Verify Lead account_id updated
        lead.refresh_from_db()
        self.assertEqual(lead.ark_account_id, "67697")

        # Verify Notification created
        notification = Notification.objects.filter(user=self.agent, reference_id=lead.id).first()
        self.assertIsNotNone(notification)
        self.assertEqual(notification.title, "FTD Payment Failed")
        self.assertEqual(notification.type, "lead")
        self.assertEqual(notification.action, "call")
        self.assertIn("5001.00", notification.message)

    def test_proxy_model_filtering(self):
        # Create two leads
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

        # Trigger failed FTD for Lead A
        handle_failed_ftd_by_mobile(
            mobile=lead_a.mobile,
            data={
                "failed_ftd_amount": "1500.00",
                "failed_ftd_date": "2026-06-12T12:00:00Z",
                "account_id": "acc-a",
            },
            source=WebhookSource.FAILED_FTD
        )

        # Verify that FailedFTDLead queryset contains only Lead A
        leads = list(FailedFTDLead.objects.all())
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

        # Verify that FailedFTD is unchanged after reassignment
        failed_ftd = FailedFTD.objects.filter(lead=lead_a).first()
        self.assertIsNotNone(failed_ftd)
        self.assertEqual(failed_ftd.agent_id, self.agent.id)

        # Verify that FailedFTDLead queryset no longer includes Lead A
        # (FailedFTD is for old agent, not new assigned_to)
        leads = list(FailedFTDLead.objects.all())
        self.assertNotIn(lead_a, leads)

    def test_filters(self):
        # Create a lead and agent
        agent_c = User.objects.create_user(
            email="agentc@example.test",
            password="password",
            name="Agent C",
        )
        agent_c.groups.add(Group.objects.get_or_create(name="Agent")[0])
        
        other_agent = User.objects.create_user(
            email="other_filter@example.test",
            password="password",
            name="Other Filter Agent",
        )
        other_agent.groups.add(Group.objects.get_or_create(name="Agent")[0])

        lead_c = Lead.objects.create(
            name="Lead C",
            mobile="9999990004",
            source=self.source,
            assigned_to=agent_c,
            ftd_date=datetime(2026, 6, 11, 10, 0, 0, tzinfo=timezone.utc),
            ftd_amount=Decimal("5000.00"),
        )

        # Trigger failed FTD for Lead C with agent_c on 2026-06-12 (amount 1000)
        FailedFTD.objects.create(
            lead=lead_c,
            agent=agent_c,
            failed_ftd_date=datetime(2026, 6, 12, 12, 0, 0, tzinfo=timezone.utc),
            failed_ftd_amount=Decimal("1000.00"),
        )

        # Trigger historical failed FTD for Lead C with other_agent on 2026-06-01 (amount 2000)
        FailedFTD.objects.create(
            lead=lead_c,
            agent=other_agent,
            failed_ftd_date=datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc),
            failed_ftd_amount=Decimal("2000.00"),
        )

        # Mock a request with a superuser
        superuser = User.objects.create_superuser(
            email="admin@example.test",
            password="password",
            name="Admin",
        )
        class DummyRequest:
            def __init__(self, user, get_params=None):
                self.user = user
                self.GET = get_params or {}

        from apps.leads.admin import FailedFTDCounterFilter, FailedFTDLeadAdmin
        from django.contrib.admin import AdminSite
        
        site = AdminSite()
        admin_instance = FailedFTDLeadAdmin(FailedFTDLead, site)
        
        # Test base queryset: should only include lead_c because agent_c has a failed FTD on it.
        request = DummyRequest(superuser)
        qs = admin_instance.get_queryset(request)
        self.assertEqual(qs.count(), 1)
        
        obj = qs.first()
        self.assertEqual(obj.name, "Lead C")
        self.assertEqual(admin_instance.ftd_amount_display(obj), "5000.00")
        from django.utils import timezone as django_tz
        expected_ftd_date_str = django_tz.localtime(obj.ftd_date).strftime("%Y-%m-%d %I:%M %p")
        self.assertEqual(admin_instance.ftd_date_display(obj), expected_ftd_date_str)
        self.assertEqual(admin_instance.failed_ftd_counter_display(obj), "1")
        self.assertEqual(admin_instance.failed_ftd_amount_display(obj), "1000.00")
        expected_date_str = django_tz.localtime(obj._latest_failed_date).strftime("%Y-%m-%d %I:%M %p")
        self.assertEqual(admin_instance.failed_ftd_date_display(obj), expected_date_str)

        # Now test filtering by date range: 2026-06-01 to 2026-06-05 (historical only)
        # Using FailedFTDDateFilter which maps to _latest_failed_date
        get_params_hist = {
            "failed_ftds__failed_ftd_date_from_0": "2026-06-01",
            "failed_ftds__failed_ftd_date_from_1": "00:00:00",
            "failed_ftds__failed_ftd_date_to_0": "2026-06-05",
            "failed_ftds__failed_ftd_date_to_1": "23:59:59",
        }
        
        from apps.leads.admin import FailedFTDDateFilter, FailedFTDAmountFilter
        
        field_date = FailedFTD._meta.get_field("failed_ftd_date")
        filt_date_hist = FailedFTDDateFilter(
            field_date,
            request,
            get_params_hist,
            FailedFTDLead,
            admin_instance,
            "failed_ftds__failed_ftd_date"
        )
        
        # This should return 0 since lead_c's failure for agent_c is on 2026-06-12
        filtered_qs_date_hist = filt_date_hist.queryset(request, qs)
        self.assertEqual(filtered_qs_date_hist.count(), 0)

        # Test filtering by active agent's date range: 2026-06-10 to 2026-06-15
        get_params_active = {
            "failed_ftds__failed_ftd_date_from_0": "2026-06-10",
            "failed_ftds__failed_ftd_date_from_1": "00:00:00",
            "failed_ftds__failed_ftd_date_to_0": "2026-06-15",
            "failed_ftds__failed_ftd_date_to_1": "23:59:59",
        }
        filt_date_active = FailedFTDDateFilter(
            field_date,
            request,
            get_params_active,
            FailedFTDLead,
            admin_instance,
            "failed_ftds__failed_ftd_date"
        )
        filtered_qs_date_active = filt_date_active.queryset(request, qs)
        self.assertEqual(filtered_qs_date_active.count(), 1)
        self.assertEqual(filtered_qs_date_active.first(), lead_c)

        # Now test filtering by amount range: 1500 to 2500 (historical amount only)
        # Using FailedFTDAmountFilter which maps to _latest_failed_amount
        get_params_amount_hist = {
            "failed_ftds__failed_ftd_amount_from": "1500.00",
            "failed_ftds__failed_ftd_amount_to": "2500.00",
        }
        field_amount = FailedFTD._meta.get_field("failed_ftd_amount")
        filt_amount_hist = FailedFTDAmountFilter(
            field_amount,
            request,
            get_params_amount_hist,
            FailedFTDLead,
            admin_instance,
            "failed_ftds__failed_ftd_amount"
        )
        # This should return 0 since lead_c's failure amount for agent_c is 1000.00
        filtered_qs_amount_hist = filt_amount_hist.queryset(request, qs)
        self.assertEqual(filtered_qs_amount_hist.count(), 0)

        # Test filtering by active agent's amount range: 500 to 1200
        get_params_amount_active = {
            "failed_ftds__failed_ftd_amount_from": "500.00",
            "failed_ftds__failed_ftd_amount_to": "1200.00",
        }
        filt_amount_active = FailedFTDAmountFilter(
            field_amount,
            request,
            get_params_amount_active,
            FailedFTDLead,
            admin_instance,
            "failed_ftds__failed_ftd_amount"
        )
        filtered_qs_amount_active = filt_amount_active.queryset(request, qs)
        self.assertEqual(filtered_qs_amount_active.count(), 1)
        self.assertEqual(filtered_qs_amount_active.first(), lead_c)

        # Test Name Filter (FieldTextFilter)
        from unfold.contrib.filters.admin import FieldTextFilter
        field_name = FailedFTDLead._meta.get_field("name")
        
        # 1. Matching Name
        filt_name_match = FieldTextFilter(
            field_name,
            request,
            {"name__icontains": ["Lead C"]},
            FailedFTDLead,
            admin_instance,
            "name"
        )
        self.assertEqual(filt_name_match.queryset(request, qs).count(), 1)
        
        # 2. Non-matching Name
        filt_name_no_match = FieldTextFilter(
            field_name,
            request,
            {"name__icontains": ["Lead X"]},
            FailedFTDLead,
            admin_instance,
            "name"
        )
        self.assertEqual(filt_name_no_match.queryset(request, qs).count(), 0)

        # Test FTD Date Filter (RangeDateTimeFilter)
        from unfold.contrib.filters.admin import RangeDateTimeFilter
        field_ftd_date = FailedFTDLead._meta.get_field("ftd_date")
        
        # 1. Matching range (2026-06-10 to 2026-06-12)
        filt_ftd_date_match = RangeDateTimeFilter(
            field_ftd_date,
            request,
            {
                "ftd_date_from_0": "2026-06-10",
                "ftd_date_from_1": "00:00:00",
                "ftd_date_to_0": "2026-06-12",
                "ftd_date_to_1": "23:59:59",
            },
            FailedFTDLead,
            admin_instance,
            "ftd_date"
        )
        self.assertEqual(filt_ftd_date_match.queryset(request, qs).count(), 1)

        # 2. Non-matching range (2026-06-01 to 2026-06-05)
        filt_ftd_date_no_match = RangeDateTimeFilter(
            field_ftd_date,
            request,
            {
                "ftd_date_from_0": "2026-06-01",
                "ftd_date_from_1": "00:00:00",
                "ftd_date_to_0": "2026-06-05",
                "ftd_date_to_1": "23:59:59",
            },
            FailedFTDLead,
            admin_instance,
            "ftd_date"
        )
        self.assertEqual(filt_ftd_date_no_match.queryset(request, qs).count(), 0)

        # Test FTD Amount Filter (RangeNumericFilter)
        from unfold.contrib.filters.admin import RangeNumericFilter
        field_ftd_amount = FailedFTDLead._meta.get_field("ftd_amount")
        
        # 1. Matching range (4000 to 6000)
        filt_ftd_amount_match = RangeNumericFilter(
            field_ftd_amount,
            request,
            {
                "ftd_amount_from": "4000.00",
                "ftd_amount_to": "6000.00",
            },
            FailedFTDLead,
            admin_instance,
            "ftd_amount"
        )
        self.assertEqual(filt_ftd_amount_match.queryset(request, qs).count(), 1)

        # 2. Non-matching range (1000 to 2000)
        filt_ftd_amount_no_match = RangeNumericFilter(
            field_ftd_amount,
            request,
            {
                "ftd_amount_from": "1000.00",
                "ftd_amount_to": "2000.00",
            },
            FailedFTDLead,
            admin_instance,
            "ftd_amount"
        )
        self.assertEqual(filt_ftd_amount_no_match.queryset(request, qs).count(), 0)

    def test_call_source_tag_on_ftd_notification(self):
        """FTD notification carries call_source='failed_ftd' in extra_data."""
        lead = Lead.objects.create(
            name="Test Lead",
            mobile="9999990010",
            source=self.source,
            assigned_to=self.agent,
        )
        payload = {
            "event": {
                "id": "event-foo",
                "mobile": "+919999990010",
                "failed_ftd_date": 1781234784,
                "account_id": 67697,
                "failed_ftd_amount": "5001.00"
            }
        }
        event, accepted = ingest_webhook_event(source=WebhookSource.FAILED_FTD, payload=payload)
        process_webhook_event(webhook_event_id=event.id)
        notification = Notification.objects.filter(user=self.agent, reference_id=lead.id).first()
        self.assertIsNotNone(notification)
        self.assertEqual(notification.extra_data.get("call_source"), "failed_ftd")

    def test_place_call_reads_call_source_from_notification(self):
        """place_call_for_lead with call_source='failed_ftd' creates a tagged LeadCall."""
        from unittest.mock import patch
        lead = Lead.objects.create(
            name="Test Lead",
            mobile="9999990011",
            source=self.source,
            assigned_to=self.agent,
        )
        create_failed_ftd_notification(
            user_id=self.agent.id,
            lead_id=lead.id,
            amount=Decimal("1000.00"),
            failed_date=datetime(2026, 6, 12, 12, 0, 0, tzinfo=timezone.utc),
            call_source="failed_ftd",
        )
        with patch("apps.utils.calling.SmartfloCallingProvider._request_json") as mock_req:
            mock_req.return_value = {"success": True, "ref_id": "mock-ref-123"}
            call = place_call_for_lead(lead=lead, actor=self.agent, call_source="failed_ftd")
        self.assertEqual(call.call_source, "failed_ftd")

    def test_failed_ftd_lead_admin_scopes_by_call_source(self):
        """FailedFTDLeadAdmin shows only calls with call_source='failed_ftd'."""
        from apps.leads.models import LeadCall
        from apps.leads.admin import FailedFTDLeadAdmin
        from django.contrib.admin import AdminSite
        lead = Lead.objects.create(
            name="FTD Lead",
            mobile="9999990012",
            source=self.source,
            assigned_to=self.agent,
        )
        handle_failed_ftd_by_mobile(
            mobile=lead.mobile,
            data={
                "failed_ftd_amount": "2000.00",
                "failed_ftd_date": "2026-06-12T12:00:00Z",
                "account_id": "acc-foo",
            },
            source=WebhookSource.FAILED_FTD
        )
        LeadCall.objects.create(
            lead=lead,
            agent=self.agent,
            call_connected=True,
            call_remark="General follow-up",
            call_source="",
        )
        LeadCall.objects.create(
            lead=lead,
            agent=self.agent,
            call_connected=True,
            call_remark="FTD follow-up call",
            call_source="failed_ftd",
        )
        site = AdminSite()
        admin_instance = FailedFTDLeadAdmin(FailedFTDLead, site)

        class DummyRequest:
            def __init__(self, user):
                self.user = user
                self.user.is_superuser = True
                self.GET = {}

        qs = admin_instance.get_queryset(DummyRequest(self.manager))
        obj = qs.first()
        self.assertIsNotNone(obj, "Queryset should not be empty for superuser request")
        html = admin_instance.call_attempts_display(obj)
        self.assertIn(">1<", html)
        self.assertIn("FTD follow-up call", admin_instance.latest_remark_display(obj))

    def test_lead_admin_shows_all_calls_regardless_of_call_source(self):
        """LeadAdmin.call_attempts_display shows all calls (unchanged behavior)."""
        from apps.leads.models import LeadCall
        from apps.leads.admin import LeadAdmin
        from django.contrib.admin import AdminSite
        lead = Lead.objects.create(
            name="Test Lead",
            mobile="9999990013",
            source=self.source,
            assigned_to=self.agent,
        )
        LeadCall.objects.create(
            lead=lead,
            agent=self.agent,
            call_connected=True,
            call_source="",
        )
        LeadCall.objects.create(
            lead=lead,
            agent=self.agent,
            call_connected=True,
            call_source="failed_ftd",
        )
        site = AdminSite()
        admin_instance = LeadAdmin(Lead, site)

        class DummyRequest:
            def __init__(self, user):
                self.user = user
                self.user.is_superuser = True
                self.GET = {}

        qs = admin_instance.get_queryset(DummyRequest(self.manager))
        obj = qs.first()
        self.assertIsNotNone(obj, "Queryset should not be empty for superuser request")
        html = admin_instance.call_attempts_display(obj)
        self.assertIn(">2<", html)

    def test_url_resolution_and_button_urls(self):
        """Verify URL names are model-specific and do not collide between LeadAdmin and FailedFTDLeadAdmin."""
        from django.urls import reverse
        from apps.leads.admin import LeadAdmin, FailedFTDLeadAdmin
        from django.contrib.admin import AdminSite

        site = AdminSite()
        lead_admin = LeadAdmin(Lead, site)
        ftd_admin = FailedFTDLeadAdmin(FailedFTDLead, site)

        lead = Lead.objects.create(
            name="Test Lead",
            mobile="9999990020",
            source=self.source,
            assigned_to=self.agent,
        )

        # 1. Verify URL routing reverses correctly and resolves to model-specific paths
        lead_data_url = reverse("admin:leads_lead_call_followup_data", args=[lead.id])
        ftd_data_url = reverse("admin:leads_failedftdlead_call_followup_data", args=[lead.id])
        
        self.assertEqual(lead_data_url, f"/admin/leads/lead/{lead.id}/call-followup-data/")
        self.assertEqual(ftd_data_url, f"/admin/leads/failedftdlead/{lead.id}/call-followup-data/")

        # 2. Verify display methods generate correct model-specific URLs in buttons
        lead_html = lead_admin.call_attempts_display(lead)
        ftd_html = ftd_admin.call_attempts_display(lead)

        self.assertIn(lead_data_url, lead_html)
        self.assertIn(ftd_data_url, ftd_html)

    def test_export_to_csv_action(self):
        """Test export_to_csv admin action directly on FailedFTDLeadAdmin."""
        from django.contrib.admin import AdminSite
        from apps.leads.admin import FailedFTDLeadAdmin
        from apps.leads.models import FailedFTDLead, FailedFTD
        import csv
        import io

        # Create two leads with FailedFTD entries
        lead1 = Lead.objects.create(
            name="Lead A", mobile="9999990100", source=self.source, assigned_to=self.agent, ftd_amount=Decimal("100.00")
        )
        FailedFTD.objects.create(
            lead=lead1, agent=self.agent, failed_ftd_amount=Decimal("100.00"), failed_ftd_date=datetime.now(timezone.utc)
        )

        lead2 = Lead.objects.create(
            name="Lead B", mobile="9999990200", source=self.source, assigned_to=self.agent, ftd_amount=Decimal("200.00")
        )
        FailedFTD.objects.create(
            lead=lead2, agent=self.agent, failed_ftd_amount=Decimal("200.00"), failed_ftd_date=datetime.now(timezone.utc)
        )

        site = AdminSite()
        admin_instance = FailedFTDLeadAdmin(FailedFTDLead, site)

        # 1. Test superuser authorization
        class DummyRequest:
            def __init__(self, user):
                self.user = user
                self.method = "POST"
                self.path = "/admin/leads/failedftdlead/"
                self.META = {}
                self.GET = {}

        # Superuser request
        superuser = User.objects.create_superuser(
            email="super@example.test", password="password", name="Superuser"
        )
        request = DummyRequest(superuser)
        
        # Get annotated queryset for these leads
        queryset = admin_instance.get_queryset(request).filter(id__in=[lead1.id, lead2.id])
        
        # Run action
        response = admin_instance.export_to_csv(request, queryset)
        
        # Verify StreamingHttpResponse
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("attachment; filename=", response["Content-Disposition"])
        
        # Read streaming content
        content_bytes = b"".join(response.streaming_content)
        content_str = content_bytes.decode("utf-8-sig")  # strip BOM
        
        # Parse CSV
        csv_file = io.StringIO(content_str)
        reader = csv.reader(csv_file)
        rows = list(reader)
        
        # Check header
        headers = rows[0]
        self.assertEqual(headers[0], "Lead ID")
        self.assertIn("Name", headers)
        self.assertIn("Failed FTD Amount", headers)
        
        # Check row content
        lead_names = [row[1] for row in rows[1:]]
        self.assertIn("Lead A", lead_names)
        self.assertIn("Lead B", lead_names)

        # 2. Test non-superuser permission restriction in get_actions
        normal_request = DummyRequest(self.agent)
        actions = admin_instance.get_actions(normal_request)
        self.assertNotIn("export_to_csv", actions)

        # 3. Test non-superuser exception in export_to_csv
        from django.core.exceptions import PermissionDenied
        with self.assertRaises(PermissionDenied):
            admin_instance.export_to_csv(normal_request, queryset)
