from django.apps import AppConfig


class FtdBonusConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.ftd_bonus"

    def ready(self):
        from . import signals  # noqa: F401
        from auditlog.registry import auditlog
        from .models import FtdBonusConfig as BonusConfigModel, FtdDailyIncentive

        auditlog.register(BonusConfigModel)
        auditlog.register(FtdDailyIncentive)

