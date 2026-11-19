from django.apps import AppConfig


class MainConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.main"
    verbose_name = "Main Identity"

    def ready(self):
        from . import signals  # noqa: F401
        from . import bootstrap  # noqa: F401
        from auditlog.registry import auditlog
        from .models import User, Team, AgentProfile, AgentSource, AgentLanguage, Grade

        auditlog.register(User)
        auditlog.register(Team)
        auditlog.register(AgentProfile)
        auditlog.register(AgentSource)
        auditlog.register(AgentLanguage)
        auditlog.register(Grade)
