from django.apps import AppConfig


class LeadsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.leads"
    verbose_name = "Leads"

    def ready(self):
        from . import signals  # noqa: F401
        from auditlog.registry import auditlog
        from .models import (
            Lead,
            LeadAssignment,
            AssignmentRule,
            LeadReminder,
            LeadActivity,
            LeadColumnPermission,
            BulkLeadAction,
            FailedFTD,
        )

        auditlog.register(Lead)
        auditlog.register(LeadAssignment)
        auditlog.register(AssignmentRule)
        auditlog.register(LeadReminder)
        auditlog.register(LeadActivity)
        auditlog.register(LeadColumnPermission)
        auditlog.register(BulkLeadAction)
        auditlog.register(FailedFTD)
