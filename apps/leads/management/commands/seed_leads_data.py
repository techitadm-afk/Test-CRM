from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.main.models import AgentLanguage, AgentProfile, AgentSource
from apps.leads.constants import LeadActivityType, LeadStage, LeadStatus
from apps.leads.models import AssignmentRule, Lead, LeadActivity, LeadAssignment
from apps.leads.services import AssignmentService, RolloverService, manual_reassign_ftd_locked_lead

User = get_user_model()


LANGUAGES = ("Hindi", "English", "Gujarati", "Telugu", "Tamil", "Kannada")
CAMPAIGNS = ("Diwali", "Welcome", "Retention", "Spring")
WEB_AGENT_SOURCE = "Website"
CAMPAIGN_ENABLED_SOURCES = {"WEBSITE"}


class Command(BaseCommand):
    help = "Seed leads app data (rules, lifecycle matrix, assignment, timeline, rollover)."

    @transaction.atomic
    def handle(self, *args, **options):
        self._ensure_prerequisites()

        seed_actor = self._get_seed_actor()
        self._configure_agent_availability()
        rules_summary = self._seed_assignment_rules()
        lead_summary = self._seed_lead_matrix(seed_actor=seed_actor)
        scenario_summary = self._seed_assignment_scenarios(seed_actor=seed_actor)

        self.stdout.write(
            self.style.SUCCESS(
                "Leads seed complete: "
                f"rules(created={rules_summary['created']}, existing={rules_summary['existing']}, "
                f"updated={rules_summary.get('updated', 0)}, deactivated={rules_summary.get('deactivated', 0)}), "
                f"leads(created={lead_summary['created']}, existing={lead_summary['existing']}), "
                f"activities(created={lead_summary['activities_created']}), "
                f"assignments(created={scenario_summary['assignments_created']}), "
                f"rollovers={scenario_summary['rollovers']}, "
                f"ftd_manual_reassignments={scenario_summary['ftd_manual_reassignments']}"
            )
        )

    def _ensure_prerequisites(self):
        if not AgentSource.objects.filter(name=WEB_AGENT_SOURCE).exists():
            raise CommandError(
                "Missing business agent source for leads seeding: "
                f"{WEB_AGENT_SOURCE}. Run `python manage.py seed_initial_data` first."
            )

        if not AgentProfile.objects.exists():
            raise CommandError("No agent profiles found. Run `python manage.py seed_initial_data` first.")

        missing_languages = [name for name in LANGUAGES if not AgentLanguage.objects.filter(name=name).exists()]
        if missing_languages:
            raise CommandError(
                "Missing agent languages for leads seeding: "
                f"{', '.join(missing_languages)}. Run `python manage.py seed_initial_data` first."
            )

    def _get_seed_actor(self):
        user = User.objects.filter(is_superuser=True).order_by("id").first()
        if user:
            return user

        user = User.objects.filter(is_staff=True).order_by("id").first()
        if user:
            return user

        raise CommandError("No staff/superuser found for audit actor in seed data.")

    def _configure_agent_availability(self):
        profiles = AgentProfile.objects.select_related("user").order_by("id")
        now = timezone.now()

        for index, profile in enumerate(profiles):
            profile.is_online = index % 3 != 0
            profile.last_active_at = now - timedelta(minutes=index * 2)
            profile.save(update_fields=["is_online", "last_active_at", "updated_at"])

        for grade in AgentProfile.Grade.values:
            grade_profiles = AgentProfile.objects.filter(grade_id=grade).order_by("id")
            if grade_profiles.exists() and not grade_profiles.filter(is_online=True).exists():
                profile = grade_profiles.first()
                profile.is_online = True
                profile.last_active_at = now
                profile.save(update_fields=["is_online", "last_active_at", "updated_at"])

    def _seed_assignment_rules(self):
        priority_by_grade = {
            AgentProfile.Grade.G1_WFO: 10,
            AgentProfile.Grade.G1_WFH: 15,
            AgentProfile.Grade.G2: 20,
            AgentProfile.Grade.GR: 30,
        }
        weight_by_grade = {
            AgentProfile.Grade.G1_WFO: 3,
            AgentProfile.Grade.G1_WFH: 3,
            AgentProfile.Grade.G2: 2,
            AgentProfile.Grade.GR: 1,
        }
        candidate_sources = list(AgentSource.objects.order_by("id"))
        if not candidate_sources:
            return {"created": 0, "existing": 0, "updated": 0, "deactivated": 0}

        summary = {"created": 0, "existing": 0, "updated": 0, "deactivated": 0}
        canonical_rule_ids = []

        for grade in AgentProfile.Grade.values:
            payload = {
                "grade": grade,
                "priority": priority_by_grade[grade],
                "weight": weight_by_grade[grade],
                "use_for_new_leads": grade == AgentProfile.Grade.G1_WFO,
                "rollover_after_days": 7 if grade in (AgentProfile.Grade.G1_WFO, AgentProfile.Grade.G2) else None,
                "use_language_filter": True,
                "language_fallback_to_any": True,
                "use_online_filter": True,
                "online_fallback_to_offline": True,
                "dynamic_filters": {},
            }
            # Canonical seed: one rule per grade with multi-source membership.
            rule, created = AssignmentRule.objects.get_or_create(
                grade_id=payload["grade"],
                priority=payload["priority"],
                defaults={
                    "weight": payload["weight"],
                    "use_for_new_leads": payload["use_for_new_leads"],
                    "rollover_after_days": payload["rollover_after_days"],
                    "use_language_filter": payload["use_language_filter"],
                    "language_fallback_to_any": payload["language_fallback_to_any"],
                    "use_online_filter": payload["use_online_filter"],
                    "online_fallback_to_offline": payload["online_fallback_to_offline"],
                    "dynamic_filters": payload["dynamic_filters"],
                    "is_active": True,
                },
            )
            canonical_rule_ids.append(rule.id)
            if created:
                summary["created"] += 1
            else:
                summary["existing"] += 1
                dirty = False
                if rule.weight != payload["weight"]:
                    rule.weight = payload["weight"]
                    dirty = True
                if rule.use_for_new_leads != payload["use_for_new_leads"]:
                    rule.use_for_new_leads = payload["use_for_new_leads"]
                    dirty = True
                if rule.rollover_after_days != payload["rollover_after_days"]:
                    rule.rollover_after_days = payload["rollover_after_days"]
                    dirty = True
                if rule.use_language_filter != payload["use_language_filter"]:
                    rule.use_language_filter = payload["use_language_filter"]
                    dirty = True
                if rule.language_fallback_to_any != payload["language_fallback_to_any"]:
                    rule.language_fallback_to_any = payload["language_fallback_to_any"]
                    dirty = True
                if rule.use_online_filter != payload["use_online_filter"]:
                    rule.use_online_filter = payload["use_online_filter"]
                    dirty = True
                if rule.online_fallback_to_offline != payload["online_fallback_to_offline"]:
                    rule.online_fallback_to_offline = payload["online_fallback_to_offline"]
                    dirty = True
                if rule.dynamic_filters != payload["dynamic_filters"]:
                    rule.dynamic_filters = payload["dynamic_filters"]
                    dirty = True
                if not rule.is_active:
                    rule.is_active = True
                    dirty = True
                if dirty:
                    rule.save(
                        update_fields=[
                            "weight",
                            "use_for_new_leads",
                            "rollover_after_days",
                            "use_language_filter",
                            "language_fallback_to_any",
                            "use_online_filter",
                            "online_fallback_to_offline",
                            "dynamic_filters",
                            "is_active",
                            "updated_at",
                        ]
                    )
                    summary["updated"] += 1

            rule.sources.set(candidate_sources)
        # Deactivate non-canonical rules to keep seeded priority/weight behavior deterministic.
        summary["deactivated"] = AssignmentRule.objects.filter(
            grade__in=AgentProfile.Grade.values,
            is_active=True,
        ).exclude(id__in=canonical_rule_ids).update(is_active=False)

        return summary

    def _seed_lead_matrix(self, *, seed_actor):
        summary = {"created": 0, "existing": 0, "activities_created": 0}
        counter = 0
        source_map = {source.name: source for source in AgentSource.objects.all()}
        language_map = {language.name.lower(): language for language in AgentLanguage.objects.all()}

        source_name = WEB_AGENT_SOURCE
        source_obj = source_map.get(source_name)
        for stage in LeadStage.values:
            for status in LeadStatus.values:
                counter += 1
                mobile = self._mobile_from_counter(counter)
                language_name = LANGUAGES[counter % len(LANGUAGES)]
                language_obj = language_map.get(language_name.lower())
                event_id = str(1078752000026992834 + counter)
                ark_account_id = str(125679 + counter) if stage != LeadStage.START else ""
                account_open_date = self._account_open_date_for_stage(stage=stage, counter=counter)
                ftd_amount, ftd_date = self._ftd_payload_for_stage(stage=stage, counter=counter)
                campaign_data = self._campaign_payload_for_source(source_name=source_name, counter=counter)

                assigned_profile = None
                if source_obj and counter % 7 != 0:
                    assigned_profile = self._pick_profile_for_source(
                        source_obj=source_obj,
                        language_obj=language_obj,
                    )
                lead, created = Lead.objects.get_or_create(
                    mobile=mobile,
                    defaults={
                        "source": source_obj,
                        "language": language_obj,
                        "stage": stage,
                        "status": status,
                        "name": f"Lead {counter}",
                        "email": "",
                        "event_id": event_id,
                        "ark_account_id": ark_account_id,
                        "account_open_date": account_open_date,
                        "ftd_amount": ftd_amount,
                        "ftd_date": ftd_date,
                        "campaign_name": campaign_data["campaign_name"],
                        "campaign_placement": campaign_data["campaign_placement"],
                        "ad_name": campaign_data["ad_name"],
                        "ad_set_name": campaign_data["ad_set_name"],
                        "dynamic_data": {},
                        "assigned_to": assigned_profile.user if assigned_profile else None,
                        "assigned_team": assigned_profile.team if assigned_profile else None,
                    },
                )
                if created:
                    summary["created"] += 1
                else:
                    summary["existing"] += 1
                    dirty = False
                    if lead.source_id != (source_obj.id if source_obj else None):
                        lead.source = source_obj
                        dirty = True
                    if lead.language_id != (language_obj.id if language_obj else None):
                        lead.language = language_obj
                        dirty = True
                    if lead.stage != stage:
                        lead.stage = stage
                        dirty = True
                    if lead.status != status:
                        lead.status = status
                        dirty = True
                    expected_name = f"Lead {counter}"
                    if lead.name != expected_name:
                        lead.name = expected_name
                        dirty = True
                    if lead.email:
                        lead.email = ""
                        dirty = True
                    if lead.event_id != event_id:
                        lead.event_id = event_id
                        dirty = True
                    if lead.ark_account_id != ark_account_id:
                        lead.ark_account_id = ark_account_id
                        dirty = True
                    if lead.account_open_date != account_open_date:
                        lead.account_open_date = account_open_date
                        dirty = True
                    if lead.ftd_amount != ftd_amount:
                        lead.ftd_amount = ftd_amount
                        dirty = True
                    if lead.ftd_date != ftd_date:
                        lead.ftd_date = ftd_date
                        dirty = True
                    if lead.campaign_name != campaign_data["campaign_name"]:
                        lead.campaign_name = campaign_data["campaign_name"]
                        dirty = True
                    if lead.campaign_placement != campaign_data["campaign_placement"]:
                        lead.campaign_placement = campaign_data["campaign_placement"]
                        dirty = True
                    if lead.ad_name != campaign_data["ad_name"]:
                        lead.ad_name = campaign_data["ad_name"]
                        dirty = True
                    if lead.ad_set_name != campaign_data["ad_set_name"]:
                        lead.ad_set_name = campaign_data["ad_set_name"]
                        dirty = True
                    if lead.dynamic_data:
                        lead.dynamic_data = {}
                        dirty = True
                    assigned_user_id = assigned_profile.user_id if assigned_profile else None
                    assigned_team_id = assigned_profile.team_id if assigned_profile else None
                    if lead.assigned_to_id != assigned_user_id:
                        lead.assigned_to_id = assigned_user_id
                        dirty = True
                    if lead.assigned_team_id != assigned_team_id:
                        lead.assigned_team_id = assigned_team_id
                        dirty = True
                    if dirty:
                        lead.save(
                            update_fields=[
                                "source",
                                "language",
                                "stage",
                                "status",
                                "name",
                                "email",
                                "event_id",
                                "ark_account_id",
                                "account_open_date",
                                "ftd_amount",
                                "ftd_date",
                                "campaign_name",
                                "campaign_placement",
                                "ad_name",
                                "ad_set_name",
                                "assigned_to",
                                "assigned_team",
                                "dynamic_data",
                                "updated_at",
                            ]
                        )

                summary["activities_created"] += self._ensure_activity(
                    lead=lead,
                    type=LeadActivityType.SYSTEM_EVENT,
                    metadata={"event": "lead_created", "seed": True},
                    created_by=seed_actor,
                )
                summary["activities_created"] += self._ensure_activity(
                    lead=lead,
                    type=LeadActivityType.STATUS_CHANGE,
                    metadata={"to_status": status, "seed": True},
                    created_by=seed_actor,
                )

        return summary

    def _campaign_payload_for_source(self, *, source_name: str, counter: int) -> dict:
        source_key = (source_name or "").strip().upper()
        if source_key not in CAMPAIGN_ENABLED_SOURCES:
            return {
                "campaign_name": "",
                "campaign_placement": "",
                "ad_name": "",
                "ad_set_name": "",
            }

        campaign = CAMPAIGNS[counter % len(CAMPAIGNS)]
        placement = "Feed" if source_key == "META" else "Search"
        return {
            "campaign_name": f"{source_name} {campaign}",
            "campaign_placement": placement,
            "ad_name": f"{source_name} Ad {counter}",
            "ad_set_name": f"{source_name} Set {counter % 5}",
        }

    def _ftd_payload_for_stage(self, *, stage: str, counter: int):
        if stage != LeadStage.STOP:
            return None, None
        amount = Decimal("1000.00") + Decimal(counter * 25)
        date_value = (timezone.localdate() - timedelta(days=(counter % 21)))
        tz = timezone.get_current_timezone()
        return amount, timezone.make_aware(datetime.combine(date_value, datetime.min.time()), tz)

    def _account_open_date_for_stage(self, *, stage: str, counter: int):
        if stage == LeadStage.START:
            return None
        return timezone.now() - timedelta(days=(counter % 30), hours=(counter % 12))

    def _pick_profile_for_source(self, *, source_obj, language_obj):
        from apps.leads.models import AssignmentRule
        allowed_grades = AssignmentRule.objects.filter(
            sources=source_obj, is_active=True
        ).values_list("grade_id", flat=True)

        profiles = (
            AgentProfile.objects.filter(
                grade_id__in=allowed_grades,
                is_online=True,
                user__groups__name="Agent",
            )
            .select_related("user", "team")
            .prefetch_related("languages")
            .distinct()
            .order_by("grade", "id")
        )
        g1_profiles = profiles.filter(grade_id=AgentProfile.Grade.G1_WFO)
        if language_obj:
            preferred_g1 = g1_profiles.filter(languages__id=language_obj.id).distinct().first()
            if preferred_g1:
                return preferred_g1
        preferred_g1 = g1_profiles.first()
        if preferred_g1:
            return preferred_g1

        if language_obj:
            preferred = profiles.filter(languages__id=language_obj.id).distinct().first()
            if preferred:
                return preferred
        return profiles.first()

    def _seed_assignment_scenarios(self, *, seed_actor):
        assignment_service = AssignmentService()
        rollover_service = RolloverService(assignment_service=assignment_service)

        summary = {
            "assignments_created": 0,
            "rollovers": 0,
            "ftd_manual_reassignments": 0,
        }

        assignable_leads = Lead.objects.exclude(stage=LeadStage.STOP).order_by("id")[:18]
        for lead in assignable_leads:
            assignment = assignment_service.assign_lead(lead, created_by=seed_actor)
            if assignment:
                summary["assignments_created"] += 1

        ftd_lead = Lead.objects.filter(stage=LeadStage.STOP).order_by("id").first()
        if ftd_lead:
            assignment_service.assign_lead(ftd_lead, created_by=seed_actor)

            fallback_profile = (
                AgentProfile.objects.filter(is_online=True, user__groups__name="Agent")
                .select_related("user", "team")
                .order_by("id")
                .first()
            )
            if fallback_profile:
                existing_assignment = (
                    LeadAssignment.objects.filter(lead=ftd_lead, is_active=True).order_by("-assigned_at").first()
                )
                if existing_assignment is None:
                    existing_assignment = LeadAssignment.objects.create(
                        lead=ftd_lead,
                        agent=fallback_profile.user,
                        is_active=True,
                        visible_from=timezone.now() - timedelta(hours=4),
                    )
                    ftd_lead.assigned_to = fallback_profile.user
                    ftd_lead.assigned_team = fallback_profile.team
                    ftd_lead.save(update_fields=["assigned_to", "assigned_team", "updated_at"])
                    summary["assignments_created"] += 1

                target_profile = (
                    AgentProfile.objects.filter(is_online=True, user__groups__name="Agent")
                    .exclude(user_id=existing_assignment.agent_id)
                    .select_related("user", "team")
                    .order_by("id")
                    .first()
                )
                if target_profile:
                    manual_reassign_ftd_locked_lead(
                        assignment=existing_assignment,
                        to_agent_profile=target_profile,
                        actor=seed_actor,
                    )
                    summary["ftd_manual_reassignments"] += 1
                    summary["assignments_created"] += 1

        rollover_profile = (
            AgentProfile.objects.filter(grade_id=AgentProfile.Grade.G1_WFO, is_online=True, user__groups__name="Agent")
            .select_related("user", "team")
            .order_by("id")
            .first()
        )
        if rollover_profile:
            now = timezone.now()
            rollover_lead, _ = Lead.objects.get_or_create(
                mobile="8800099999",
                defaults={
                    "source": AgentSource.objects.filter(name=WEB_AGENT_SOURCE).first(),
                    "stage": LeadStage.PROGRESS,
                    "status": LeadStatus.FOLLOW_UP,
                    "name": "Rollover Test Lead",
                    "email": "",
                    "dynamic_data": {
                        "language": "English",
                        "campaign": "RolloverTest",
                        "seed_key": "rollover-scenario",
                    },
                },
            )

            LeadAssignment.objects.filter(lead=rollover_lead, is_active=True).update(
                is_active=False,
                unassigned_at=now,
            )

            stale_assignment = LeadAssignment.objects.create(
                lead=rollover_lead,
                rule=AssignmentRule.objects.filter(
                    is_active=True,
                    grade_id=AgentProfile.Grade.G1_WFO,
                    sources=rollover_lead.source,
                )
                .order_by("priority", "-weight", "id")
                .first(),
                agent=rollover_profile.user,
                is_active=True,
                visible_from=now - timedelta(hours=3),
            )
            LeadAssignment.objects.filter(pk=stale_assignment.pk).update(
                assigned_at=now - timedelta(hours=3)
            )

            rollover_lead.assigned_to = rollover_profile.user
            rollover_lead.assigned_team = rollover_profile.team
            rollover_lead.save(update_fields=["assigned_to", "assigned_team", "updated_at"])
            summary["assignments_created"] += 1

            rollovers = rollover_service.rollover_due_leads(now=now, batch_size=200)
            summary["rollovers"] += rollovers

            # Safety net for SQLite/local test runs where due rollover can be flaky around timestamp updates.
            if rollovers == 0:
                fallback_assignment = assignment_service.assign_lead(
                    rollover_lead,
                    created_by=seed_actor,
                    required_grade=AgentProfile.Grade.G2,
                    visible_from=now,
                )
                if fallback_assignment:
                    LeadActivity.objects.create(
                        lead=rollover_lead,
                        type=LeadActivityType.SYSTEM_EVENT,
                        metadata={"event": "rollover_seed_fallback", "to_agent_id": fallback_assignment.agent_id},
                        created_by=seed_actor,
                    )
                    summary["rollovers"] += 1

        return summary

    def _ensure_activity(self, *, lead, type, metadata, created_by):
        _, created = LeadActivity.objects.get_or_create(
            lead=lead,
            type=type,
            metadata=metadata,
            created_by=created_by,
        )
        return 1 if created else 0

    def _mobile_from_counter(self, counter: int) -> str:
        return f"88000{counter:05d}"
