from unittest.mock import patch, MagicMock
from django.test import TestCase, override_settings
from django.contrib.admin.sites import AdminSite
from django.contrib.auth.models import Group
from django.urls import reverse

from apps.leads.admin import LeadAdmin
from apps.leads.constants import LeadActivityType
from apps.leads.models import Lead, LeadActivity, DEFAULT_LIST_DISPLAY
from apps.leads.services.messaging import send_lead_sms
from apps.main.models import User


class LeadMessagingServiceTest(TestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(
            email="agent@example.com", name="Test Agent", password="password123", is_staff=True
        )
        self.lead = Lead.objects.create(
            name="John Doe",
            mobile="9876543210",
            ark_account_id="123456",
        )

    @override_settings(
        SEND_SMS_WEBHOOK_URL="https://kwik.trade/api/crm-webhook/send-sms",
        SEND_SMS_WEBHOOK_TOKEN="test-token-123",
    )
    @patch("apps.leads.services.messaging.requests.post")
    def test_send_lead_sms_success(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"status": True, "message": "Sms sent successfully"}
        mock_post.return_value = mock_response

        ok, msg = send_lead_sms(lead=self.lead, actor=self.user)

        self.assertTrue(ok)
        self.assertEqual(msg, "Sms sent successfully")

        # Verify payload sent to external API
        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], "https://kwik.trade/api/crm-webhook/send-sms")
        self.assertEqual(kwargs["json"]["mobile"], "9876543210")
        self.assertEqual(kwargs["json"]["account_id"], 123456)
        self.assertEqual(kwargs["json"]["type"], "whatsapp_support")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-token-123")

        # Verify LeadActivity created
        activity = LeadActivity.objects.filter(lead=self.lead, type=LeadActivityType.SMS).first()
        self.assertIsNotNone(activity)
        self.assertIn("Sms sent successfully", activity.metadata.get("note", ""))

    @override_settings(
        LEAD_AGENT_WEBHOOK_URL="https://example.com/api/agent-webhook",
        LEAD_AGENT_WEBHOOK_TOKEN="agent-token-123",
    )
    @patch("urllib.request.urlopen")
    def test_send_lead_agent_webhook_includes_team(self, mock_urlopen):
        from apps.leads.services.webhooks import send_lead_agent_webhook
        from apps.main.models import AgentProfile, Grade, Team
        import json

        team = Team.objects.create(name="Webhook Squad")
        grade, _ = Grade.objects.get_or_create(code="G1_WFO", defaults={"max_active_leads": 10})
        AgentProfile.objects.create(user=self.user, grade=grade, team=team, agent_id="AGT_WH_TEST")
        self.lead.assigned_to = self.user
        self.lead.assigned_team = team
        self.lead.agent_webhook_sent = False
        self.lead.save()

        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({"status": True}).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        ok = send_lead_agent_webhook(self.lead.id)
        self.assertTrue(ok)

        mock_urlopen.assert_called_once()
        req = mock_urlopen.call_args[0][0]
        sent_payload = json.loads(req.data.decode("utf-8"))
        self.assertEqual(sent_payload["team"], "Webhook Squad")
        self.assertEqual(sent_payload["agent"], self.user.name)
        self.assertEqual(sent_payload["grade"], "G1_WFO")
        self.assertFalse(sent_payload["is_ftd"])

    @override_settings(
        LEAD_AGENT_WEBHOOK_URL="https://example.com/api/agent-webhook",
        LEAD_AGENT_WEBHOOK_TOKEN="agent-token-123",
    )
    @patch("urllib.request.urlopen")
    def test_send_lead_agent_webhook_is_ftd_flag(self, mock_urlopen):
        from apps.leads.services.webhooks import send_lead_agent_webhook, trigger_lead_agent_webhook_on_ftd
        from apps.main.models import AgentProfile, Grade, Team
        import json

        team = Team.objects.create(name="FTD Squad")
        grade, _ = Grade.objects.get_or_create(code="G1_WFO", defaults={"max_active_leads": 10})
        AgentProfile.objects.create(user=self.user, grade=grade, team=team, agent_id="AGT_WH_FTD")
        self.lead.assigned_to = self.user
        self.lead.assigned_team = team
        self.lead.agent_webhook_sent = True
        self.lead.save()

        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({"status": True}).encode("utf-8")
        mock_resp.__enter__.return_value = mock_resp
        mock_urlopen.return_value = mock_resp

        # Calling with is_ftd=True should bypass agent_webhook_sent=True
        ok = send_lead_agent_webhook(self.lead.id, is_ftd=True)
        self.assertTrue(ok)

        mock_urlopen.assert_called_once()
        req = mock_urlopen.call_args[0][0]
        sent_payload = json.loads(req.data.decode("utf-8"))
        self.assertTrue(sent_payload["is_ftd"])
        self.assertEqual(sent_payload["team"], "FTD Squad")
        self.assertEqual(sent_payload["agent"], self.user.name)


    @override_settings(
        SEND_SMS_WEBHOOK_URL="https://kwik.trade/api/crm-webhook/send-sms",
        SEND_SMS_WEBHOOK_TOKEN="test-token-123",
    )
    @patch("apps.leads.services.messaging.requests.post")
    def test_send_lead_sms_non_numeric_account_id(self, mock_post):
        self.lead.ark_account_id = "ABC-999"
        self.lead.save()

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"status": True, "message": "Sms sent successfully"}
        mock_post.return_value = mock_response

        ok, msg = send_lead_sms(lead=self.lead, actor=self.user)

        self.assertTrue(ok)
        mock_post.assert_called_once()
        kwargs = mock_post.call_args[1]
        self.assertIsNone(kwargs["json"]["account_id"])

    @override_settings(
        SEND_SMS_WEBHOOK_URL="https://kwik.trade/api/crm-webhook/send-sms",
        SEND_SMS_WEBHOOK_TOKEN="test-token-123",
    )
    @patch("apps.leads.services.messaging.requests.post")
    def test_send_lead_sms_failure_unauthorized(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 401
        mock_response.json.return_value = {"status": False, "message": "Unauthorized"}
        mock_post.return_value = mock_response

        ok, msg = send_lead_sms(lead=self.lead, actor=self.user)

        self.assertFalse(ok)
        self.assertEqual(msg, "Unauthorized")

    @override_settings(
        SEND_SMS_WEBHOOK_URL="https://kwik.trade/api/crm-webhook/send-sms",
        SEND_SMS_WEBHOOK_TOKEN="test-token-123",
    )
    @patch("apps.leads.services.messaging.requests.post")
    def test_send_lead_sms_failure_account_not_found(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 404
        mock_response.json.return_value = {"status": False, "message": "Account not found"}
        mock_post.return_value = mock_response

        ok, msg = send_lead_sms(lead=self.lead, actor=self.user)

        self.assertFalse(ok)
        self.assertEqual(msg, "Account not found")

    @override_settings(SEND_SMS_WEBHOOK_URL="", SEND_SMS_WEBHOOK_TOKEN="")
    def test_send_lead_sms_unconfigured(self):
        ok, msg = send_lead_sms(lead=self.lead, actor=self.user)
        self.assertFalse(ok)
        self.assertIn("not configured", msg)


class LeadAdminMsgActionViewTest(TestCase):
    def setUp(self):
        super().setUp()
        self.site = AdminSite()
        self.admin = LeadAdmin(Lead, self.site)

        self.superuser = User.objects.create_superuser(
            email="admin@example.com", name="Super Admin", password="password123"
        )
        self.lead = Lead.objects.create(
            name="Jane Doe",
            mobile="9123456789",
            ark_account_id="55555",
        )

    def test_default_list_display_contains_msg_action(self):
        self.assertIn("msg_action", DEFAULT_LIST_DISPLAY)

    def test_msg_action_rendering_has_url(self):
        html = self.admin.msg_action(self.lead)
        self.assertIn("js-lead-msg-btn", html)
        self.assertIn("send-sms", html)

    @override_settings(
        SEND_SMS_WEBHOOK_URL="https://kwik.trade/api/crm-webhook/send-sms",
        SEND_SMS_WEBHOOK_TOKEN="test-token-123",
    )
    @patch("apps.leads.services.messaging.requests.post")
    def test_send_sms_admin_endpoint(self, mock_post):
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"status": True, "message": "Sms sent successfully"}
        mock_post.return_value = mock_response

        self.client.force_login(self.superuser)
        url = reverse("admin:leads_lead_send_sms", args=[self.lead.id])
        response = self.client.post(url)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["message"], "Sms sent successfully")
