from __future__ import annotations

from django.db.models.signals import post_migrate
from django.dispatch import receiver


DEFAULT_GRADE_CODES = ("G1_WFO", "G1_WFH", "G2", "GR")


@receiver(post_migrate)
def ensure_default_grades(sender, **kwargs):
    if getattr(sender, "label", "") != "main":
        return
    from apps.main.models import Grade

    for code in DEFAULT_GRADE_CODES:
        Grade.objects.get_or_create(code=code)
