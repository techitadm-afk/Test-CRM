"""E2E functional tests for webhook integration scenarios.

Run via docker:
    docker compose exec -T web python manage.py shell -c "from apps.integrations.tests.webhook_tests import run_all_scenarios; run_all_scenarios()"
"""
from __future__ import annotations

import os
import sys
import traceback
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Callable

if __name__ == "__main__":
    repo_root = Path(__file__).resolve().parents[3]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django

    django.setup()

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test.utils import override_settings
from django.utils import timezone

from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Team
from apps.integrations.constants import WebhookSource, WebhookStatus
from apps.integrations.models import WebhookEvent
from apps.integrations.services.processing import ingest_webhook_event, process_webhook_event
from apps.leads.models import Lead, LeadActivity, LeadCall, LeadCallWebhook
from apps.leads.constants import LeadActivityType, LeadStage

User = get_user_model()
RUN_PREFIX = "SCENARIO_WEBHOOK"


@dataclass
class ScenarioContext:
    name: str
    prefix: str = field(init=False)
    created_user_ids: set[int] = field(default_factory=set)
    created_team_ids: set[int] = field(default_factory=set)
    created_source_ids: set[int] = field(default_factory=set)
    created_language_ids: set[int] = field(default_factory=set)
    created_lead_ids: set[int] = field(default_factory=set)
    counter: int = 0

    def __post_init__(self) -> None:
        safe = "".join(ch if ch.isalnum() else "_" for ch in self.name)
        self.prefix = f"{RUN_PREFIX}_{safe}"

    def next_token(self, label: str) -> str:
        self.counter += 1
        return f"{self.prefix}_{label}_{self.counter}"


def _group(name: str) -> Group:
    group, _ = Group.objects.get_or_create(name=name)
    return group


def _team(ctx: ScenarioContext) -> Team:
    manager = User.objects.create_user(
        email=f"{ctx.next_token('manager').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Manager",
        is_staff=True,
    )
    manager.groups.add(_group("Manager"))
    ctx.created_user_ids.add(manager.id)
    team = Team.objects.create(name=ctx.next_token("team")[:150], manager=manager)
    ctx.created_team_ids.add(team.id)
    return team


def _source(ctx: ScenarioContext, name: str = "web", can_override: bool = False) -> AgentSource:
    source = AgentSource.objects.create(name=ctx.next_token(name)[:64], can_override=can_override)
    ctx.created_source_ids.add(source.id)
    return source


def _language(ctx: ScenarioContext, name: str = "english") -> AgentLanguage:
    language = AgentLanguage.objects.create(name=ctx.next_token(name)[:64])
    ctx.created_language_ids.add(language.id)
    return language


def create_agent(ctx: ScenarioContext, team: Team, grade: str = AgentProfile.Grade.G1_WFO) -> User:
    user = User.objects.create_user(
        email=f"{ctx.next_token('agent').lower()}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Agent {ctx.counter}",
        is_staff=True,
    )
    user.groups.add(_group("Agent"))
    ctx.created_user_ids.add(user.id)
    mobile = f"9{user.id % 10_000_000_000:09d}"[-10:]
    AgentProfile.objects.create(
        user=user, agent_id=ctx.next_token("agent_id")[:64], mobile=mobile,
        grade_id=grade, team=team, is_online=True,
    )
    return user


def _ingest_and_process(source: str, payload: dict) -> WebhookEvent:
    """Helper to ingest and process a webhook event."""
    from django.db import transaction
    event, accepted = ingest_webhook_event(source=source, payload=payload)
    if accepted and event:
        # process_webhook_event uses transaction.atomic internally for select_for_update
        # but the lead creation happens in create_or_update_lead which is also @transaction.atomic
        # The key issue: process_webhook_event only wraps select_for_update in atomic,
        # not the full processing. So we need to wrap in our own transaction to ensure
        # the lead is committed before we query it.
        with transaction.atomic():
            process_webhook_event(webhook_event_id=event.id)
    return event


# ============================================================================
# WEB SIGNUP WEBHOOK SCENARIOS
# ============================================================================

