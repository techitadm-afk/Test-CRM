from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models
from django.utils.translation import gettext_lazy as _

from apps.utils.validators import ten_digit_mobile_validator
from .managers import UserManager


class User(AbstractUser):
    username = None
    email = models.EmailField(_("email address"), unique=True, db_index=True)
    name = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Override AbstractUser fields to customize verbose_name
    is_active = models.BooleanField(
        _("User Active Status"),
        default=True,
        help_text=_("(deactivate will re-assign non-ftd leads to pool)"),
    )
    is_staff = models.BooleanField(
        _("Agent login status"),
        default=False,
        help_text=_("Designates whether the user can log into this admin site."),
    )

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["name"]

    objects = UserManager()

    class Meta:
        ordering = ("id",)
        indexes = [
            models.Index(fields=["is_active", "is_staff"]),
        ]

    def __str__(self):
        return self.name or self.email


class TeamManager(models.Manager):
    def create(self, **kwargs):
        manager = kwargs.pop("manager", None)
        team = super().create(**kwargs)
        if manager:
            team.managers.add(manager)
        return team


class Team(models.Model):
    name = models.CharField(max_length=150)
    managers = models.ManyToManyField(
        User,
        related_name="managed_teams",
        blank=True,
        limit_choices_to={"groups__name": "Manager"},
    )
    team_leaders = models.ManyToManyField(
        User,
        related_name="led_teams",
        blank=True,
        limit_choices_to={"groups__name": "Team Leader"},
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = TeamManager()

    class Meta:
        ordering = ("name", "id")

    @property
    def manager(self):
        return self.managers.all().first()

    @manager.setter
    def manager(self, value):
        if self.pk:
            self.managers.set([value] if value else [])
        else:
            self._temp_manager = value

    @property
    def manager_id(self):
        first_manager = self.managers.all().first()
        return first_manager.id if first_manager else None

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if hasattr(self, "_temp_manager"):
            self.managers.set([self._temp_manager])
            del self._temp_manager

    def __str__(self):
        return self.name


class AgentSource(models.Model):
    name = models.CharField(max_length=64, unique=True)
    can_override = models.BooleanField(
        default=False,
        db_index=True,
        help_text="If True, this source can be replaced when the lead is updated via webhook with a different source.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name


class AgentLanguage(models.Model):
    name = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name",)

    def __str__(self):
        return self.name


class Grade(models.Model):
    code = models.CharField(max_length=32, primary_key=True)
    max_active_leads = models.PositiveIntegerField(
        default=0,
        help_text="Maximum claimed leads per grade per day. 0 = unlimited.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("code",)

    def __str__(self):
        return self.code


class AgentProfile(models.Model):
    class Grade:
        G1_WFO = "G1_WFO"
        G1_WFH = "G1_WFH"
        G2 = "G2"
        GR = "GR"
        values = (G1_WFO, G1_WFH, G2, GR)

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="agent_profile",
    )
    agent_id = models.CharField(max_length=64, unique=True)
    mobile = models.CharField(max_length=10, validators=[ten_digit_mobile_validator])
    grade = models.ForeignKey(
        "main.Grade",
        to_field="code",
        db_column="grade",
        on_delete=models.PROTECT,
        related_name="agent_profiles",
    )
    languages = models.ManyToManyField(AgentLanguage, related_name="agent_profiles", blank=True)
    team = models.ForeignKey(
        Team,
        on_delete=models.PROTECT,
        related_name="agents",
    )
    is_online = models.BooleanField(default=False)
    is_accepting_leads = models.BooleanField(
        default=True,
        help_text="Controls whether new leads are auto-assigned to this agent today. Resets to True at 00:05 IST daily.",
    )
    last_active_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    daily_remarks = models.JSONField(default=list, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["grade"]),
            models.Index(fields=["team"]),
            models.Index(fields=["is_online", "last_active_at"]),
            models.Index(fields=["is_accepting_leads"]),
        ]

    def __str__(self):
        return f"{self.user} - {self.grade.code}"


class UserAdminListPreference(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="admin_list_preferences",
    )
    scope = models.CharField(
        max_length=100,
        db_index=True,
        help_text="Identifier for the admin scope, e.g. 'leads.leadcall'",
    )
    columns = models.JSONField(default=list, blank=True)
    column_widths = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("user", "scope")
        indexes = [
            models.Index(fields=["user", "scope"]),
        ]

    def __str__(self):
        return f"UserAdminListPreference<{self.user_id}:{self.scope}>"

