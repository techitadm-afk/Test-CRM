from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from django.contrib.auth.models import AbstractBaseUser, AnonymousUser

DEFAULT_ROLES: set[str] = {"Manager", "Team Leader", "Agent"}
DEFAULT_ROLE_GROUP_NAMES: tuple[str, ...] = (
    "Manager",
    "Manager Group",
    "Team Leader",
    "Team Leader Group",
    "Agent",
    "Agent Group",
)


def is_default_role(user: AbstractBaseUser | AnonymousUser | None) -> bool:
    """
    Return True if user belongs ONLY to default hierarchy roles (Manager, Team Leader, Agent).
    """
    if not user or not getattr(user, "is_authenticated", False):
        return False
    return user.groups.filter(name__in=DEFAULT_ROLE_GROUP_NAMES).exists() and not is_other_role(user)


def is_other_role(user: AbstractBaseUser | AnonymousUser | None) -> bool:
    """
    Return True if user belongs to ANY non-default role/group (e.g. Auditors, Backend Read,
    Backend Write, QA Auditor, Compliance Officer, or any custom auth group).

    Non-default roles operate outside the Manager -> Team Leader -> Agent hierarchy.
    When granted Django model permissions, they receive full non-hierarchical data access.
    """
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if getattr(user, "is_superuser", False):
        return False
    has_non_default_group = user.groups.exclude(name__in=DEFAULT_ROLE_GROUP_NAMES).exists()
    has_no_default_group = not user.groups.filter(name__in=DEFAULT_ROLE_GROUP_NAMES).exists()
    has_direct_perms = bool(getattr(user, "user_permissions", None) and user.user_permissions.exists())
    return has_non_default_group or (has_no_default_group and has_direct_perms)