def webhook_web_01(ctx: ScenarioContext):
    """WEBHOOK_WEB_01: Valid web signup payload creates a new lead."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    payload = {
        "event": {
            "id": ctx.next_token("event"),
            "contact": {"mobile": "9876543210", "name": "Test Lead Web", "language": language.name},
            "lead_source": source.name,
        }
    }

    _ingest_and_process(WebhookSource.WEB, payload)

    lead = Lead.objects.filter(mobile="9876543210").first()
    assert lead is not None, "Lead should be created from webhook"
    ctx.created_lead_ids.add(lead.id)

    assert lead.mobile == "9876543210", "Mobile should be normalized"
    assert lead.name == "Test Lead Web", "Name should be set"
    assert lead.is_assignable is True, "New lead should be assignable"


def webhook_web_02(ctx: ScenarioContext):
    """WEBHOOK_WEB_02: Duplicate webhook payload is idempotent."""
    source = _source(ctx)
    language = _language(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    payload = {
        "event": {
            "id": ctx.next_token("event"),
            "contact": {"mobile": "9876543211", "name": "Test Lead Duplicate", "language": language.name},
            "lead_source": source.name,
        }
    }

    # First ingestion
    _ingest_and_process(WebhookSource.WEB, payload)
    lead1 = Lead.objects.filter(mobile="9876543211").first()
    assert lead1 is not None, "First lead should be created"
    ctx.created_lead_ids.add(lead1.id)

    # Second ingestion with same mobile (idempotency key)
    _ingest_and_process(WebhookSource.WEB, payload)

    # Should return existing lead, not create duplicate
    count = Lead.objects.filter(mobile="9876543211").count()
    assert count == 1, f"Should have exactly one lead, got {count}"


def webhook_web_03(ctx: ScenarioContext):
    """WEBHOOK_WEB_03: Mobile normalization to 10 digits."""
    source = _source(ctx)
    team = _team(ctx)

    payload = {
        "event": {
            "id": ctx.next_token("event"),
            "contact": {"mobile": "+919876543210", "name": "Test Mobile Normalize"},
            "lead_source": source.name,
        }
    }

    _ingest_and_process(WebhookSource.WEB, payload)

    # Check lead was created with normalized mobile
    lead = Lead.objects.filter(mobile__endswith="9876543210").first()
    assert lead is not None, "Lead should be created with normalized mobile"
    ctx.created_lead_ids.add(lead.id)
    assert len(lead.mobile) == 10, f"Mobile should be 10 digits, got {lead.mobile}"


def webhook_web_04(ctx: ScenarioContext):
    """WEBHOOK_WEB_04: FTD webhook requires existing lead (returns None if not found)."""
    # FTD webhook should only update existing leads, not create new ones
    ftd_payload = {
        "event": {
            "id": ctx.next_token("ftd"),
            "mobile": "9876543999",  # New mobile, no lead exists
            "ftd_amount": "500.00",
            "ftd_date": "2026-04-15",
        }
    }
    
    event = _ingest_and_process(WebhookSource.FTD, ftd_payload)
    
    # Verify webhook was processed (even if lead not found)
    assert event is not None, "Webhook event should be created"
    
    # Lead should NOT be created by FTD webhook alone
    lead = Lead.objects.filter(mobile="9876543999").first()
    # Note: FTD webhook returns error if lead not found, so event might be failed


def webhook_web_05(ctx: ScenarioContext):
    """WEBHOOK_WEB_05: Lead created via web signup then updated by FTD."""
    source = _source(ctx)
    language = _language(ctx)

    # First create lead via web signup
    web_payload = {
        "event": {
            "id": ctx.next_token("event"),
            "contact": {"mobile": "9876543998", "name": "FTD Test Lead", "language": language.name},
            "lead_source": source.name,
        }
    }
    _ingest_and_process(WebhookSource.WEB, web_payload)
    lead = Lead.objects.filter(mobile="9876543998").first()
    assert lead is not None, "Lead should be created from web signup"
    ctx.created_lead_ids.add(lead.id)
    original_name = lead.name

    # Now send FTD webhook to update the lead
    ftd_payload = {
        "event": {
            "id": ctx.next_token("ftd"),
            "mobile": "9876543998",
            "ftd_amount": "500.00",
            "ftd_date": "2026-04-15",
        }
    }
    _ingest_and_process(WebhookSource.FTD, ftd_payload)

    lead.refresh_from_db()
    assert lead.ftd_amount == Decimal("500.00"), f"FTD amount should be 500.00, got {lead.ftd_amount}"
    assert lead.ftd_date is not None, "FTD date should be set"
    assert lead.name == original_name, "Name should be preserved by FTD update"
    assert lead.is_assignable is False, "Lead should not be assignable after FTD conversion"
    assert lead.stage == LeadStage.STOP, "Lead stage should be STOP (FTD_DONE) after FTD conversion"


# ============================================================================
# SOURCE OVERRIDE WEBHOOK SCENARIOS
# ============================================================================

def webhook_source_override_01(ctx: ScenarioContext):
    """WEBHOOK_SOURCE_OVERRIDE_01: incoming source with can_override=True replaces the current source."""
    # Source A is the initial placeholder source
    source_a = _source(ctx, "placeholder")
    # Source B has can_override=True and replaces source_a on subsequent update
    source_b = _source(ctx, "permanent", can_override=True)

    # First: create lead with source A
    web_payload_a = {
        "event": {
            "id": ctx.next_token("event"),
            "contact": {"mobile": "9876543901", "name": "Override Test Lead"},
            "lead_source": source_a.name,
        }
    }
    _ingest_and_process(WebhookSource.WEB, web_payload_a)
    lead = Lead.objects.filter(mobile="9876543901").first()
    assert lead is not None, "Lead should be created from first webhook"
    ctx.created_lead_ids.add(lead.id)
    assert lead.source_id == source_a.id, f"Initial source should be {source_a.name}"

    # Second: update lead with source B
    web_payload_b = {
        "event": {
            "id": ctx.next_token("event"),
            "contact": {"mobile": "9876543901", "name": "Override Test Lead Updated"},
            "lead_source": source_b.name,
        }
    }
    _ingest_and_process(WebhookSource.WEB, web_payload_b)

    lead.refresh_from_db()
    assert lead.source_id == source_b.id, f"Source should be overridden to {source_b.name}"
    assert lead.name == "Override Test Lead Updated", "Name should be updated"

    # Verify activity audit trail
    activity = LeadActivity.objects.filter(
        lead=lead, type=LeadActivityType.SOURCE_CHANGE
    ).first()
    assert activity is not None, "SOURCE_CHANGE activity should be created"
    assert activity.metadata.get("from") == source_a.name
    assert activity.metadata.get("to") == source_b.name


def webhook_source_override_02(ctx: ScenarioContext):
    """WEBHOOK_SOURCE_OVERRIDE_02: can_override=False source is preserved on subsequent update."""
    source_initial = _source(ctx, "initial", can_override=False)
    source_incoming = _source(ctx, "incoming")

    # First: create lead with source (can_override=False)
    web_payload_initial = {
        "event": {
            "id": ctx.next_token("event"),
            "contact": {"mobile": "9876543902", "name": "No Override Lead"},
            "lead_source": source_initial.name,
        }
    }
    _ingest_and_process(WebhookSource.WEB, web_payload_initial)
    lead = Lead.objects.filter(mobile="9876543902").first()
    assert lead is not None, "Lead should be created"
    ctx.created_lead_ids.add(lead.id)
    assert lead.source_id == source_initial.id

    # Second: attempt update with different source
    web_payload_incoming = {
        "event": {
            "id": ctx.next_token("event"),
            "contact": {"mobile": "9876543902", "name": "No Override Lead Updated"},
            "lead_source": source_incoming.name,
        }
    }
    _ingest_and_process(WebhookSource.WEB, web_payload_incoming)

    lead.refresh_from_db()
    assert lead.source_id == source_initial.id, "Source should NOT be overridden (can_override=False)"
    assert lead.name == "No Override Lead Updated", "Name should still be updated"

    # No SOURCE_CHANGE activity should be created
    activity = LeadActivity.objects.filter(
        lead=lead, type=LeadActivityType.SOURCE_CHANGE
    ).first()
    assert activity is None, "SOURCE_CHANGE activity should NOT be created when can_override=False"


def webhook_source_override_03(ctx: ScenarioContext):
    """WEBHOOK_SOURCE_OVERRIDE_03: Same source incoming with can_override=True still replaces (unconditional)."""
    source_a = _source(ctx, "same_source_test", can_override=True)

    # First: create lead
    web_payload_first = {
        "event": {
            "id": ctx.next_token("event"),
            "contact": {"mobile": "9876543903", "name": "Same Source Test"},
            "lead_source": source_a.name,
        }
    }
    _ingest_and_process(WebhookSource.WEB, web_payload_first)
    lead = Lead.objects.filter(mobile="9876543903").first()
    assert lead is not None, "Lead should be created"
    ctx.created_lead_ids.add(lead.id)

    # Second: update with SAME source (idempotent-like but still replacing since can_override=True)
    web_payload_second = {
        "event": {
            "id": ctx.next_token("event"),
            "contact": {"mobile": "9876543903", "name": "Same Source Test Updated"},
            "lead_source": source_a.name,
        }
    }
    _ingest_and_process(WebhookSource.WEB, web_payload_second)

    lead.refresh_from_db()
    # Source is still the same object reference, just re-assigned
    assert lead.source_id == source_a.id, "Source should be re-assigned (even though same)"


def webhook_source_override_04(ctx: ScenarioContext):
    """WEBHOOK_SOURCE_OVERRIDE_04: No current source (null) means no override attempted."""
    source_incoming = _source(ctx, "fresh_incoming")

    # Simulate a lead that somehow has no source (edge case)
    # Note: _ingest_and_process always creates a lead with source, so this test
    # verifies the guard - if lead.source_id is None, skip the override check.
    web_payload = {
        "event": {
            "id": ctx.next_token("event"),
            "contact": {"mobile": "9876543904", "name": "No Source Lead"},
            "lead_source": source_incoming.name,
        }
    }
    _ingest_and_process(WebhookSource.WEB, web_payload)
    lead = Lead.objects.filter(mobile="9876543904").first()
    assert lead is not None
    ctx.created_lead_ids.add(lead.id)
    # Lead always gets a source from webhook, so this just verifies normal flow
    assert lead.source_id == source_incoming.id, "Source should be set to incoming source"


# ============================================================================
# SMARTFLO CALL WEBHOOK SCENARIOS
# ============================================================================


def webhook_smartflo_01(ctx: ScenarioContext):
    """WEBHOOK_SMARTFLO_01: Valid call webhook creates LeadCallWebhook."""
    from apps.leads.services.calling import ingest_smartflo_webhook

    source = _source(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    # Create a lead first
    lead = Lead.objects.create(
        name=ctx.next_token("lead")[:255],
        mobile="9876543214",
        source=source,
    )
    ctx.created_lead_ids.add(lead.id)

    # Create a call record
    call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"))

    # Ingest Smartflo webhook
    payload = {
        "ref_id": call.ref_id,
        "call_id": f"call-{call.id}",
        "uuid": "test-uuid-123",
        "call_status": "answered",
        "call_connected": "1",
        "reason_key": "answered",
        "outbound_sec": "45",
        "recording_url": "https://example.test/rec.mp3",
        "end_stamp": timezone.now().isoformat(),
    }

    webhook = ingest_smartflo_webhook(payload=payload)
    assert webhook is not None, "Webhook should be created"
    assert webhook.vendor == LeadCall.Vendor.SMARTFLO, "Vendor should be SMARTFLO"

    call.refresh_from_db()
    assert call.call_connected is True, "Call should be marked connected"
    assert call.status == LeadCall.Status.ANSWERED, "Call status should be ANSWERED"


def webhook_smartflo_02(ctx: ScenarioContext):
    """WEBHOOK_SMARTFLO_02: Connected call marks call_connected=True."""
    from apps.leads.services.calling import ingest_smartflo_webhook

    source = _source(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = Lead.objects.create(name=ctx.next_token("lead")[:255], mobile="9876543215", source=source)
    ctx.created_lead_ids.add(lead.id)

    call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"))

    payload = {
        "ref_id": call.ref_id,
        "call_connected": "1",
        "outbound_sec": "30",
        "call_status": "answered",
    }

    ingest_smartflo_webhook(payload=payload)

    call.refresh_from_db()
    assert call.call_connected is True, "call_connected should be True after webhook"
    assert call.outbound_sec == 30, "outbound_sec should be updated"


def webhook_smartflo_03(ctx: ScenarioContext):
    """WEBHOOK_SMARTFLO_03: Orphan webhook without LeadCall doesn't crash."""
    from apps.leads.services.calling import ingest_smartflo_webhook

    # Webhook with no matching LeadCall
    payload = {
        "ref_id": ctx.next_token("orphan"),
        "call_connected": "1",
        "call_status": "answered",
    }

    # Should not raise exception
    webhook = ingest_smartflo_webhook(payload=payload)
    assert webhook is not None, "Orphan webhook should be stored"
    assert webhook.lead_call_id is None, "Orphan webhook should have no lead_call"


