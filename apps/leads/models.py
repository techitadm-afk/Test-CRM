from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import F
from django.utils import timezone

from apps.main.models import AgentProfile, Grade
from apps.main.services.permissions import is_other_role
from apps.utils.validators import ten_digit_mobile_validator
from .constants import LeadActivityType, LeadStage, LeadStatus


class Lead(models.Model):
    name = models.CharField(max_length=255, blank=True, default="")
    mobile = models.CharField(max_length=10, unique=True, db_index=True, validators=[ten_digit_mobile_validator])
    email = models.EmailField(blank=True, default="")
    stage = models.CharField(
        max_length=24,
        choices=LeadStage.choices,
        default=LeadStage.START,
        db_index=True,
    )
    status = models.CharField(
        max_length=20,
        choices=LeadStatus.choices,
        default=LeadStatus.OPEN,
        db_index=True,
    )
    event_id = models.CharField(max_length=128, blank=True, default="")
    ark_account_id = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_index=True,
        verbose_name="Account ID",
    )
    account_open_date = models.DateTimeField(null=True, blank=True, db_index=True)
    ftd_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    ftd_date = models.DateTimeField(null=True, blank=True, db_index=True)
    language = models.ForeignKey(
        "main.AgentLanguage",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="leads",
    )
    source = models.ForeignKey(
        "main.AgentSource",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="leads",
    )
    campaign_name = models.CharField(max_length=255, blank=True, default="")
    campaign_placement = models.CharField(max_length=255, blank=True, default="")
    ad_name = models.CharField(max_length=255, blank=True, default="")
    ad_set_name = models.CharField(max_length=255, blank=True, default="")
    dynamic_data = models.JSONField(default=dict, blank=True)
    is_assignable = models.BooleanField(default=True, db_default=True, db_index=True)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="assigned_leads",
        limit_choices_to={"groups__name": "Agent"},
    )
    assigned_team = models.ForeignKey(
        "main.Team",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="leads",
    )
    required_grade = models.ForeignKey(
        Grade,
        to_field="code",
        db_column="required_grade",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="leads_requiring_grade",
        help_text="When set, this lead should only be assigned to agents of this grade.",
    )
    agent_webhook_sent = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Flag indicating if the lead agent details have been successfully synced via webhook.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["source", "stage"]),
            models.Index(fields=["assigned_to", "stage"]),
            models.Index(fields=["assigned_team", "stage"]),
            models.Index(fields=["status", "stage"]),
            models.Index(fields=["assigned_to", "-created_at"]),
            models.Index(fields=["assigned_team", "-created_at"]),
            models.Index(fields=["-created_at"]),
            models.Index(fields=["is_assignable", "assigned_to", "required_grade"]),
        ]

    def save(self, *args, **kwargs):
        if not getattr(settings, "LEAD_AGENT_WEBHOOK_TOKEN", ""):
            self.agent_webhook_sent = True
        if self._state.adding and (not self.stage or self.stage == LeadStage.START):
            self.stage = LeadStage.PROGRESS if (self.ark_account_id or "").strip() else LeadStage.START
        elif not self.stage:
            self.stage = LeadStage.PROGRESS if (self.ark_account_id or "").strip() else LeadStage.START
        if not self.status:
            self.status = LeadStatus.OPEN
        if not self._state.adding:
            old = Lead.objects.filter(id=self.pk).values_list("assigned_to_id", flat=True).first()
            if old != self.assigned_to_id:
                if self.assigned_to_id:
                    from apps.main.models import AgentProfile
                    team_id = AgentProfile.objects.filter(user_id=self.assigned_to_id).values_list("team_id", flat=True).first()
                    self.assigned_team_id = team_id
                else:
                    self.assigned_team_id = None
        super().save(*args, **kwargs)

    @property
    def lead_code(self) -> str:
        if not self.pk:
            return "LEAD-NEW"
        return f"LEAD-{self.pk}"

    def __str__(self):
        return self.lead_code


