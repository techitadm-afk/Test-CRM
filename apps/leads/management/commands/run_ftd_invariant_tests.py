"""Run FTD invariant scenario tests.

Run directly:
    python apps/leads/tests/test_ftd_invariant.py

Or via Django management command:
    docker compose exec -T web python manage.py run_ftd_invariant_tests
"""
from __future__ import annotations

import traceback
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Callable
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand
from django.test.utils import override_settings

from apps.main.models import AgentLanguage, AgentSource, Team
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


class Command(BaseCommand):
    help = "Run FTD invariant scenario tests"

    def add_arguments(self, parser):
        parser.add_argument(
            "--parallel",
            type=int,
            default=1,
            help="Number of parallel test processes (default: 1).",
        )
        parser.add_argument(
            "--failfast",
            action="store_true",
            help="Stop test run immediately at first failure.",
        )

    def _group(self, name: str) -> Group:
        group, _ = Group.objects.get_or_create(name=name)
        return group

    def _source(self, ctx: ScenarioContext, name: str = "web") -> AgentSource:
        src = AgentSource.objects.create(name=f"{ctx.next_token(name)}_{uuid4().hex[:8]}"[:64])
        ctx.created_source_ids.add(src.id)
        return src

    def _language(self, ctx: ScenarioContext, name: str = "english") -> AgentLanguage:
        lang = AgentLanguage.objects.create(name=f"{ctx.next_token(name)}_{uuid4().hex[:8]}"[:64])
        ctx.created_language_ids.add(lang.id)
        return lang

    def _team(self, ctx: ScenarioContext) -> Team:
        unique = uuid4().hex[:8]
        manager = User.objects.create_user(
            email=f"{ctx.next_token('manager').lower()}_{unique}@example.test",
            password="not-used",
            name=f"{ctx.prefix} Manager",
            is_staff=True,
        )
        manager.groups.add(self._group("Manager"))
        ctx.created_user_ids.add(manager.id)
        team = Team.objects.create(name=ctx.next_token("team")[:150])
        team.managers.add(manager)
        ctx.created_team_ids.add(team.id)
        return team

    def create_lead(self, ctx: ScenarioContext, **kwargs) -> Lead:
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

    def cleanup(self, ctx: ScenarioContext) -> None:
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

    def run_scenario(
        self, name: str, description: str, fn: Callable[[ScenarioContext], None]
    ) -> tuple[bool, str]:
        ctx = ScenarioContext(name=name)
        try:
            with override_settings(LEADS_USE_CELERY=False, INTEGRATIONS_USE_CELERY=False):
                fn(ctx)
                self.cleanup(ctx)
            self.stdout.write(self.style.SUCCESS(f"PASS {name}: {description}"))
            return True, ""
        except AssertionError as exc:
            self.cleanup(ctx)
            self.stdout.write(self.style.ERROR(f"FAIL {name}: {description}\n{exc}"))
            return False, str(exc)
        except Exception as exc:
            self.cleanup(ctx)
            self.stdout.write(
                self.style.ERROR(f"ERROR {name}: {description}\n{exc}\n{traceback.format_exc()}")
            )
            return False, str(exc)

    def handle(self, *args, **options):
        failfast = options["failfast"]

        # ─── FTD_001 ───────────────────────────────────────────────────────
        def scenario_ftd_001(ctx: ScenarioContext) -> None:
            source = self._source(ctx)
            lead = self.create_lead(ctx, source=source)
            assert lead.stage == LeadStage.START
            assert lead.status == LeadStatus.OPEN
            assert lead.is_assignable is True
            assert lead.ftd_amount is None

            lead.ftd_amount = Decimal("500.00")
            lead.save()
            lead.refresh_from_db()

            assert lead.stage == LeadStage.STOP, f"Expected STOP, got {lead.stage}"
            assert lead.status == LeadStatus.FTD, f"Expected FTD, got {lead.status}"
            assert lead.is_assignable is False
            assert lead.ftd_amount == Decimal("500.00")

        # ─── FTD_002 ───────────────────────────────────────────────────────
        def scenario_ftd_002(ctx: ScenarioContext) -> None:
            source = self._source(ctx)
            lead = self.create_lead(
                ctx, source=source, stage=LeadStage.PROGRESS, status=LeadStatus.INTERESTED, is_assignable=True
            )
            assert lead.stage == LeadStage.PROGRESS
            assert lead.status == LeadStatus.INTERESTED

            lead.ftd_amount = Decimal("1000.50")
            lead.save()
            lead.refresh_from_db()

            assert lead.stage == LeadStage.STOP, f"Expected STOP, got {lead.stage}"
            assert lead.status == LeadStatus.FTD, f"Expected FTD, got {lead.status}"
            assert lead.is_assignable is False

        # ─── FTD_003 ───────────────────────────────────────────────────────
        def scenario_ftd_003(ctx: ScenarioContext) -> None:
            source = self._source(ctx)
            lead = self.create_lead(
                ctx, source=source, stage=LeadStage.STOP, status=LeadStatus.FTD, ftd_amount=Decimal("250.00")
            )

            lead.status = LeadStatus.FOLLOW_UP
            lead.save()
            lead.refresh_from_db()

            assert lead.status == LeadStatus.FTD, f"Expected FTD (normalized), got {lead.status}"

        # ─── FTD_004 ───────────────────────────────────────────────────────
        def scenario_ftd_004(ctx: ScenarioContext) -> None:
            source = self._source(ctx)
            lead = self.create_lead(
                ctx, source=source, stage=LeadStage.STOP, status=LeadStatus.FTD, ftd_amount=Decimal("250.00")
            )

            lead.stage = LeadStage.PROGRESS
            lead.save()
            lead.refresh_from_db()

            assert lead.stage == LeadStage.STOP, f"Expected STOP (normalized), got {lead.stage}"

        # ─── FTD_005 ───────────────────────────────────────────────────────
        def scenario_ftd_005(ctx: ScenarioContext) -> None:
            source = self._source(ctx)
            lead = self.create_lead(
                ctx, source=source, stage=LeadStage.PROGRESS, status=LeadStatus.INTERESTED, is_assignable=True
            )

            lead.ftd_amount = Decimal("0")
            lead.save()
            lead.refresh_from_db()

            assert lead.stage == LeadStage.PROGRESS
            assert lead.status == LeadStatus.INTERESTED
            assert lead.is_assignable is True

        # ─── FTD_006 ───────────────────────────────────────────────────────
        def scenario_ftd_006(ctx: ScenarioContext) -> None:
            source = self._source(ctx)
            lead = self.create_lead(
                ctx, source=source, stage=LeadStage.PROGRESS, status=LeadStatus.INTERESTED, is_assignable=True,
                ftd_amount=Decimal("100")
            )

            lead.ftd_amount = None
            lead.save()
            lead.refresh_from_db()

            assert lead.ftd_amount is None

        # ─── FTD_007 ───────────────────────────────────────────────────────
        def scenario_ftd_007(ctx: ScenarioContext) -> None:
            source = self._source(ctx)
            mobile = f"8{uuid4().int % 1_000_000_000:09d}"[-10:]

            lead = create_or_update_lead(
                mobile=mobile,
                data={"ftd_amount": "750.00", "name": "FTD Test Lead"},
                source=source.name,
            )

            assert lead.stage == LeadStage.STOP, f"Expected STOP, got {lead.stage}"
            assert lead.status == LeadStatus.FTD, f"Expected FTD, got {lead.status}"
            assert lead.is_assignable is False
            assert lead.ftd_amount == Decimal("750.00")

            ctx.created_lead_ids.add(lead.id)

        # ─── FTD_008 ───────────────────────────────────────────────────────
        def scenario_ftd_008(ctx: ScenarioContext) -> None:
            source = self._source(ctx)
            lead = self.create_lead(
                ctx, source=source, stage=LeadStage.STOP, status=LeadStatus.FTD, ftd_amount=Decimal("300.00")
            )

            lead.status = LeadStatus.FOLLOW_UP
            lead.stage = LeadStage.PROGRESS
            lead.is_assignable = True
            lead.save()
            lead.refresh_from_db()

            assert lead.stage == LeadStage.STOP, f"Expected STOP (normalized), got {lead.stage}"
            assert lead.status == LeadStatus.FTD, f"Expected FTD (normalized), got {lead.status}"
            assert lead.is_assignable is False

        scenarios = [
            ("FTD_001", "Set ftd_amount > 0 on new lead → stage=STOP, status=FTD, is_assignable=False", scenario_ftd_001),
            ("FTD_002", "Set ftd_amount > 0 on existing lead → Same normalization", scenario_ftd_002),
            ("FTD_003", "Attempt to set status away from FTD with ftd_amount > 0 → Silently normalized", scenario_ftd_003),
            ("FTD_004", "Attempt to set stage away from STOP with ftd_amount > 0 → Silently normalized", scenario_ftd_004),
            ("FTD_005", "Set ftd_amount = 0 → No forced normalization", scenario_ftd_005),
            ("FTD_006", "Set ftd_amount = None → No forced normalization", scenario_ftd_006),
            ("FTD_007", "Create lead with ftd_amount > 0 via create_or_update_lead → FTD state", scenario_ftd_007),
            ("FTD_008", "Update lead fields with ftd_amount > 0 → Silently normalized back", scenario_ftd_008),
        ]

        self.stdout.write("")
        self.stdout.write(self.style.HTTP_INFO("=" * 70))
        self.stdout.write(self.style.HTTP_INFO("FTD INVARIANT SCENARIOS"))
        self.stdout.write(self.style.HTTP_INFO("=" * 70))
        self.stdout.write("")

        results = []
        for name, description, fn in scenarios:
            self.stdout.write(f"Running {name}: {description}")
            passed, error = self.run_scenario(name, description, fn)
            results.append((name, passed, error))
            if failfast and not passed:
                break

        self.stdout.write("")
        self.stdout.write(self.style.HTTP_INFO("=" * 70))
        self.stdout.write(self.style.HTTP_INFO("RESULTS"))
        self.stdout.write(self.style.HTTP_INFO("=" * 70))

        passed_count = sum(1 for _, p, _ in results if p)
        failed_count = len(results) - passed_count

        for name, passed, error in results:
            status = "PASS" if passed else f"FAIL: {error}"
            if passed:
                self.stdout.write(f"  {name}: {status}")
            else:
                self.stdout.write(self.style.ERROR(f"  {name}: {status}"))

        self.stdout.write("")
        self.stdout.write(f"Total: {passed_count} passed, {failed_count} failed")
        self.stdout.write("=" * 70)

        if failed_count > 0:
            raise SystemExit(1)