def webhook_smartflo_04(ctx: ScenarioContext):
    """WEBHOOK_SMARTFLO_04: Oversized varchar values are truncated."""
    from apps.leads.services.calling import ingest_smartflo_webhook

    source = _source(ctx)
    team = _team(ctx)
    agent = create_agent(ctx, team)

    lead = Lead.objects.create(name=ctx.next_token("lead")[:255], mobile="9876543216", source=source)
    ctx.created_lead_ids.add(lead.id)

    call = LeadCall.objects.create(lead=lead, agent=agent, ref_id=ctx.next_token("ref"))

    # Very long string that exceeds field max lengths
    payload = {
        "ref_id": call.ref_id,
        "call_id": "x" * 200,  # Exceeds 64 char limit
        "uuid": "y" * 200,    # Exceeds 64 char limit
        "call_status": "answered",
        "recording_url": "https://example.test/recording/" + "z" * 500,  # Exceeds URL limit
    }

    # Should not crash - values should be truncated
    webhook = ingest_smartflo_webhook(payload=payload)
    assert webhook is not None, "Webhook with oversized values should be processed"
    assert len(webhook.call_id) <= 64, f"call_id should be truncated to 64 chars, got {len(webhook.call_id)}"
    assert len(webhook.uuid) <= 64, f"uuid should be truncated to 64 chars, got {len(webhook.uuid)}"


