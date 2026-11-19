from django.contrib.auth.models import Group
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Team, User


AUTH_GROUPS = (
    "Agent",
    "Team Leader",
    "Manager",
    "Backend Read",
    "Backend Write",
    "Auditors",
)

BUSINESS_AGENT_SOURCES = (
    "WhatsApp",
    "Website",
    "Telegram",
    "Meta",
    "Google",
)

AGENT_LANGUAGES = (
    "Hindi",
    "English",
    "Gujarati",
    "Telugu",
    "Tamil",
    "Kannada",
)

HIERARCHY_BLUEPRINT = (
    {
        "manager": {
            "email": "manager.primary@ktcrm.local",
            "name": "Manager Primary",
            "roles": ("Manager",),
        },
        "teams": (
            {
                "name": "WhatsApp Team",
                "team_leader": {
                    "email": "lead.whatsapp@ktcrm.local",
                    "name": "Lead WhatsApp",
                    "roles": ("Team Leader",),
                },
                "agents": (
                    {
                        "email": "agent.whatsapp.1@ktcrm.local",
                        "name": "Agent WhatsApp One",
                        "grade": AgentProfile.Grade.G1_WFO,
                        "agent_id": "AG-WA-001",
                        "mobile": "9100000101",
                        "business_sources": ("WhatsApp", "Telegram"),
                        "languages": ("Hindi", "English"),
                    },
                    {
                        "email": "agent.whatsapp.2@ktcrm.local",
                        "name": "Agent WhatsApp Two",
                        "grade": AgentProfile.Grade.G2,
                        "agent_id": "AG-WA-002",
                        "mobile": "9100000102",
                        "business_sources": ("WhatsApp",),
                        "languages": ("Gujarati", "Hindi"),
                    },
                ),
            },
            {
                "name": "Website Team",
                "team_leader": {
                    "email": "lead.website@ktcrm.local",
                    "name": "Lead Website",
                    "roles": ("Team Leader",),
                },
                "agents": (
                    {
                        "email": "agent.website.1@ktcrm.local",
                        "name": "Agent Website One",
                        "grade": AgentProfile.Grade.G2,
                        "agent_id": "AG-WE-001",
                        "mobile": "9100000201",
                        "business_sources": ("Website", "Google"),
                        "languages": ("English", "Tamil"),
                    },
                    {
                        "email": "agent.website.2@ktcrm.local",
                        "name": "Agent Website Two",
                        "grade": AgentProfile.Grade.GR,
                        "agent_id": "AG-WE-002",
                        "mobile": "9100000202",
                        "business_sources": ("Website",),
                        "languages": ("English", "Telugu"),
                    },
                ),
            },
            {
                "name": "Telegram Team",
                "team_leader": {
                    "email": "lead.telegram@ktcrm.local",
                    "name": "Lead Telegram",
                    "roles": ("Team Leader",),
                },
                "agents": (
                    {
                        "email": "agent.telegram.1@ktcrm.local",
                        "name": "Agent Telegram One",
                        "grade": AgentProfile.Grade.G1_WFO,
                        "agent_id": "AG-TG-001",
                        "mobile": "9100000301",
                        "business_sources": ("Telegram", "Meta"),
                        "languages": ("Hindi", "Kannada"),
                    },
                    {
                        "email": "agent.telegram.2@ktcrm.local",
                        "name": "Agent Telegram Two",
                        "grade": AgentProfile.Grade.G2,
                        "agent_id": "AG-TG-002",
                        "mobile": "9100000302",
                        "business_sources": ("Telegram",),
                        "languages": ("English", "Gujarati"),
                    },
                ),
            },
            {
                "name": "Meta Team",
                "team_leader": {
                    "email": "lead.meta@ktcrm.local",
                    "name": "Lead Meta",
                    "roles": ("Team Leader",),
                },
                "agents": (
                    {
                        "email": "agent.meta.1@ktcrm.local",
                        "name": "Agent Meta One",
                        "grade": AgentProfile.Grade.G1_WFO,
                        "agent_id": "AG-MT-001",
                        "mobile": "9100000401",
                        "business_sources": ("Meta", "WhatsApp"),
                        "languages": ("Tamil", "English"),
                    },
                    {
                        "email": "agent.meta.2@ktcrm.local",
                        "name": "Agent Meta Two",
                        "grade": AgentProfile.Grade.GR,
                        "agent_id": "AG-MT-002",
                        "mobile": "9100000402",
                        "business_sources": ("Meta",),
                        "languages": ("Telugu", "Hindi"),
                    },
                ),
            },
            {
                "name": "Google Team",
                "team_leader": {
                    "email": "lead.google@ktcrm.local",
                    "name": "Lead Google",
                    "roles": ("Team Leader",),
                },
                "agents": (
                    {
                        "email": "agent.google.1@ktcrm.local",
                        "name": "Agent Google One",
                        "grade": AgentProfile.Grade.G2,
                        "agent_id": "AG-GO-001",
                        "mobile": "9100000501",
                        "business_sources": ("Google", "Website"),
                        "languages": ("English", "Kannada"),
                    },
                    {
                        "email": "agent.google.2@ktcrm.local",
                        "name": "Agent Google Two",
                        "grade": AgentProfile.Grade.GR,
                        "agent_id": "AG-GO-002",
                        "mobile": "9100000502",
                        "business_sources": ("Google",),
                        "languages": ("Gujarati", "Tamil"),
                    },
                ),
            },
        ),
    },
)

