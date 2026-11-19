"""Centralized model factories for deterministic Django test data."""

from __future__ import annotations

import factory
from django.contrib.auth.models import Group
from django.utils import timezone
from factory.django import DjangoModelFactory

from apps.leads.constants import LeadStage, LeadStatus
from apps.leads.models import AssignmentRule, Lead, LeadAssignment
from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Team, User


class GroupFactory(DjangoModelFactory):
    class Meta:
        model = Group
        django_get_or_create = ("name",)

    name = factory.Sequence(lambda n: f"group_{n}")


class UserFactory(DjangoModelFactory):
    class Meta:
        model = User

    email = factory.Sequence(lambda n: f"user_{n}@example.test")
    name = factory.Sequence(lambda n: f"User {n}")
    is_staff = True
    is_active = True
    password = factory.PostGenerationMethodCall("set_password", "not-used")


class ManagerUserFactory(UserFactory):
    @factory.post_generation
    def manager_group(self, create, extracted, **kwargs):
        if not create:
            return
        group, _ = Group.objects.get_or_create(name="Manager")
        self.groups.add(group)
        try:
            from django.contrib.contenttypes.models import ContentType
            from django.contrib.auth.models import Permission
            from apps.dashboard.models import FtdLeaderboardPage
            ct = ContentType.objects.get_for_model(FtdLeaderboardPage)
            perm, _ = Permission.objects.get_or_create(
                codename="view_ftdleaderboardpage",
                content_type=ct,
                defaults={"name": "Can view FTD Leaderboard"},
            )
            group.permissions.add(perm)
        except Exception:
            pass


class TeamLeaderUserFactory(UserFactory):
    @factory.post_generation
    def leader_group(self, create, extracted, **kwargs):
        if not create:
            return
        group, _ = Group.objects.get_or_create(name="Team Leader")
        self.groups.add(group)
        try:
            from django.contrib.contenttypes.models import ContentType
            from django.contrib.auth.models import Permission
            from apps.dashboard.models import FtdLeaderboardPage
            ct = ContentType.objects.get_for_model(FtdLeaderboardPage)
            perm, _ = Permission.objects.get_or_create(
                codename="view_ftdleaderboardpage",
                content_type=ct,
                defaults={"name": "Can view FTD Leaderboard"},
            )
            group.permissions.add(perm)
        except Exception:
            pass


class TeamFactory(DjangoModelFactory):
    class Meta:
        model = Team

    name = factory.Sequence(lambda n: f"Team {n}")

    class Params:
        manager = None

    @factory.post_generation
    def managers(self, create, extracted, **kwargs):
        if not create:
            return

        if extracted:
            for m in extracted:
                self.managers.add(m)
            return

        if self.manager:
            self.managers.add(self.manager)
            return

        self.managers.add(ManagerUserFactory())


class AgentSourceFactory(DjangoModelFactory):
    class Meta:
        model = AgentSource

    name = factory.Sequence(lambda n: f"source_{n}")


class AgentLanguageFactory(DjangoModelFactory):
    class Meta:
        model = AgentLanguage

    name = factory.Sequence(lambda n: f"language_{n}")


class AgentUserFactory(UserFactory):
    @factory.post_generation
    def agent_group(self, create, extracted, **kwargs):
        if not create:
            return
        group, _ = Group.objects.get_or_create(name="Agent")
        self.groups.add(group)
        try:
            from django.contrib.contenttypes.models import ContentType
            from django.contrib.auth.models import Permission
            from apps.dashboard.models import FtdLeaderboardPage
            ct = ContentType.objects.get_for_model(FtdLeaderboardPage)
            perm, _ = Permission.objects.get_or_create(
                codename="view_ftdleaderboardpage",
                content_type=ct,
                defaults={"name": "Can view FTD Leaderboard"},
            )
            group.permissions.add(perm)
        except Exception:
            pass


class AgentProfileFactory(DjangoModelFactory):
    class Meta:
        model = AgentProfile

    user = factory.SubFactory(AgentUserFactory)
    agent_id = factory.Sequence(lambda n: f"agent_id_{n}")
    mobile = factory.Sequence(lambda n: f"9{n:09d}"[-10:])
    grade_id = AgentProfile.Grade.G1_WFO
    team = factory.SubFactory(TeamFactory)
    is_online = True
    last_active_at = factory.LazyFunction(timezone.now)


class LeadFactory(DjangoModelFactory):
    class Meta:
        model = Lead

    name = factory.Sequence(lambda n: f"Lead {n}")
    mobile = factory.Sequence(lambda n: f"8{n:09d}"[-10:])
    stage = LeadStage.START
    status = LeadStatus.OPEN
    source = factory.SubFactory(AgentSourceFactory)
    language = factory.SubFactory(AgentLanguageFactory)
    is_assignable = True


class AssignmentRuleFactory(DjangoModelFactory):
    class Meta:
        model = AssignmentRule

    grade_id = AgentProfile.Grade.G1_WFO
    priority = factory.Sequence(lambda n: 100 + n)
    weight = 1
    use_for_new_leads = True
    use_language_filter = True
    use_online_filter = True
    online_fallback_to_offline = False
    is_active = True

    @factory.post_generation
    def sources(self, create, extracted, **kwargs):
        if not create:
            return
        if extracted:
            for source in extracted:
                self.sources.add(source)
            return
        self.sources.add(AgentSourceFactory())


class LeadAssignmentFactory(DjangoModelFactory):
    class Meta:
        model = LeadAssignment

    lead = factory.SubFactory(LeadFactory)
    rule = factory.SubFactory(AssignmentRuleFactory)
    agent = factory.SubFactory(AgentUserFactory)
    is_active = True
    visible_from = factory.LazyFunction(timezone.now)