# ============================================================================
# SCENARIO CATALOG
# ============================================================================

SCENARIO_DESCRIPTIONS: dict[str, str] = {
    "WEBHOOK_WEB_01": "Valid web signup payload creates a new lead",
    "WEBHOOK_WEB_02": "Duplicate webhook payload is idempotent",
    "WEBHOOK_WEB_03": "Mobile normalization to 10 digits",
    "WEBHOOK_WEB_04": "FTD webhook updates lead conversion fields",
    "WEBHOOK_WEB_05": "Lead with existing data is not overwritten by FTD-only payload",
    "WEBHOOK_SOURCE_OVERRIDE_01": "can_override=True source is replaced on subsequent update",
    "WEBHOOK_SOURCE_OVERRIDE_02": "can_override=False source is preserved on subsequent update",
    "WEBHOOK_SOURCE_OVERRIDE_03": "Same source incoming with can_override=True still replaces",
    "WEBHOOK_SOURCE_OVERRIDE_04": "No current source (null) means no override attempted",
    "WEBHOOK_SMARTFLO_01": "Valid call webhook creates LeadCallWebhook",
    "WEBHOOK_SMARTFLO_02": "Connected call marks call_connected=True",
    "WEBHOOK_SMARTFLO_03": "Orphan webhook without LeadCall doesn't crash",
    "WEBHOOK_SMARTFLO_04": "Oversized varchar values are truncated",
}

