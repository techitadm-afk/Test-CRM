from django.contrib.auth.models import Group
from django.db import transaction

from apps.main.services.permissions import (
    DEFAULT_ROLES,
    DEFAULT_ROLE_GROUP_NAMES,
    is_default_role,
    is_other_role,
)

DEFAULT_ROLE_NAMES = (
    "Agent",
    "Team Leader",
    "Manager",
    "Backend Read",
    "Backend Write",
    "Auditors",
)


@transaction.atomic
def bootstrap_default_roles() -> None:
    """
    Ensure required auth groups exist.
    Groups are only permission containers; no business logic should depend on them.
    """
    for role_name in DEFAULT_ROLE_NAMES:
        Group.objects.get_or_create(name=role_name)


__all__ = [
    "DEFAULT_ROLES",
    "DEFAULT_ROLE_GROUP_NAMES",
    "DEFAULT_ROLE_NAMES",
    "bootstrap_default_roles",
    "is_default_role",
    "is_other_role",
]

