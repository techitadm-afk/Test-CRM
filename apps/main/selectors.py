from django.contrib.auth import get_user_model
from django.db.models import Q, QuerySet

from .models import Team

User = get_user_model()


def get_teams_for_manager(manager: User) -> QuerySet[Team]:
    """Return all teams directly owned by the manager."""
    return Team.objects.filter(managers=manager).prefetch_related("managers", "team_leaders")


def get_nested_team_scope(user: User) -> QuerySet[Team]:
    """
    Return teams visible for a hierarchy user:
    - managers: teams they manage
    - team leaders: teams they lead
    - agents: their own team
    """
    qs = Team.objects.all().prefetch_related("managers", "team_leaders")

    if qs.filter(managers=user).exists():
        return qs.filter(managers=user)
    if qs.filter(team_leaders=user).exists():
        return qs.filter(team_leaders=user)

    return qs.filter(agents__user=user).distinct()


def get_users_visible_to_manager(manager: User) -> QuerySet[User]:
    teams = Team.objects.filter(managers=manager)
    return User.objects.filter(
        Q(managed_teams__in=teams) | Q(led_teams__in=teams) | Q(agent_profile__team__in=teams)
    ).distinct()
