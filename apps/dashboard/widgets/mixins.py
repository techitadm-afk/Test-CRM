from apps.main.models import AgentProfile, Team, User
from apps.main.services.permissions import is_other_role
from apps.utils.filters import parse_multi_values, apply_multi_value_filter, get_filter_op

MANAGER_GROUP_NAMES = ("Manager", "Manager Group")
TEAM_LEADER_GROUP_NAMES = ("Team Leader", "Team Leader Group")
AGENT_GROUP_NAMES = ("Agent", "Agent Group")


class RoleScopingMixin:
    def apply_common_lead_filters(self, queryset, filters, lead_prefix=""):
        prefix = f"{lead_prefix}__" if lead_prefix else ""

        # Multi-value filter support
        sources = [v for v in parse_multi_values(filters, "source") if v]
        assigned_users = [v for v in parse_multi_values(filters, "assigned_user") if v]
        teams = [v for v in parse_multi_values(filters, "team") if v]
        grades = [v for v in parse_multi_values(filters, "grade") if v]
        statuses = [v for v in parse_multi_values(filters, "status") if v]
        languages = [v for v in parse_multi_values(filters, "language") if v]

        if len(sources) > 1:
            queryset = queryset.filter(**{f"{prefix}source_id__in": [int(s) for s in sources]})
        elif sources:
            queryset = queryset.filter(**{f"{prefix}source_id": int(sources[0])})

        if len(assigned_users) > 1:
            queryset = queryset.filter(**{f"{prefix}assigned_to_id__in": [int(u) for u in assigned_users]})
        elif assigned_users:
            queryset = queryset.filter(**{f"{prefix}assigned_to_id": int(assigned_users[0])})

        if len(teams) > 1:
            queryset = queryset.filter(**{f"{prefix}assigned_team_id__in": [int(t) for t in teams]})
        elif teams:
            queryset = queryset.filter(**{f"{prefix}assigned_team_id": int(teams[0])})

        if len(grades) > 1:
            queryset = queryset.filter(**{f"{prefix}assigned_to__agent_profile__grade__code__in": grades})
        elif grades:
            queryset = queryset.filter(**{f"{prefix}assigned_to__agent_profile__grade__code": grades[0]})

        if len(statuses) > 1:
            queryset = queryset.filter(**{f"{prefix}status__in": statuses})
        elif statuses:
            queryset = queryset.filter(**{f"{prefix}status": statuses[0]})

        if len(languages) > 1:
            queryset = queryset.filter(**{f"{prefix}language_id__in": [int(l) for l in languages]})
        elif languages:
            queryset = queryset.filter(**{f"{prefix}language_id": int(languages[0])})

        return queryset

    def _is_group_member(self, request_user, group_names) -> bool:
        return request_user.groups.filter(name__in=group_names).exists()

    def _is_other_role(self, request_user) -> bool:
        return is_other_role(request_user)

    def _is_manager(self, request_user) -> bool:
        return self._is_group_member(request_user, MANAGER_GROUP_NAMES)

    def _is_team_leader(self, request_user) -> bool:
        return self._is_group_member(request_user, TEAM_LEADER_GROUP_NAMES)

    def _is_agent(self, request_user) -> bool:
        return self._is_group_member(request_user, AGENT_GROUP_NAMES)

    def _is_backend_read(self, request_user) -> bool:
        return self._is_other_role(request_user)

    def _is_backend_write(self, request_user) -> bool:
        return self._is_other_role(request_user) and request_user.has_perm("leads.change_lead")

    def get_visible_user_ids(self, request_user):
        if request_user.is_superuser or self._is_other_role(request_user) or self._is_manager(request_user):
            return User.objects.values_list("id", flat=True)
        if self._is_team_leader(request_user):
            return AgentProfile.objects.filter(team__team_leaders=request_user).values_list("user_id", flat=True)
        if self._is_agent(request_user):
            return User.objects.filter(id=request_user.id).values_list("id", flat=True)
        return User.objects.none().values_list("id", flat=True)

    def scope_lead_queryset(self, queryset, request_user, lead_field="assigned_to"):
        if request_user.is_superuser or self._is_other_role(request_user) or self._is_manager(request_user):
            return queryset
        if self._is_team_leader(request_user):
            team_agent_ids = AgentProfile.objects.filter(team__team_leaders=request_user).values_list("user_id", flat=True)
            return queryset.filter(**{f"{lead_field}__id__in": team_agent_ids})
        if self._is_agent(request_user):
            return queryset.filter(**{f"{lead_field}_id": request_user.id})
        return queryset.none()

    def get_visible_team_ids(self, request_user):
        """Return team IDs the user can see call metrics for."""
        if request_user.is_superuser or self._is_other_role(request_user) or self._is_manager(request_user):
            return Team.objects.values_list("id", flat=True)
        if self._is_team_leader(request_user):
            return Team.objects.filter(team_leaders=request_user).values_list("id", flat=True)
        if self._is_agent(request_user):
            return AgentProfile.objects.filter(user=request_user).values_list("team_id", flat=True)
        return Team.objects.none().values_list("id", flat=True)
