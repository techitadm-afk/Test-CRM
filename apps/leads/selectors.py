from django.contrib.auth import get_user_model
from django.db.models import Q, QuerySet

from apps.leads.models import Lead
from apps.main.services.permissions import is_other_role

User = get_user_model()


def get_visible_leads(user: User) -> QuerySet[Lead]:
    """
    Visibility rules (service/query layer, not model layer):
    - superuser / non-default roles: all leads (un-scoped by hierarchy)
    - manager: all leads
    - team leader: leads in teams they lead + own assigned leads
    - agent: leads currently assigned to them
    - Combined TL+Agent: union of team leads and own assigned leads
    """
    base_qs = Lead.objects.select_related("assigned_to", "assigned_team")

    if not user or not getattr(user, "is_authenticated", False):
        return base_qs.none()

    if user.is_superuser or is_other_role(user):
        return base_qs

    if user.managed_teams.exists():
        return base_qs

    is_team_leader = user.led_teams.exists()
    is_agent = user.groups.filter(name="Agent").exists()

    if is_team_leader and is_agent:
        # Combined role: union of team leads AND own assigned leads
        return base_qs.filter(
            Q(assigned_team__team_leaders=user) | Q(assigned_to=user)
        ).distinct()

    if is_team_leader:
        return base_qs.filter(assigned_team__team_leaders=user)

    if is_agent:
        return base_qs.filter(Q(assigned_to=user))

    return base_qs.none()