SEEDED_ADMIN = {
    "name": "admin",
    "mobile": "7965805996",
    "grade": AgentProfile.Grade.G1_WFO,
}


class Command(BaseCommand):
    help = "Seed required auth groups, business agent sources, agent languages, and a base hierarchy."

    @transaction.atomic
    def add_arguments(self, parser):
        parser.add_argument(
            "--allow-production",
            action="store_true",
            help="Run even with DEBUG off (creates demo users; not for real servers).",
        )

    def handle(self, *args, **options):
        from django.conf import settings
        from django.core.management.base import CommandError

        if not settings.DEBUG and not options.get("allow_production"):
            raise CommandError(
                "seed_initial_data creates demo users whose password is their own email address. "
                "It refuses to run with DEBUG off. For roles only, use bootstrap_default_roles(); "
                "pass --allow-production only if you really mean it."
            )
        auth_groups, auth_created, auth_existing = self._seed_auth_groups()
        permission_summary = self._seed_default_group_permissions(auth_groups)
        business_created, business_existing = self._seed_business_agent_sources()
        language_created, language_existing = self._seed_agent_languages()
        hierarchy_summary = self._seed_hierarchy(auth_groups)
        admin_summary = self._seed_admin_caller_profile()

        self.stdout.write(
            self.style.SUCCESS(
                "Seed complete: "
                f"auth_groups(created={auth_created}, existing={auth_existing}), "
                f"group_permissions(added={permission_summary['added']}, existing={permission_summary['existing']}), "
                f"agent_sources(created={business_created}, existing={business_existing}), "
                f"agent_languages(created={language_created}, existing={language_existing}), "
                f"users(created={hierarchy_summary['users_created']}, existing={hierarchy_summary['users_existing']}), "
                f"teams(created={hierarchy_summary['teams_created']}, existing={hierarchy_summary['teams_existing']}), "
                f"agent_profiles(created={hierarchy_summary['profiles_created']}, existing={hierarchy_summary['profiles_existing']}), "
                f"admin_profile(created={admin_summary['created']}, updated={admin_summary['updated']})"
            )
        )

    def _seed_auth_groups(self):
        groups_by_name = {}
        created = 0
        existing = 0
        for name in AUTH_GROUPS:
            group, was_created = Group.objects.get_or_create(name=name)
            groups_by_name[name] = group
            if was_created:
                created += 1
            else:
                existing += 1
        return groups_by_name, created, existing

    def _seed_business_agent_sources(self):
        created = 0
        existing = 0
        for name in BUSINESS_AGENT_SOURCES:
            _, was_created = AgentSource.objects.get_or_create(name=name)
            if was_created:
                created += 1
            else:
                existing += 1
        return created, existing

    def _seed_default_group_permissions(self, auth_groups):
        target_group_names = ("Agent", "Manager", "Team Leader", "Backend Read", "Backend Write", "Auditors")
        required_perms = (
            ("leads", "view_lead"),
            ("leads", "change_lead"),
            ("leads", "change_leadcall"),
            ("dashboard", "view_ftdleaderboardpage"),
        )
        permissions = []
        for app_label, codename in required_perms:
            permission = Permission.objects.filter(
                content_type__app_label=app_label,
                codename=codename,
            ).first()
            if permission is None:
                raise CommandError(
                    f"Missing permission '{app_label}.{codename}'. Run migrations first."
                )
            permissions.append(permission)

        added = 0
        existing = 0
        for group_name in target_group_names:
            group = auth_groups.get(group_name)
            if group is None:
                raise CommandError(f"Missing auth group '{group_name}' while seeding permissions.")
            for permission in permissions:
                if group.permissions.filter(id=permission.id).exists():
                    existing += 1
                    continue
                group.permissions.add(permission)
                added += 1
        return {"added": added, "existing": existing}

    def _seed_agent_languages(self):
        created = 0
        existing = 0
        for name in AGENT_LANGUAGES:
            _, was_created = AgentLanguage.objects.get_or_create(name=name)
            if was_created:
                created += 1
            else:
                existing += 1
        return created, existing

    def _seed_hierarchy(self, auth_groups):
        summary = {
            "users_created": 0,
            "users_existing": 0,
            "teams_created": 0,
            "teams_existing": 0,
            "profiles_created": 0,
            "profiles_existing": 0,
        }

        languages = {name: lang for name, lang in AgentLanguage.objects.in_bulk(field_name="name").items()}

        for manager_node in HIERARCHY_BLUEPRINT:
            manager = self._upsert_user(manager_node["manager"], summary)
            self._assign_auth_role(manager, manager_node["manager"]["roles"][0], auth_groups)
            manager_language_names = sorted(
                {
                    language_name
                    for team_payload in manager_node["teams"]
                    for agent_payload in team_payload["agents"]
                    for language_name in agent_payload["languages"]
                }
            )
            manager_profile_seeded = False

            for team_node in manager_node["teams"]:
                team_leaders = []
                leaders_payloads = list(team_node.get("team_leaders") or [])
                if not leaders_payloads and team_node.get("team_leader"):
                    leaders_payloads = [team_node["team_leader"]]
                for leader_payload in leaders_payloads:
                    team_leader = self._upsert_user(leader_payload, summary)
                    self._assign_auth_role(team_leader, leader_payload["roles"][0], auth_groups)
                    team_leaders.append(team_leader)

                team = self._upsert_team(
                    name=team_node["name"],
                    managers=[manager],
                    team_leaders=team_leaders,
                    summary=summary,
                )
                if not manager_profile_seeded:
                    self._upsert_org_caller_profile(
                        user=manager,
                        team=team,
                        grade=AgentProfile.Grade.GR,
                        role_prefix="MGR",
                        mobile_prefix="93000",
                        language_names=manager_language_names,
                        languages=languages,
                        summary=summary,
                    )
                    manager_profile_seeded = True

                leader_language_names = sorted(
                    {
                        language_name
                        for agent_payload in team_node["agents"]
                        for language_name in agent_payload["languages"]
                    }
                )
                for team_leader in team_leaders:
                    self._upsert_org_caller_profile(
                        user=team_leader,
                        team=team,
                        grade=AgentProfile.Grade.G2,
                        role_prefix="TL",
                        mobile_prefix="92000",
                        language_names=leader_language_names,
                        languages=languages,
                        summary=summary,
                    )

                for agent_seed in team_node["agents"]:
                    agent = self._upsert_user(agent_seed, summary)
                    self._assign_auth_role(agent, "Agent", auth_groups)
                    self._upsert_agent_profile(
                        user=agent,
                        team=team,
                        grade=agent_seed["grade"],
                        agent_id=agent_seed["agent_id"],
                        mobile=agent_seed["mobile"],
                        language_names=agent_seed["languages"],
                        languages=languages,
                        summary=summary,
                    )

        return summary

    def _upsert_user(self, payload, summary):
        email = payload["email"]
        defaults = {
            "name": payload["name"],
            "is_staff": True,
            "is_active": True,
        }
        user, was_created = User.objects.get_or_create(email=email, defaults=defaults)
        if was_created:
            user.set_password(payload["email"])
            user.save(update_fields=["password"])
            summary["users_created"] += 1
        else:
            summary["users_existing"] += 1
            updated_fields = []
            if user.name != payload["name"]:
                user.name = payload["name"]
                updated_fields.append("name")
            if not user.is_active:
                user.is_active = True
                updated_fields.append("is_active")
            if updated_fields:
                user.save(update_fields=updated_fields)
        return user

    def _upsert_team(self, name, managers, team_leaders, summary):
        team, was_created = Team.objects.get_or_create(
            name=name,
        )
        if was_created:
            summary["teams_created"] += 1
        else:
            summary["teams_existing"] += 1

        team.managers.set(managers)

        try:
            team.full_clean()
        except ValidationError as exc:
            raise CommandError(f"Cannot update team '{name}': {exc}") from exc
        team.save()

        team.team_leaders.set(team_leaders)
        return team

    def _upsert_agent_profile(
        self,
        *,
        user,
        team,
        grade,
        agent_id,
        mobile,
        language_names,
        languages,
        summary,
    ):
        profile, was_created = AgentProfile.objects.get_or_create(
            user=user,
            defaults={
                "grade_id": grade,
                "team": team,
                "agent_id": agent_id,
                "mobile": mobile,
            },
        )
        if was_created:
            summary["profiles_created"] += 1
        else:
            summary["profiles_existing"] += 1
            dirty = False
            if profile.grade_id != grade:
                profile.grade_id = grade
                dirty = True
            if profile.team_id != team.id:
                profile.team = team
                dirty = True
            if profile.agent_id != agent_id:
                profile.agent_id = agent_id
                dirty = True
            if profile.mobile != mobile:
                profile.mobile = mobile
                dirty = True
            if dirty:
                profile.save(update_fields=["grade", "team", "agent_id", "mobile", "updated_at"])

        resolved_languages = []
        for language_name in language_names:
            language = languages.get(language_name)
            if language is None:
                raise CommandError(
                    f"Missing language '{language_name}' while seeding profile for {user.email}"
                )
            resolved_languages.append(language)
        profile.languages.set(resolved_languages)

    def _assign_auth_role(self, user, role_name, auth_groups):
        group = auth_groups.get(role_name)
        if group is None:
            raise CommandError(f"Missing auth group '{role_name}' while assigning role for {user.email}")
        user.groups.add(group)

    def _upsert_org_caller_profile(
        self,
        *,
        user,
        team,
        grade,
        role_prefix,
        mobile_prefix,
        language_names,
        languages,
        summary,
    ):
        numeric_user_id = int(user.id or 0) % 100000
        agent_id = f"ORG-{role_prefix}-{numeric_user_id:05d}"
        mobile = f"{mobile_prefix}{numeric_user_id:05d}"
        self._upsert_agent_profile(
            user=user,
            team=team,
            grade=grade,
            agent_id=agent_id,
            mobile=mobile,
            language_names=language_names,
            languages=languages,
            summary=summary,
        )

    def _seed_admin_caller_profile(self):
        user = User.objects.filter(is_superuser=True, name__iexact="admin").order_by("id").first()
        if user is None:
            user = User.objects.filter(is_superuser=True).order_by("id").first()
        if user is None:
            raise CommandError("No superadmin user found. Create superadmin first, then run seed.")

        updated_fields = []
        if (user.name or "").strip().lower() != "admin":
            user.name = "admin"
            updated_fields.append("name")
        if not user.is_active:
            user.is_active = True
            updated_fields.append("is_active")
        if not user.is_staff:
            user.is_staff = True
            updated_fields.append("is_staff")
        if updated_fields:
            user.save(update_fields=updated_fields)

        team = Team.objects.order_by("id").first()
        if team is None:
            raise CommandError("Cannot seed admin caller profile because no team exists.")

        language_ids = list(AgentLanguage.objects.values_list("id", flat=True))
        admin_agent_id = f"ORG-ADM-{int(user.id or 0):05d}"

        profile, profile_created = AgentProfile.objects.get_or_create(
            user=user,
            defaults={
                "grade_id": SEEDED_ADMIN["grade"],
                "team": team,
                "agent_id": admin_agent_id,
                "mobile": SEEDED_ADMIN["mobile"],
            },
        )

        updated = 0
        if not profile_created:
            dirty = False
            if profile.grade_id != SEEDED_ADMIN["grade"]:
                profile.grade_id = SEEDED_ADMIN["grade"]
                dirty = True
            if profile.team_id != team.id:
                profile.team = team
                dirty = True
            if profile.agent_id != admin_agent_id:
                profile.agent_id = admin_agent_id
                dirty = True
            if profile.mobile != SEEDED_ADMIN["mobile"]:
                profile.mobile = SEEDED_ADMIN["mobile"]
                dirty = True
            if dirty:
                profile.save(update_fields=["grade", "team", "agent_id", "mobile", "updated_at"])
                updated = 1

        profile.languages.set(language_ids)

        return {"created": 1 if profile_created else 0, "updated": updated}