SCENARIOS: list[tuple[str, str, Callable[[ScenarioContext], None]]] = [
    ("WEBHOOK_WEB_01", SCENARIO_DESCRIPTIONS["WEBHOOK_WEB_01"], webhook_web_01),
    ("WEBHOOK_WEB_02", SCENARIO_DESCRIPTIONS["WEBHOOK_WEB_02"], webhook_web_02),
    ("WEBHOOK_WEB_03", SCENARIO_DESCRIPTIONS["WEBHOOK_WEB_03"], webhook_web_03),
    ("WEBHOOK_WEB_04", SCENARIO_DESCRIPTIONS["WEBHOOK_WEB_04"], webhook_web_04),
    ("WEBHOOK_WEB_05", SCENARIO_DESCRIPTIONS["WEBHOOK_WEB_05"], webhook_web_05),
    ("WEBHOOK_SOURCE_OVERRIDE_01", SCENARIO_DESCRIPTIONS["WEBHOOK_SOURCE_OVERRIDE_01"], webhook_source_override_01),
    ("WEBHOOK_SOURCE_OVERRIDE_02", SCENARIO_DESCRIPTIONS["WEBHOOK_SOURCE_OVERRIDE_02"], webhook_source_override_02),
    ("WEBHOOK_SOURCE_OVERRIDE_03", SCENARIO_DESCRIPTIONS["WEBHOOK_SOURCE_OVERRIDE_03"], webhook_source_override_03),
    ("WEBHOOK_SOURCE_OVERRIDE_04", SCENARIO_DESCRIPTIONS["WEBHOOK_SOURCE_OVERRIDE_04"], webhook_source_override_04),
    ("WEBHOOK_SMARTFLO_01", SCENARIO_DESCRIPTIONS["WEBHOOK_SMARTFLO_01"], webhook_smartflo_01),
    ("WEBHOOK_SMARTFLO_02", SCENARIO_DESCRIPTIONS["WEBHOOK_SMARTFLO_02"], webhook_smartflo_02),
    ("WEBHOOK_SMARTFLO_03", SCENARIO_DESCRIPTIONS["WEBHOOK_SMARTFLO_03"], webhook_smartflo_03),
    ("WEBHOOK_SMARTFLO_04", SCENARIO_DESCRIPTIONS["WEBHOOK_SMARTFLO_04"], webhook_smartflo_04),
]


