import json
import logging
from datetime import date, timedelta

from django.contrib import admin
from django.contrib.admin.views.decorators import staff_member_required
from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.generic import TemplateView

from django.urls import reverse

from apps.dashboard.models import DashboardLayout, SavedDashboardFilter
from apps.dashboard.services.default_layout import DEFAULT_DASHBOARD_LAYOUT
from apps.dashboard.widgets.mixins import RoleScopingMixin
from apps.dashboard.widgets.registry import WidgetRegistry
from apps.leads.constants import LeadStatus
from apps.main.models import AgentLanguage, AgentSource, Grade, Team, User

logger = logging.getLogger(__name__)


def _parse_date_param(raw):
    value = (raw or "").strip()
    if not value:
        return date.today()
    try:
        return date.fromisoformat(value)
    except ValueError:
        return date.today()


def _normalize_saved_layout(saved_layout, default_layout):
    def _to_int(value, fallback):
        try:
            return int(value)
        except (TypeError, ValueError):
            return fallback

    default_by_id = {
        item["id"]: {
            "id": item["id"],
            "x": _to_int(item.get("x", 0), 0),
            "y": _to_int(item.get("y", 0), 0),
            "w": max(1, _to_int(item.get("w", 3), 3)),
            "h": max(1, _to_int(item.get("h", 2), 2)),
        }
        for item in default_layout
    }
    if not isinstance(saved_layout, list):
        return list(default_by_id.values())

    merged = {}
    for item in saved_layout:
        if not isinstance(item, dict):
            continue
        widget_id = item.get("id")
        if widget_id not in default_by_id:
            continue
        base = default_by_id[widget_id]
        merged[widget_id] = {
            "id": widget_id,
            "x": _to_int(item.get("x", base["x"]), base["x"]),
            "y": _to_int(item.get("y", base["y"]), base["y"]),
            "w": max(1, _to_int(item.get("w", base["w"]), base["w"])),
            "h": max(1, _to_int(item.get("h", base["h"]), base["h"])),
        }

    normalized = []
    for item in default_layout:
        normalized.append(merged.get(item["id"], default_by_id[item["id"]]))
    return normalized


def _normalize_visibility(saved_visibility, default_visibility):
    if not isinstance(saved_visibility, dict):
        return dict(default_visibility)
    normalized = dict(default_visibility)
    for key, value in saved_visibility.items():
        if key in normalized:
            normalized[key] = bool(value)
    # Never allow an entirely empty dashboard due to stale/corrupt visibility state.
    if not any(normalized.values()):
        return dict(default_visibility)
    return normalized


@method_decorator(staff_member_required, name="dispatch")
class DashboardView(TemplateView):
    template_name = "admin/dashboard/change_form.html"

    def get_context_data(self, **kwargs):
        context = {
            **admin.site.each_context(self.request),
            **super().get_context_data(**kwargs),
            "title": "Dashboard",
        }
        default_layout = DEFAULT_DASHBOARD_LAYOUT["layout"]
        default_visibility = DEFAULT_DASHBOARD_LAYOUT["visibility"]
        layout = DashboardLayout.objects.filter(user=self.request.user).first()
        effective_layout = _normalize_saved_layout(layout.layout_json if layout else None, default_layout)
        effective_visibility = _normalize_visibility(layout.widget_visibility if layout else None, default_visibility)
        layout_by_id = {item["id"]: item for item in effective_layout}

        widgets = []
        for widget in WidgetRegistry.all_widgets():
            position = layout_by_id.get(widget["key"], {})
            widgets.append(
                {
                    **widget,
                    "x": int(position.get("x", 0)),
                    "y": int(position.get("y", 0)),
                    "w": int(position.get("w", widget.get("default_width", 3))),
                    "h": int(position.get("h", widget.get("default_height", 2))),
                    "visible": bool(effective_visibility.get(widget["key"], True)),
                }
            )

        context["layout"] = {
            "layout": effective_layout,
            "visibility": effective_visibility,
        }
        context["default_layout"] = DEFAULT_DASHBOARD_LAYOUT
        context["widgets"] = widgets

        # Parse selected filter options from request.GET
        selected_date_preset = self.request.GET.get("date_preset", "")
        if len(self.request.GET) > 0:
            selected_date_from = self.request.GET.get("date_from", "")
            selected_date_to = self.request.GET.get("date_to", "")
        else:
            selected_date_preset = "today"
            selected_date_from = str(date.today().replace(day=1))
            selected_date_to = str(date.today())

        context["filter_options"] = {
            "date_preset": selected_date_preset,
            "date_from": selected_date_from,
            "date_to": selected_date_to,
            "selected_sources": self.request.GET.getlist("source"),
            "selected_assigned_users": self.request.GET.getlist("assigned_user"),
            "selected_teams": self.request.GET.getlist("team"),
            "selected_grades": self.request.GET.getlist("grade"),
            "selected_statuses": self.request.GET.getlist("status"),
            "selected_languages": self.request.GET.getlist("language"),
            "sources": list(AgentSource.objects.order_by("name").values("id", "name")),
            "assigned_users": list(
                User.objects.filter(
                    is_staff=True,
                    is_active=True,
                    groups__name__in=("Agent", "Agent Group"),
                )
                .distinct()
                .order_by("name", "id")
                .values("id", "name", "email", "agent_profile__team_id", "agent_profile__team__name")
            ),
            "teams": list(Team.objects.order_by("name", "id").values("id", "name")),
            "grades": list(Grade.objects.order_by("code").values("code")),
            "statuses": [{"value": s[0], "label": s[1]} for s in LeadStatus.choices],
            "languages": list(AgentLanguage.objects.order_by("name", "id").values("id", "name")),
        }

        # Saved filters for current user
        saved_filters = SavedDashboardFilter.objects.filter(user=self.request.user).order_by("-created_at")
        saved_filters_data = []
        for sf in saved_filters:
            saved_filters_data.append({
                "id": sf.id,
                "name": sf.name,
                "filters": sf.filters,
                "created_at": sf.created_at.isoformat(),
            })
        context["saved_filters"] = saved_filters_data
        context["saved_filter_form_url"] = reverse("admin:dashboard_saved_filters")

        return context



