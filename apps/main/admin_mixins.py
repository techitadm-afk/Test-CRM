import json
from django.db import OperationalError, ProgrammingError
from django.http import JsonResponse
from django.urls import path, reverse

from apps.main.models import UserAdminListPreference


class UserColumnPreferenceMixin:
    """
    Mixin for ModelAdmin classes to enable per-user persistent column selection,
    reordering, and column width resizing using UserAdminListPreference.

    Requires setting `preference_scope` on the inheriting ModelAdmin class,
    e.g. `preference_scope = "leads.leadcall"`.
    """

    preference_scope: str = ""
    list_before_template = None
    min_column_width_px: int = 50
    max_column_width_px: int = 800

    def get_all_available_columns(self, request) -> list[str]:
        """
        Returns all possible columns available for selection.
        Defaults to `list_display` defined on the class or super().
        Can be overridden by child class.
        """
        if hasattr(self, "all_columns") and self.all_columns:
            return list(self.all_columns)
        if hasattr(self, "list_display") and self.list_display:
            return list(self.list_display)
        return []

    def get_allowed_columns(self, request) -> list[str]:
        """
        Returns allowed columns for the given request user.
        Defaults to `get_all_available_columns`. Override for role-scoped column permissions.
        """
        return self.get_all_available_columns(request)

    def get_column_labels(self, request) -> dict[str, str]:
        """
        Returns a dictionary mapping column keys to human-readable labels.
        """
        labels = {}
        for col in self.get_allowed_columns(request):
            label = None
            if hasattr(self, col):
                attr = getattr(self, col)
                if hasattr(attr, "short_description"):
                    label = str(attr.short_description)
            if not label and hasattr(self.model, col):
                attr = getattr(self.model, col)
                if hasattr(attr, "short_description"):
                    label = str(attr.short_description)
            if not label:
                try:
                    field = self.model._meta.get_field(col)
                    label = str(field.verbose_name).title()
                except Exception:
                    pass
            if not label:
                label = col.replace("_", " ").title()
            labels[col] = label
        return labels

    def _sanitize_column_preference(self, values, allowed: list[str]) -> list[str]:
        if not isinstance(values, list):
            return []
        allowed_set = set(allowed)
        seen = set()
        sanitized = []
        for raw_val in values:
            col = str(raw_val or "").strip()
            if col in allowed_set and col not in seen:
                seen.add(col)
                sanitized.append(col)
        return sanitized

    def _sanitize_column_widths(self, values, allowed: list[str]) -> dict[str, int]:
        if not isinstance(values, dict):
            return {}
        allowed_set = set(allowed)
        sanitized: dict[str, int] = {}
        for raw_key, raw_width in values.items():
            key = str(raw_key or "").strip()
            if key not in allowed_set:
                continue
            try:
                width = int(raw_width)
            except (TypeError, ValueError):
                continue
            width = max(self.min_column_width_px, min(self.max_column_width_px, width))
            sanitized[key] = width
        return sanitized

    def _user_selected_columns(self, request) -> list[str] | None:
        if not request.user.is_authenticated or not self.preference_scope:
            return None
        try:
            raw = (
                UserAdminListPreference.objects.filter(
                    user_id=request.user.id, scope=self.preference_scope
                )
                .values_list("columns", flat=True)
                .first()
            )
        except (ProgrammingError, OperationalError):
            return None

        if not isinstance(raw, list):
            return None
        allowed = self.get_allowed_columns(request)
        selected = self._sanitize_column_preference(raw, allowed)
        return selected if selected else None

    def _user_column_widths(self, request) -> dict[str, int]:
        if not request.user.is_authenticated or not self.preference_scope:
            return {}
        try:
            raw = (
                UserAdminListPreference.objects.filter(
                    user_id=request.user.id, scope=self.preference_scope
                )
                .values_list("column_widths", flat=True)
                .first()
            )
        except (ProgrammingError, OperationalError):
            return {}

        allowed = self.get_allowed_columns(request)
        return self._sanitize_column_widths(raw, allowed)

    def get_list_display(self, request):
        allowed = self.get_allowed_columns(request)
        selected = self._user_selected_columns(request)
        if not selected:
            return tuple(allowed)
        return tuple(selected)

    def column_preferences_view(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Authentication required"}, status=403)
        if not self.preference_scope:
            return JsonResponse({"ok": False, "error": "Preference scope not configured"}, status=500)

        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)

        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except Exception:
            return JsonResponse({"ok": False, "error": "Invalid JSON payload"}, status=400)

        allowed = self.get_allowed_columns(request)

        if bool(payload.get("reset")):
            UserAdminListPreference.objects.filter(
                user_id=request.user.id, scope=self.preference_scope
            ).delete()
            return JsonResponse(
                {
                    "ok": True,
                    "columns": allowed,
                    "column_widths": {},
                    "is_default": True,
                },
                status=200,
            )

        has_columns_payload = "columns" in payload
        has_widths_payload = "column_widths" in payload
        if not has_columns_payload and not has_widths_payload:
            return JsonResponse({"ok": False, "error": "Nothing to update."}, status=400)

        existing = UserAdminListPreference.objects.filter(
            user_id=request.user.id, scope=self.preference_scope
        ).first()

        selected = self._sanitize_column_preference(
            payload.get("columns")
            if has_columns_payload
            else (existing.columns if existing else allowed),
            allowed,
        )
        if not selected:
            return JsonResponse({"ok": False, "error": "Select at least one column."}, status=400)

        widths = self._sanitize_column_widths(
            payload.get("column_widths")
            if has_widths_payload
            else (existing.column_widths if existing else {}),
            allowed,
        )

        is_default = selected == list(allowed) and not widths
        if is_default:
            UserAdminListPreference.objects.filter(
                user_id=request.user.id, scope=self.preference_scope
            ).delete()
        else:
            UserAdminListPreference.objects.update_or_create(
                user_id=request.user.id,
                scope=self.preference_scope,
                defaults={"columns": selected, "column_widths": widths},
            )

        return JsonResponse(
            {
                "ok": True,
                "columns": selected,
                "column_widths": widths,
                "is_default": is_default,
            },
            status=200,
        )

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        allowed = self.get_allowed_columns(request)
        selected = list(self.get_list_display(request))
        widths = self._user_column_widths(request)
        labels = self.get_column_labels(request)

        columns_data = {
            "all_columns": allowed,
            "selected_columns": selected,
            "labels": labels,
        }

        save_url_name = "admin:%s_%s_column_preferences" % (
            self.opts.app_label,
            self.opts.model_name,
        )

        extra_context.update(
            {
                "user_column_preferences_data_json": json.dumps(columns_data),
                "user_column_widths_data_json": json.dumps(widths),
                "user_has_custom_columns": selected != list(allowed) or bool(widths),
                "user_column_pref_save_url": reverse(save_url_name),
            }
        )
        return super().changelist_view(request, extra_context=extra_context)

    def get_urls(self):
        urls = super().get_urls()
        info = self.opts.app_label, self.opts.model_name
        custom_urls = [
            path(
                "column-preferences/",
                self.admin_site.admin_view(self.column_preferences_view),
                name="%s_%s_column_preferences" % info,
            ),
        ]
        return custom_urls + urls