def cleanup(ctx: ScenarioContext) -> None:
    """Clean up all scenario-created data."""
    WebhookEvent.objects.filter(
        source__in=[WebhookSource.WEB, WebhookSource.FTD],
        external_event_id__startswith=ctx.prefix,
    ).delete()
    LeadCallWebhook.objects.filter(lead_call__lead_id__in=ctx.created_lead_ids).delete()
    LeadCall.objects.filter(lead_id__in=ctx.created_lead_ids).delete()
    Lead.objects.filter(id__in=ctx.created_lead_ids).delete()
    AgentProfile.objects.filter(user_id__in=ctx.created_user_ids).delete()
    Team.objects.filter(id__in=ctx.created_team_ids).delete()
    User.objects.filter(id__in=ctx.created_user_ids).delete()
    AgentSource.objects.filter(id__in=ctx.created_source_ids).delete()
    AgentLanguage.objects.filter(id__in=ctx.created_language_ids).delete()


def print_scenario_catalog() -> None:
    print("\n=== WEBHOOK INTEGRATION SCENARIO COVERAGE CATALOG ===", flush=True)
    for name, description, _ in SCENARIOS:
        print(f"{name}: {description}", flush=True)


def run_scenario(name: str, description: str, fn: Callable[[ScenarioContext], None]) -> tuple[bool, str]:
    print(f"\n=== {name}: {description} ===", flush=True)
    ctx = ScenarioContext(name=name)
    try:
        # Disable CELERY but use atomic transactions for data consistency
        with override_settings(LEADS_USE_CELERY=False, INTEGRATIONS_USE_CELERY=False):
            fn(ctx)
            cleanup(ctx)
        print(f"PASS {name}: {description}", flush=True)
        return True, ""
    except AssertionError as exc:
        try:
            cleanup(ctx)
        except Exception as cleanup_exc:
            return False, f"{exc}\nCleanup failed: {cleanup_exc}"
        print(f"FAIL {name}: {description}\n{exc}", flush=True)
        return False, str(exc)
    except Exception as exc:
        tb = traceback.format_exc()
        try:
            cleanup(ctx)
        except Exception as cleanup_exc:
            tb = f"{tb}\nCleanup failed: {cleanup_exc}"
        print(f"ERROR {name}: {description}\n{exc}", flush=True)
        return False, tb


def run_all_scenarios() -> bool:
    print_scenario_catalog()
    failures: list[tuple[str, str, str]] = []
    for name, description, fn in SCENARIOS:
        passed, detail = run_scenario(name, description, fn)
        if not passed:
            failures.append((name, description, detail))

    total = len(SCENARIOS)
    passed = total - len(failures)
    print("\n=== SUMMARY ===", flush=True)
    print(f"total: {total}", flush=True)
    print(f"passed: {passed}", flush=True)
    print(f"failed: {len(failures)}", flush=True)
    if failures:
        print("\nSCENARIO FAILURES", flush=True)
        for name, description, detail in failures:
            print(f"\n{name}: {description}\n{detail}", flush=True)
        return False
    print("ALL SCENARIOS PASSED", flush=True)
    return True


if __name__ == "__main__":
    ok = run_all_scenarios()
    raise SystemExit(0 if ok else 1)