class AssignmentRule(models.Model):
    name = models.CharField(max_length=128, blank=True, default="")
    sources = models.ManyToManyField(
        "main.AgentSource",
        related_name="assignment_rules",
    )
    grade = models.ForeignKey(
        Grade,
        to_field="code",
        db_column="grade",
        on_delete=models.PROTECT,
        related_name="assignment_rules",
        db_index=True,
    )
    fallback_grade = models.ForeignKey(
        Grade,
        to_field="code",
        db_column="fallback_grade",
        on_delete=models.PROTECT,
        related_name="assignment_rules_as_fallback",
        null=True,
        blank=True,
        db_index=True,
    )
    rollover_grade = models.ForeignKey(
        Grade,
        to_field="code",
        db_column="rollover_grade",
        on_delete=models.PROTECT,
        related_name="assignment_rules_as_rollover",
        null=True,
        blank=True,
    )
    rollover_make_unassignable = models.BooleanField(default=False)
    priority = models.PositiveSmallIntegerField(default=100)
    weight = models.PositiveSmallIntegerField(default=1)
    use_for_new_leads = models.BooleanField(default=False)
    rollover_after_days = models.PositiveSmallIntegerField(null=True, blank=True)
    use_language_filter = models.BooleanField(default=True)
    language_fallback_to_any = models.BooleanField(default=True)
    use_online_filter = models.BooleanField(default=True)
    online_fallback_to_offline = models.BooleanField(default=True)
    dynamic_filters = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)
    last_assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        limit_choices_to={"groups__name": "Agent"},
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("id",)
        indexes = [
            models.Index(fields=["grade", "is_active"]),
            models.Index(fields=["is_active", "updated_at"]),
        ]

    def __str__(self):
        if self.name:
            return self.name
        return f"{self.grade}"

    def clean(self):
        super().clean()
        if self.fallback_grade and self.fallback_grade == self.grade:
            raise ValidationError({"fallback_grade": "Fallback grade must be different from primary grade."})
        if self.rollover_make_unassignable and self.rollover_grade:
            raise ValidationError(
                {"rollover_grade": "Set either rollover grade or unassignable rollover, not both."}
            )


class RoundRobinState(models.Model):
    rule = models.OneToOneField(
        AssignmentRule,
        on_delete=models.CASCADE,
        related_name="round_robin_state",
    )
    last_assigned_agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["updated_at"]),
        ]

    def __str__(self):
        return f"RR<{self.rule_id}> -> {self.last_assigned_agent_id}"


class LeadAssignment(models.Model):
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="assignments")
    rule = models.ForeignKey(
        AssignmentRule,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="lead_assignments",
    )
    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="lead_assignments",
    )
    assigned_at = models.DateTimeField(auto_now_add=True, db_index=True)
    unassigned_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    visible_from = models.DateTimeField(default=timezone.now, db_index=True)
    deactivation_reason = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        choices=[
            ("language_mismatch", "Language Mismatch"),
            ("account_opened", "Account Opened"),
        ],
        db_index=True,
    )

    class Meta:
        ordering = ("-assigned_at",)
        indexes = [
            models.Index(fields=["lead", "is_active"]),
            models.Index(fields=["agent", "is_active"]),
            models.Index(fields=["assigned_at"]),
            models.Index(fields=["lead", "is_active", "-assigned_at", "-id"]),
            models.Index(fields=["agent", "assigned_at", "is_active"], name="leadass_agnt_asgn_act_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["lead"],
                condition=models.Q(is_active=True),
                name="leads_single_active_assignment_per_lead_uniq",
            ),
            models.CheckConstraint(
                condition=(models.Q(is_active=True, unassigned_at__isnull=True))
                | (models.Q(is_active=False, unassigned_at__isnull=False)),
                name="leads_assignment_active_unassigned_consistency_chk",
            ),
        ]

    def __str__(self):
        return f"{self.lead} -> {self.agent_id}"


class CommentRole(models.TextChoices):
    AUDITOR = "AUDITOR", "Auditor"
    TEAM_LEADER = "TEAM_LEADER", "Team Leader"
    MANAGER = "MANAGER", "Manager"
    SUPER_ADMIN = "SUPER_ADMIN", "Super Admin"


