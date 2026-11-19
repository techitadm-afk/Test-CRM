from __future__ import annotations

from apps.main.services.permissions import is_other_role


def admin_ui_flags(request):
    user = getattr(request, "user", None)
    hide_password_change = False
    if user and user.is_authenticated and not is_other_role(user):
        hide_password_change = user.groups.filter(name__in=("Agent", "Agent Group")).exists()
    return {"hide_password_change": hide_password_change}