@method_decorator(staff_member_required, name="dispatch")
class WidgetDataView(View, RoleScopingMixin):
    def get(self, request, widget_key):
        widget = WidgetRegistry.get_widget(widget_key)
        if not widget:
            return JsonResponse({"ok": False, "error": "Widget not found"}, status=404)

        filters = {
            "date_from": _parse_date_param(request.GET.get("date_from")),
            "date_to": _parse_date_param(request.GET.get("date_to")),
            "source": [v.strip() for v in request.GET.getlist("source") if str(v or "").strip()],
            "assigned_user": [v.strip() for v in request.GET.getlist("assigned_user") if str(v or "").strip()],
            "team": [v.strip() for v in request.GET.getlist("team") if str(v or "").strip()],
            "grade": [v.strip() for v in request.GET.getlist("grade") if str(v or "").strip()],
            "status": [v.strip() for v in request.GET.getlist("status") if str(v or "").strip()],
            "language": [v.strip() for v in request.GET.getlist("language") if str(v or "").strip()],
            "view_mode": request.GET.get("view_mode", "team").strip(),
            "visible_user_ids": self.get_visible_user_ids(request.user),
        }

        try:
            data = widget.get_data(filters, request.user)
            html = widget.render_html(data)
            return JsonResponse({"ok": True, "widget_key": widget_key, "html": html, "data": data})
        except Exception as exc:  # noqa: BLE001
            logger.exception("Dashboard widget failed: %s", widget_key)
            return JsonResponse(
                {"ok": False, "widget_key": widget_key, "error": f"Widget error: {exc}"},
                status=200,
            )


@method_decorator(staff_member_required, name="dispatch")
class DashboardLayoutView(View):
    def get(self, request):
        layout = DashboardLayout.objects.filter(user=request.user).first()
        if not layout:
            return JsonResponse({"ok": True, "layout_json": None, "widget_visibility": None})
        return JsonResponse({
            "ok": True,
            "layout_json": layout.layout_json,
            "widget_visibility": layout.widget_visibility,
        })

    def put(self, request):
        try:
            body = json.loads(request.body or "{}")
        except json.JSONDecodeError:
            return JsonResponse({"ok": False, "error": "Invalid JSON"}, status=400)

        layout_json = body.get("layout_json") or []
        visibility = body.get("widget_visibility") or {}
        if not isinstance(layout_json, list):
            return JsonResponse({"ok": False, "error": "layout_json must be a list"}, status=400)
        if not isinstance(visibility, dict):
            return JsonResponse({"ok": False, "error": "widget_visibility must be an object"}, status=400)

        for item in layout_json:
            if not isinstance(item, dict) or not item.get("id"):
                return JsonResponse({"ok": False, "error": "Invalid layout item"}, status=400)
            try:
                int(item.get("x", 0))
                int(item.get("y", 0))
                int(item.get("w", 1))
                int(item.get("h", 1))
            except (TypeError, ValueError):
                return JsonResponse({"ok": False, "error": "Layout values must be integers"}, status=400)

        DashboardLayout.objects.update_or_create(
            user=request.user,
            defaults={"layout_json": layout_json, "widget_visibility": visibility},
        )
        return JsonResponse({"ok": True})


@method_decorator(staff_member_required, name="dispatch")
class DashboardLayoutResetView(View):
    def post(self, request):
        DashboardLayout.objects.filter(user=request.user).delete()
        return JsonResponse({"ok": True, "layout": DEFAULT_DASHBOARD_LAYOUT})


@method_decorator(staff_member_required, name="dispatch")
class SavedDashboardFiltersView(View):
    def get(self, request):
        filters = SavedDashboardFilter.objects.filter(user=request.user).order_by("-created_at")
        result = []
        for f in filters:
            result.append({
                "id": f.id,
                "name": f.name,
                "filters": f.filters,
                "created_at": f.created_at.isoformat(),
            })
        return JsonResponse({"ok": True, "filters": result}, status=200)

    def post(self, request):
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({"ok": False, "error": "Invalid JSON payload"}, status=400)

        name = payload.get("name", "").strip()
        filters_dict = payload.get("filters", {})

        if not name:
            return JsonResponse({"ok": False, "error": "Filter name is required."}, status=400)
        if not isinstance(filters_dict, dict):
            return JsonResponse({"ok": False, "error": "filters must be an object/dict."}, status=400)

        obj = SavedDashboardFilter.objects.create(
            user=request.user,
            name=name[:255],
            filters=filters_dict,
        )

        return JsonResponse(
            {
                "ok": True,
                "filter": {
                    "id": obj.id,
                    "name": obj.name,
                    "filters": obj.filters,
                    "created_at": obj.created_at.isoformat(),
                },
            },
            status=201,
        )


@method_decorator(staff_member_required, name="dispatch")
class SavedDashboardFilterDeleteView(View):
    def post(self, request, filter_id):
        deleted, _ = SavedDashboardFilter.objects.filter(id=filter_id, user=request.user).delete()
        if not deleted:
            return JsonResponse({"ok": False, "error": "Filter not found."}, status=404)
        return JsonResponse({"ok": True}, status=200)

