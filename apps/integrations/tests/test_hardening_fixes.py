"""Tests for the hardening fixes: webhook retry, lead updates, token checks, audio proxy, seed guard."""
from __future__ import annotations

import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.integrations.constants import WebhookSource, WebhookStatus
from apps.integrations.models import WebhookEvent
from apps.integrations.services.processing import (
    PROCESS_RETRY,
    PROCESS_SUCCESS,
    ingest_webhook_event,
    process_webhook_event,
)
from apps.leads.models import Lead


def _signup(mobile: str, event_id: str, name: str = "Test Lead", lead_source: str = "Meta") -> dict:
    return {"event": {"id": event_id, "contact": {"mobile": mobile, "name": name}, "lead_source": lead_source}}


def _ftd(mobile: str, event_id: str) -> dict:
    return {"event": {"id": event_id, "mobile": mobile, "ftd_amount": 2500, "ftd_date": "2026-11-18"}}


def _ingest_and_process(source: str, payload: dict) -> tuple[WebhookEvent, str]:
    event, accepted = ingest_webhook_event(source=source, payload=payload)
    assert accepted, "payload should pass validation"
    return event, process_webhook_event(webhook_event_id=event.id)


class WebhookRetryTests(TestCase):
    def test_ftd_before_signup_is_marked_for_retry_then_succeeds(self):
        event, outcome = _ingest_and_process(WebhookSource.FTD, _ftd("9000000101", "ftd-1"))
        self.assertEqual(outcome, PROCESS_RETRY)
        event.refresh_from_db()
        self.assertEqual(event.status, WebhookStatus.FAILED)
        self.assertIn("Lead not found", event.error_message)

        _ingest_and_process(WebhookSource.WEB, _signup("9000000101", "signup-1"))
        self.assertEqual(process_webhook_event(webhook_event_id=event.id), PROCESS_SUCCESS)
        event.refresh_from_db()
        self.assertEqual(event.status, WebhookStatus.SUCCESS)
        self.assertEqual(Lead.objects.get(mobile="9000000101").ftd_amount, 2500)


class LeadUpdateTests(TestCase):
    def test_routine_update_keeps_an_unassignable_lead_unassignable(self):
        _ingest_and_process(WebhookSource.WEB, _signup("9000000102", "signup-2"))
        Lead.objects.filter(mobile="9000000102").update(is_assignable=False)

        _ingest_and_process(WebhookSource.WEB, _signup("9000000102", "signup-2b", name="New Name"))
        lead = Lead.objects.get(mobile="9000000102")
        self.assertEqual(lead.name, "New Name")
        self.assertFalse(lead.is_assignable)

    def test_lead_without_a_source_takes_the_incoming_one(self):
        Lead.objects.create(mobile="9000000103", name="No Source")
        _ingest_and_process(WebhookSource.WEB, _signup("9000000103", "signup-3", lead_source="Meta"))
        lead = Lead.objects.get(mobile="9000000103")
        self.assertIsNotNone(lead.source)
        self.assertEqual(lead.source.name.lower(), "meta")


@override_settings(INTEGRATIONS_USE_CELERY=False)
class WebhookTokenTests(TestCase):

    def _post(self, token: str | None):
        headers = {"HTTP_X_WEBHOOK_TOKEN": token} if token is not None else {}
        return self.client.post(
            "/webhooks/web/",
            data=json.dumps(_signup("9000000104", "signup-4")),
            content_type="application/json",
            **headers,
        )

    @override_settings(WEBHOOK_TOKEN="", WEBHOOK_TOKENS={})
    def test_no_configured_token_rejects_everything(self):
        response = self._post("change-me")
        self.assertEqual(response.json(), {"received": True, "accepted": False})
        self.assertFalse(WebhookEvent.objects.exists())

    @override_settings(WEBHOOK_TOKEN="right-token", WEBHOOK_TOKENS={})
    def test_wrong_token_rejected_right_token_accepted(self):
        self.assertFalse(self._post("wrong-token").json()["accepted"])
        self.assertTrue(self._post("right-token").json()["accepted"])
        self.assertTrue(Lead.objects.filter(mobile="9000000104").exists())


@override_settings(
    AUDIO_PROXY_WHITELIST=["cloudphone.tatateleservices.com"],
    AUDIO_PROXY_HOST="proxy.example",
    AUDIO_PROXY_PORT="1080",
    AUDIO_PROXY_USERNAME="user",
    AUDIO_PROXY_PASSWORD="pass",
)
class AudioProxyTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            email="staff@example.com", name="Staff", password="pass1234", is_staff=True
        )
        self.client.force_login(user)
        self.url = reverse("audio-proxy")

    def test_host_that_is_only_a_substring_is_rejected(self):
        for bad in ("https://e.com/x.mp3", "https://tatateleservices.com/x.mp3", "https://evil.example/x.mp3"):
            response = self.client.get(f"{self.url}?url={bad}")
            self.assertEqual(response.status_code, 400, bad)
            self.assertEqual(response.json()["error"], "URL host not allowed")

    @mock.patch("apps.leads.views.requests.get")
    def test_exact_host_is_fetched_through_the_proxy(self, fake_get):
        fake_get.return_value.status_code = 200
        fake_get.return_value.iter_content.return_value = [b"ID3"]
        fake_get.return_value.raise_for_status.return_value = None
        response = self.client.get(f"{self.url}?url=https://cloudphone.tatateleservices.com/rec/1.mp3")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"ID3")
        self.assertEqual(fake_get.call_args.kwargs["proxies"]["https"], "http://user:pass@proxy.example:1080")


class SeedCommandGuardTests(TestCase):
    @override_settings(DEBUG=False)
    def test_seed_refuses_with_debug_off(self):
        with self.assertRaises(CommandError):
            call_command("seed_initial_data")