class LeadCall(models.Model):
    class Vendor(models.TextChoices):
        SMARTFLO = "SMARTFLO", "Smartflo"

    class Status(models.TextChoices):
        QUEUED = "QUEUED", "Queued"
        ANSWERED = "ANSWERED", "Answered"
        MISSED = "MISSED", "Missed"
        FAILED = "FAILED", "Failed"

    lead = models.ForeignKey(Lead, null=True, blank=True, on_delete=models.CASCADE, related_name="calls")
    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="placed_lead_calls",
    )
    vendor = models.CharField(max_length=20, choices=Vendor.choices, default=Vendor.SMARTFLO, db_index=True)
    ref_id = models.CharField(max_length=64, null=True, blank=True, unique=True, db_index=True)
    call_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED, db_index=True)
    call_connected = models.BooleanField(default=False, db_index=True)
    remark = models.TextField(blank=True, default="")
    call_remark = models.TextField(blank=True, default="")
    remark_pending = models.BooleanField(default=False, db_index=True)
    outbound_sec = models.PositiveIntegerField(null=True, blank=True)
    is_outgoing = models.BooleanField(default=True, db_index=True)
    inbound_sec = models.PositiveIntegerField(null=True, blank=True)
    agent_number = models.CharField(max_length=20, blank=True, default="")
    caller_id = models.CharField(max_length=20, blank=True, default="")
    destination_number = models.CharField(max_length=20, blank=True, default="")
    call_source = models.CharField(max_length=32, blank=True, default="", db_index=True)
    recording_url = models.URLField(max_length=250, blank=True, default="")
    placed_at = models.DateTimeField(auto_now_add=True, db_index=True)
    ended_at = models.DateTimeField(null=True, blank=True, db_index=True)
    raw_response = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True, default="")
    fetch_retry_count = models.PositiveSmallIntegerField(default=0)
    last_fetched_at = models.DateTimeField(null=True, blank=True)

    # Denormalized summary fields for high-performance admin filtering & column display.
    # Note: LeadCallComment and LeadCallAuditRead models serve as the authoritative sources of truth.
    is_read_by_auditor = models.BooleanField(default=False, db_index=True)
    is_auditor_commented = models.BooleanField(default=False, db_index=True)
    is_team_leader_commented = models.BooleanField(default=False, db_index=True)
    is_manager_commented = models.BooleanField(default=False, db_index=True)
    is_superadmin_commented = models.BooleanField(default=False, db_index=True)

    class Meta:
        ordering = ("-placed_at",)
        indexes = [
            models.Index(fields=["lead", "placed_at"]),
            models.Index(fields=["agent", "placed_at"]),
            models.Index(fields=["agent", "call_connected", "placed_at"]),
            models.Index(fields=["vendor", "status", "placed_at"]),
            models.Index(fields=["call_id"]),
            models.Index(fields=["lead", "call_connected"]),
            models.Index(fields=["call_id", "is_outgoing"], name="leadcall_callid_direction"),
            models.Index(fields=["lead", "call_source"]),
            models.Index(fields=["agent", "call_source"]),
            models.Index(fields=["is_read_by_auditor"]),
            models.Index(fields=["is_auditor_commented"]),
            models.Index(fields=["is_team_leader_commented"]),
            models.Index(fields=["is_manager_commented"]),
            models.Index(fields=["is_superadmin_commented"]),
        ]

    def __str__(self) -> str:
        return f"{self.lead_id}:{self.vendor}:{self.ref_id or '-'}"


class LeadCallAuditRead(models.Model):
    lead_call = models.ForeignKey(LeadCall, on_delete=models.CASCADE, related_name="auditor_reads")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="call_audits_read")
    first_played_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("-first_played_at",)
        constraints = [
            models.UniqueConstraint(
                fields=["lead_call", "user"],
                name="unique_lead_call_auditor_read",
            )
        ]

    def __str__(self) -> str:
        return f"Call #{self.lead_call_id} read by User #{self.user_id}"


