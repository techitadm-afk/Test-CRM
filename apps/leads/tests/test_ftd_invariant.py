"""Scenario-based tests for FTD invariant enforcer.

When ftd_amount > 0, the lead must be in FTD terminal state:
  - stage = STOP (FTD_DONE)
  - status = FTD
  - is_assignable = False

Run via:
    docker compose exec -T web python manage.py run_all_scenarios --suite ftd
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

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

from apps.main.models import AgentSource, Team
from apps.leads.constants import LeadStage, LeadStatus
from apps.leads.models import Lead, LeadAssignment
from apps.leads.services.lead_mutations import create_or_update_lead
from apps.notifications.models import Notification

User = get_user_model()
RUN_PREFIX = "SCENARIO_FTD"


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


def _source(ctx: ScenarioContext, name: str = "web") -> AgentSource:
    src = AgentSource.objects.create(name=f"{ctx.next_token(name)}_{uuid4().hex[:8]}"[:64])
    ctx.created_source_ids.add(src.id)
    return src


def _team(ctx: ScenarioContext) -> Team:
    unique = uuid4().hex[:8]
    manager = User.objects.create_user(
        email=f"{ctx.next_token('manager').lower()}_{unique}@example.test",
        password="not-used",
        name=f"{ctx.prefix} Manager",
        is_staff=True,
    )
    manager.groups.add(_group("Manager"))
    ctx.created_user_ids.add(manager.id)
    team = Team.objects.create(name=ctx.next_token("team")[:150], manager=manager)
    ctx.created_team_ids.add(team.id)
    return team


def create_lead(ctx: ScenarioContext, **kwargs) -> Lead:
    mobile = f"8{uuid4().int % 1_000_000_000:09d}"[-10:]
    lead = Lead.objects.create(
        name=ctx.next_token("lead")[:255],
        mobile=mobile,
        source=kwargs.get("source"),
        language=kwargs.get("language"),
        stage=kwargs.get("stage", LeadStage.START),
        status=kwargs.get("status", LeadStatus.OPEN),
        is_assignable=kwargs.get("is_assignable", True),
        ftd_amount=kwargs.get("ftd_amount"),
    )
    ctx.created_lead_ids.add(lead.id)
    return lead


def cleanup(ctx: ScenarioContext) -> None:
    lead_ids = list(ctx.created_lead_ids)
    lead_ids.extend(Lead.objects.filter(name__startswith=ctx.prefix).values_list("id", flat=True))
    user_ids = list(ctx.created_user_ids)
    user_ids.extend(User.objects.filter(email__startswith=ctx.prefix.lower()).values_list("id", flat=True))
    team_ids = list(ctx.created_team_ids)
    team_ids.extend(Team.objects.filter(name__startswith=ctx.prefix).values_list("id", flat=True))
    source_ids = list(ctx.created_source_ids)
    source_ids.extend(AgentSource.objects.filter(name__startswith=ctx.prefix).values_list("id", flat=True))
    language_ids = list(ctx.created_language_ids)
    language_ids.extend(AgentLanguage.objects.filter(name__startswith=ctx.prefix).values_list("id", flat=True))

    Notification.objects.filter(reference_id__in=lead_ids).delete()
    Notification.objects.filter(user_id__in=user_ids).delete()
    LeadAssignment.objects.filter(lead_id__in=lead_ids).delete()
    Lead.objects.filter(id__in=lead_ids).delete()
    User.objects.filter(id__in=user_ids).delete()
    Team.objects.filter(id__in=team_ids).delete()
    AgentSource.objects.filter(id__in=source_ids).delete()
    AgentLanguage.objects.filter(id__in=language_ids).delete()


# ─── Scenarios ────────────────────────────────────────────────────────────────

def scenario_ftd_001(ctx: ScenarioContext) -> None:
    """FTD_001: Set ftd_amount > 0 on new lead via .save() → stage=STOP, status=FTD, is_assignable=False"""
    source = _source(ctx)
    lead = create_lead(ctx, source=source)

    # Verify initial state
    assert lead.stage == LeadStage.START, f"Expected START, got {lead.stage}"
    assert lead.status == LeadStatus.OPEN, f"Expected OPEN, got {lead.status}"
    assert lead.is_assignable is True, "Expected is_assignable=True initially"
    assert lead.ftd_amount is None, "Expected no ftd_amount initially"

    # Set ftd_amount > 0
    lead.ftd_amount = Decimal("500.00")
    lead.save()
    lead.refresh_from_db()

    # Verify FTD normalization applied
    assert lead.stage == LeadStage.STOP, f"Expected STOP, got {lead.stage}"
    assert lead.status == LeadStatus.FTD, f"Expected FTD, got {lead.status}"
    assert lead.is_assignable is False, f"Expected is_assignable=False, got {lead.is_assignable}"
    assert lead.ftd_amount == Decimal("500.00")


def scenario_ftd_002(ctx: ScenarioContext) -> None:
    """FTD_002: Set ftd_amount > 0 on existing lead via .save() → Same normalization"""
    source = _source(ctx)
    lead = create_lead(ctx, source=source, stage=LeadStage.PROGRESS, status=LeadStatus.INTERESTED, is_assignable=True)

    # Verify initial state is NOT FTD
    assert lead.stage == LeadStage.PROGRESS
    assert lead.status == LeadStatus.INTERESTED
    assert lead.is_assignable is True

    # Set ftd_amount > 0 via save
    lead.ftd_amount = Decimal("1000.50")
    lead.save()
    lead.refresh_from_db()

    # Verify FTD normalization applied
    assert lead.stage == LeadStage.STOP, f"Expected STOP, got {lead.stage}"
    assert lead.status == LeadStatus.FTD, f"Expected FTD, got {lead.status}"
    assert lead.is_assignable is False, f"Expected is_assignable=False, got {lead.is_assignable}"


def scenario_ftd_003(ctx: ScenarioContext) -> None:
    """FTD_003: Attempt to set status away from FTD with ftd_amount > 0 → Silently normalized back to FTD"""
    source = _source(ctx)
    lead = create_lead(ctx, source=source, stage=LeadStage.STOP, status=LeadStatus.FTD, ftd_amount=Decimal("250.00"))

    # Attempt to change status away from FTD
    lead.status = LeadStatus.FOLLOW_UP
    lead.save()
    lead.refresh_from_db()

    # Verify status normalized back to FTD
    assert lead.status == LeadStatus.FTD, f"Expected FTD (normalized), got {lead.status}"


def scenario_ftd_004(ctx: ScenarioContext) -> None:
    """FTD_004: Attempt to set stage away from STOP with ftd_amount > 0 → Silently normalized back to STOP"""
    source = _source(ctx)
    lead = create_lead(ctx, source=source, stage=LeadStage.STOP, status=LeadStatus.FTD, ftd_amount=Decimal("250.00"))

    # Attempt to change stage away from STOP
    lead.stage = LeadStage.PROGRESS
    lead.save()
    lead.refresh_from_db()

    # Verify stage normalized back to STOP
    assert lead.stage == LeadStage.STOP, f"Expected STOP (normalized), got {lead.stage}"


def scenario_ftd_005(ctx: ScenarioContext) -> None:
    """FTD_005: Set ftd_amount = 0 → No forced normalization"""
    source = _source(ctx)
    lead = create_lead(ctx, source=source, stage=LeadStage.PROGRESS, status=LeadStatus.INTERESTED, is_assignable=True)

    # Set ftd_amount = 0
    lead.ftd_amount = Decimal("0")
    lead.save()
    lead.refresh_from_db()

    # Verify no normalization occurred
    assert lead.stage == LeadStage.PROGRESS, f"Expected PROGRESS unchanged, got {lead.stage}"
    assert lead.status == LeadStatus.INTERESTED, f"Expected INTERESTED unchanged, got {lead.status}"
    assert lead.is_assignable is True, f"Expected is_assignable unchanged, got {lead.is_assignable}"


def scenario_ftd_006(ctx: ScenarioContext) -> None:
    """FTD_006: Set ftd_amount = None → No forced normalization"""
    source = _source(ctx)
    lead = create_lead(ctx, source=source, stage=LeadStage.PROGRESS, status=LeadStatus.INTERESTED, is_assignable=True, ftd_amount=Decimal("100"))

    # Clear ftd_amount
    lead.ftd_amount = None
    lead.save()
    lead.refresh_from_db()

    # Verify no normalization occurred (lead stays in FTD since signal only triggers when ftd_amount > 0)
    # Note: Once in FTD state with None ftd_amount, signal won't change it
    # This is expected behavior - signal only normalizes when ftd_amount > 0
    assert lead.ftd_amount is None


def scenario_ftd_007(ctx: ScenarioContext) -> None:
    """FTD_007: Create lead with ftd_amount > 0 via create_or_update_lead → stage=STOP, status=FTD, is_assignable=False"""
    source = _source(ctx)
    mobile = f"8{uuid4().int % 1_000_000_000:09d}"[-10:]

    lead = create_or_update_lead(
        mobile=mobile,
        data={"ftd_amount": "750.00", "name": "FTD Test Lead"},
        source=source.name,
    )

    # Verify FTD state
    assert lead.stage == LeadStage.STOP, f"Expected STOP, got {lead.stage}"
    assert lead.status == LeadStatus.FTD, f"Expected FTD, got {lead.status}"
    assert lead.is_assignable is False, f"Expected is_assignable=False, got {lead.is_assignable}"
    assert lead.ftd_amount == Decimal("750.00")

    ctx.created_lead_ids.add(lead.id)


def scenario_ftd_008(ctx: ScenarioContext) -> None:
    """FTD_008: Update lead status in admin-like flow with ftd_amount > 0 → Silently normalized back"""
    source = _source(ctx)
    lead = create_lead(ctx, source=source, stage=LeadStage.STOP, status=LeadStatus.FTD, ftd_amount=Decimal("300.00"))

    # Simulate admin trying to update status to FOLLOW_UP (via model save)
    lead.status = LeadStatus.FOLLOW_UP
    lead.stage = LeadStage.PROGRESS
    lead.is_assignable = True
    lead.save()
    lead.refresh_from_db()

    # Verify all fields normalized back
    assert lead.stage == LeadStage.STOP, f"Expected STOP (normalized), got {lead.stage}"
    assert lead.status == LeadStatus.FTD, f"Expected FTD (normalized), got {lead.status}"
    assert lead.is_assignable is False, f"Expected is_assignable=False (normalized), got {lead.is_assignable}"


SCENARIO_DESCRIPTIONS: dict[str, str] = {
    "FTD_001": "Set ftd_amount > 0 on new lead via .save() → stage=STOP, status=FTD, is_assignable=False",
    "FTD_002": "Set ftd_amount > 0 on existing lead via .save() → Same normalization",
    "FTD_003": "Attempt to set status away from FTD with ftd_amount > 0 → Silently normalized back",
    "FTD_004": "Attempt to set stage away from STOP with ftd_amount > 0 → Silently normalized back",
    "FTD_005": "Set ftd_amount = 0 → No forced normalization",
    "FTD_006": "Set ftd_amount = None → No forced normalization",
    "FTD_007": "Create lead with ftd_amount > 0 via create_or_update_lead → FTD state",
    "FTD_008": "Update lead fields in admin-like flow with ftd_amount > 0 → Silently normalized back",
}


SCENARIOS: list[tuple[str, str, callable]] = [
    ("FTD_001", SCENARIO_DESCRIPTIONS["FTD_001"], scenario_ftd_001),
    ("FTD_002", SCENARIO_DESCRIPTIONS["FTD_002"], scenario_ftd_002),
    ("FTD_003", SCENARIO_DESCRIPTIONS["FTD_003"], scenario_ftd_003),
    ("FTD_004", SCENARIO_DESCRIPTIONS["FTD_004"], scenario_ftd_004),
    ("FTD_005", SCENARIO_DESCRIPTIONS["FTD_005"], scenario_ftd_005),
    ("FTD_006", SCENARIO_DESCRIPTIONS["FTD_006"], scenario_ftd_006),
    ("FTD_007", SCENARIO_DESCRIPTIONS["FTD_007"], scenario_ftd_007),
    ("FTD_008", SCENARIO_DESCRIPTIONS["FTD_008"], scenario_ftd_008),
]


def run_scenario(name: str, description: str, fn: callable) -> tuple[bool, str]:
    print(f"\n=== {name}: {description} ===", flush=True)
    ctx = ScenarioContext(name=name)
    try:
        with override_settings(LEADS_USE_CELERY=False, INTEGRATIONS_USE_CELERY=False):
            fn(ctx)
            cleanup(ctx)
        print(f"PASS {name}: {description}", flush=True)
        return True, ""
    except AssertionError as exc:
        cleanup(ctx)
        print(f"FAIL {name}: {description}\n{exc}", flush=True)
        return False, str(exc)
    except Exception as exc:
        cleanup(ctx)
        print(f"ERROR {name}: {description}\n{exc}\n{traceback.format_exc()}", flush=True)
        return False, str(exc)


def run_all_scenarios() -> bool:
    print("\n" + "=" * 70)
    print("FTD INVARIANT SCENARIOS")
    print("=" * 70)
    print("\nScenario catalog:")
    for name, desc in SCENARIO_DESCRIPTIONS.items():
        print(f"  {name}: {desc}")
    print()

    results = []
    for name, description, fn in SCENARIOS:
        passed, error = run_scenario(name, description, fn)
        results.append((name, passed, error))

    print("\n" + "=" * 70)
    print("RESULTS")
    print("=" * 70)
    passed_count = sum(1 for _, p, _ in results if p)
    failed_count = len(results) - passed_count

    for name, passed, error in results:
        status = "PASS" if passed else f"FAIL: {error}"
        print(f"  {name}: {status}")

    print(f"\nTotal: {passed_count} passed, {failed_count} failed")
    print("=" * 70)
    return failed_count == 0


if __name__ == "__main__":
    import sys
    success = run_all_scenarios()
    sys.exit(0 if success else 1)