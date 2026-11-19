from __future__ import annotations

from django.http import HttpResponseForbidden

from apps.main.services.permissions import is_other_role


class BlockAgentPasswordChangeMiddleware:
    BLOCKED_GROUPS = {"Agent"}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user and user.is_authenticated and self._is_agent_group_user(user):
            path = str(request.path or "")
            if path.startswith("/admin/password_change"):
                return HttpResponseForbidden("Password change is not available for Agent Group users.")
            if path.startswith("/admin/auth/user/") and path.endswith("/password/"):
                return HttpResponseForbidden("Password change is not available for Agent Group users.")
        return self.get_response(request)

    def _is_agent_group_user(self, user) -> bool:
        if is_other_role(user):
            return False
        return user.groups.filter(name__in=self.BLOCKED_GROUPS).exists()