class LeadCallComment(models.Model):
    lead_call = models.ForeignKey(LeadCall, on_delete=models.CASCADE, related_name="audit_comments")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="lead_call_comments")
    # Snapshot of the user's active role at the exact time the comment was created
    role = models.CharField(max_length=32, choices=CommentRole.choices, db_index=True)
    comment = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["lead_call", "role"]),
            models.Index(fields=["user", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"Comment on Call #{self.lead_call_id} by {self.role} #{self.user_id}"


class LeadCallWebhook(models.Model):
    lead_call = models.ForeignKey(
        LeadCall,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="webhooks",
    )
    vendor = models.CharField(max_length=20, choices=LeadCall.Vendor.choices, default=LeadCall.Vendor.SMARTFLO, db_index=True)
    ref_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    call_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    uuid = models.CharField(max_length=64, blank=True, default="", db_index=True)
    call_status = models.CharField(max_length=32, blank=True, default="", db_index=True)
    payload = models.JSONField(default=dict, blank=True)
    received_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ("-received_at",)
        indexes = [
            models.Index(fields=["vendor", "received_at"]),
            models.Index(fields=["ref_id", "received_at"]),
            models.Index(fields=["call_id", "received_at"]),
            models.Index(fields=["lead_call", "received_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.vendor}:{self.ref_id or self.call_id or self.id}"


class LeadCallRecord(models.Model):
    lead_call = models.OneToOneField(LeadCall, on_delete=models.CASCADE, related_name="record")
    vendor = models.CharField(max_length=20, choices=LeadCall.Vendor.choices, default=LeadCall.Vendor.SMARTFLO, db_index=True)
    call_id = models.CharField(max_length=64, unique=True, db_index=True)
    ref_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    status = models.CharField(max_length=32, blank=True, default="", db_index=True)
    recording_url = models.URLField(max_length=250, blank=True, default="")
    payload = models.JSONField(default=dict, blank=True)
    synced_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ("-synced_at",)
        indexes = [
            models.Index(fields=["vendor", "synced_at"]),
            models.Index(fields=["status", "synced_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.vendor}:{self.call_id}"


class LeadActivity(models.Model):
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="activities")
    type = models.CharField(max_length=20, choices=LeadActivityType.choices, db_index=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="lead_activities_created",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["lead", "created_at"]),
            models.Index(fields=["type", "created_at"]),
        ]

    def __str__(self):
        return f"{self.lead} [{self.type}]"


DEFAULT_LIST_DISPLAY = (
    "lead_id_display",
    "name",
    "account_id_display",
    "account_open_date_display",
    "source",
    "language",
    "lead_assigned_to_display",
    "team_display",
    "assignment_date_display",
    "first_call_time_diff_display",
    "team_leader_display",
    "previous_agent_display",
    "active_assignment_rule_display",
    "is_assignable_display",
    "creation_date_display",
    "status",
    "ftd_amount_display",
    "ftd_date_display",
    "call_attempts_display",
    "last_called_at_display",
    "latest_remark_display",
    "reminder_action",
    "call_action",
    "msg_action",
)



from django.contrib.auth.models import Group


class LeadColumnPermission(models.Model):
    group = models.OneToOneField(
        Group,
        on_delete=models.CASCADE,
        related_name="lead_column_permission",
        verbose_name="Role / Group",
    )
    allowed_columns = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True, verbose_name="Is Active")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("group__name",)
        verbose_name = "Lead Column Permission"
        verbose_name_plural = "Lead Column Permissions"

    def __str__(self):
        return self.group.name


def get_allowed_columns_for_user(user) -> list[str]:
    if not user or not user.is_authenticated:
        return []

    if user.is_superuser or is_other_role(user) or bool(getattr(user, "user_permissions", None) and user.user_permissions.exists()):
        return list(DEFAULT_LIST_DISPLAY)

    # Get user's groups
    user_groups = user.groups.all()
    if not user_groups.exists():
        return list(DEFAULT_LIST_DISPLAY)

    # Load active permission configurations for user groups
    # If no configuration is stored/active for a group, it defaults to DEFAULT_LIST_DISPLAY
    allowed_cols = set()
    has_active_permissions = False
    
    permissions = LeadColumnPermission.objects.filter(
        group__in=user_groups, is_active=True
    ).select_related("group")
    
    permission_map = {perm.group_id: perm.allowed_columns for perm in permissions}
    
    for group in user_groups:
        if group.id in permission_map:
            role_cols = permission_map[group.id]
            if role_cols:
                allowed_cols.update(role_cols)
                has_active_permissions = True
            else:
                allowed_cols.update(DEFAULT_LIST_DISPLAY)
                has_active_permissions = True
        else:
            allowed_cols.update(DEFAULT_LIST_DISPLAY)

    if not has_active_permissions:
        return list(DEFAULT_LIST_DISPLAY)

    return [col for col in DEFAULT_LIST_DISPLAY if col in allowed_cols]


class LeadListPreference(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="lead_list_preference",
    )
    columns = models.JSONField(default=list, blank=True)
    column_widths = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["updated_at"]),
        ]

    def __str__(self):
        return f"LeadListPreference<{self.user_id}>"

    def clean(self):
        super().clean()
        if self.user:
            allowed = get_allowed_columns_for_user(self.user)
            if isinstance(self.columns, list):
                self.columns = [col for col in self.columns if col in allowed]
            else:
                self.columns = []

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class SavedLeadFilter(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="lead_saved_filters",
    )
    name = models.CharField(max_length=255)
    filter_rows = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=["user", "-created_at"]),
        ]

    def __str__(self):
        return f"SavedLeadFilter<{self.user_id}: {self.name}>"


class LeadReminder(models.Model):
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="reminders")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="lead_reminders",
    )
    remind_at = models.DateTimeField(db_index=True)
    note = models.TextField(blank=True, default="")
    is_triggered = models.BooleanField(default=False, db_index=True)
    is_completed = models.BooleanField(default=False, db_index=True)
    triggered_at = models.DateTimeField(null=True, blank=True, db_index=True)
    completed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("-remind_at", "-id")
        indexes = [
            models.Index(fields=["lead", "created_by", "is_completed", "remind_at"]),
            models.Index(fields=["is_triggered", "is_completed", "remind_at"]),
            models.Index(fields=["created_by", "completed_at"], name="leadrem_cby_completed_idx"),
        ]

    def __str__(self):
        return f"LeadReminder<{self.id}:{self.lead_id}:{self.created_by_id}>"


class BulkLeadAction(models.Model):
    class ActionType(models.TextChoices):
        ASSIGN_TO_AGENT = "ASSIGN_TO_AGENT", "Assign to Agent"
        RESET_TO_POOL = "RESET_TO_POOL", "Reset to Pool"

    action_type = models.CharField(max_length=20, choices=ActionType.choices, db_index=True)
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="bulk_lead_actions",
    )
    target_agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    lead_count = models.PositiveIntegerField(default=0)
    results_summary = models.JSONField(default=dict, blank=True)
    executed_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ("-executed_at",)
        indexes = [
            models.Index(fields=["action_type", "-executed_at"]),
            models.Index(fields=["performed_by", "-executed_at"]),
        ]

    def __str__(self):
        performer = self.performed_by.name if self.performed_by else "Unknown"
        return f"BulkLeadAction<{self.action_type} by {performer} at {self.executed_at}>"


class BulkLeadActionItem(models.Model):
    bulk_action = models.ForeignKey(
        BulkLeadAction,
        on_delete=models.CASCADE,
        related_name="items",
    )
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="bulk_action_items")
    success = models.BooleanField(default=False)
    error_message = models.CharField(max_length=255, blank=True, default="")
    stage_before = models.CharField(max_length=24, blank=True, default="")
    stage_after = models.CharField(max_length=24, blank=True, default="")
    status_before = models.CharField(max_length=20, blank=True, default="")
    status_after = models.CharField(max_length=20, blank=True, default="")
    assigned_to_before = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    assigned_to_after = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )

    class Meta:
        ordering = ("id",)
        indexes = [
            models.Index(fields=["bulk_action", "success"]),
        ]

    def __str__(self):
        return f"BulkLeadActionItem<{self.bulk_action_id}:{self.lead_id}:{self.success}>"


class FailedFTD(models.Model):
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="failed_ftds")
    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="failed_ftds",
    )
    failed_ftd_date = models.DateTimeField(db_index=True)
    failed_ftd_amount = models.DecimalField(max_digits=12, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-failed_ftd_date", "-id")
        indexes = [
            models.Index(fields=["lead", "agent", "failed_ftd_date"]),
        ]

    def __str__(self) -> str:
        return f"FailedFTD<{self.lead_id}:{self.agent_id}:{self.failed_ftd_amount}>"


class FailedFTDLeadManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(failed_ftds__agent=F('assigned_to')).distinct()


class FailedFTDLead(Lead):
    objects = FailedFTDLeadManager()

    class Meta:
        proxy = True
        default_permissions = ()
        verbose_name = "Failed Ftd"
        verbose_name_plural = "Failed Ftds"


class CustomerLogin(models.Model):
    lead = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="customer_logins")
    agent = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="customer_logins",
    )
    account_id = models.CharField(max_length=64, blank=True)
    login_date = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-login_date", "-id")
        indexes = [
            models.Index(fields=["lead", "agent", "login_date"]),
        ]

    def __str__(self) -> str:
        return f"CustomerLogin<{self.lead_id}:{self.agent_id}:{self.login_date}>"


class CustomerLoginLeadManager(models.Manager):
    def get_queryset(self):
        return super().get_queryset().filter(customer_logins__agent=F('assigned_to')).distinct()


class CustomerLoginLead(Lead):
    objects = CustomerLoginLeadManager()

    class Meta:
        proxy = True
        default_permissions = ()
        verbose_name = "Customer Login"
        verbose_name_plural = "Customer Logins"


