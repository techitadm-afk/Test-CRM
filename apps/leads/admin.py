import json
import csv
import io
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode, urlparse, parse_qsl

from django import forms
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.conf import settings
from django.contrib.admin.views.main import ChangeList
from django.core.exceptions import ObjectDoesNotExist
from django.db import models, transaction
from django.db.models import Q
from django.db.utils import OperationalError, ProgrammingError
from django.http import HttpResponse, JsonResponse, QueryDict, StreamingHttpResponse
from django.urls import path, reverse

from apps.utils.filters import parse_multi_values, apply_multi_value_filter, get_filter_op
from apps.utils.formatting import format_call_time_diff
from django.utils.html import format_html, format_html_join
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.dateparse import parse_datetime
from unfold.admin import ModelAdmin, TabularInline
from unfold.contrib.filters.admin import AutocompleteSelectFilter, RangeDateTimeFilter, RangeNumericFilter, FieldTextFilter
from unfold.widgets import UnfoldAdminPasswordToggleWidget

from apps.integrations.models import WebhookEvent
from apps.main.admin_mixins import UserColumnPreferenceMixin
from apps.main.models import AgentLanguage, AgentProfile, AgentSource, Team
from apps.main.services.permissions import is_other_role
from apps.notifications.models import Notification
from apps.notifications.services.notification_service import create_lead_call_notification
from apps.utils.realtime import notify_group
from apps.utils.calling import CallingProviderError, PROVIDER_TIMEOUT_MESSAGE
from import_export import resources, fields as ie_fields
from .constants import LeadActivityType, LeadStatus
from .models import (
    AssignmentRule,
    BulkLeadAction,
    BulkLeadActionItem,
    CommentRole,
    CustomerLogin,
    CustomerLoginLead,
    DEFAULT_LIST_DISPLAY,
    FailedFTD,
    FailedFTDLead,
    Lead,
    LeadActivity,
    LeadAssignment,
    LeadCall,
    LeadCallAuditRead,
    LeadCallComment,
    LeadCallWebhook,
    LeadColumnPermission,
    LeadListPreference,
    LeadReminder,
    SavedLeadFilter,
    get_allowed_columns_for_user,
)
from .services.auto_assignment import attempt_auto_assignment
from .services.notification_assignment import clear_agent_lead_workload, reset_leads_to_pool, preview_bulk_reset_to_pool
from .services.assignment_consistency import resolve_rule_for_lead_and_agent as _resolve_rule_for_lead_and_agent
from .services.lead_reminders import complete_active_reminders_for_user, create_lead_reminder, delete_future_reminder, list_lead_reminders
from .services.calling import can_user_place_call_for_lead, place_call_for_lead
from .services.assignment import bulk_assign_leads_to_agent, preview_bulk_assign_to_agent
from .tasks import assign_lead_task, should_enqueue_assignment_async

User = get_user_model()

MOBILE_INPUT_ATTRS = {
    "autocomplete": "new-password",
    "inputmode": "numeric",
    "pattern": r"\d{10}",
    "maxlength": "10",
    "minlength": "10",
    "placeholder": "Enter 10-digit mobile number",
    "oninput": "this.value=this.value.replace(/\\D/g,'').slice(0,10);",
}

CALL_TOAST_DEFAULTS = {
    "position": "bottom-right",
    "delay_ms": 5000,
    "max_stack": 5,
}

CALL_TOAST_POSITIONS = {"bottom-right", "bottom-left", "top-right", "top-left"}

DYNAMIC_TEXT_FIELDS = {
    "name": "name",
    "ark_account_id": "ark_account_id",
    "latest_remark": "_latest_call_remark",
}

DYNAMIC_NUMBER_FIELDS = {
    "id": "id",
    "ftd_amount": "ftd_amount",
    "_call_attempts": "_call_attempts",
}

DYNAMIC_DATE_FIELDS = {
    "account_open_date": {"lookup": "account_open_date__date", "null_lookup": "account_open_date"},
    "created_at": {"lookup": "created_at__date", "null_lookup": "created_at"},
    "ftd_date": {"lookup": "ftd_date__date", "null_lookup": "ftd_date"},
    "assignment_date": {"lookup": "_active_assignment_assigned_at__date", "null_lookup": "_active_assignment_assigned_at"},
    "last_called_at": {"lookup": "_last_called_at__date", "null_lookup": "_last_called_at"},
}

DYNAMIC_SELECT_FIELDS = {
    "source": "source_id",
    "language": "language_id",
    "status": "status",
    "assigned_to": "assigned_to_id",
    "is_assignable": "is_assignable",
    "assignment_rule": "_active_rule_id",
    "team_leader": "assigned_to__agent_profile__team__team_leaders__id",
    "previous_agent": "_previous_agent_id",
    "team": "assigned_team_id",
}

DYNAMIC_FILTER_FIELDS = set(DYNAMIC_TEXT_FIELDS) | set(DYNAMIC_NUMBER_FIELDS) | set(DYNAMIC_DATE_FIELDS) | set(
    DYNAMIC_SELECT_FIELDS
)

AGENT_DYNAMIC_FILTER_FIELDS = DYNAMIC_FILTER_FIELDS - {"assigned_to", "is_assignable", "assignment_rule", "team_leader", "previous_agent", "team"}

COLUMN_TO_FILTER_FIELD_MAP = {
    "lead_id_display": "id",
    "name": "name",
    "account_id_display": "ark_account_id",
    "source": "source",
    "language": "language",
    "assignment_date_display": "assignment_date",
    "creation_date_display": "created_at",
    "status": "status",
    "ftd_amount_display": "ftd_amount",
    "ftd_date_display": "ftd_date",
    "call_attempts_display": "_call_attempts",
    "last_called_at_display": "last_called_at",
    "latest_remark_display": "latest_remark",
    "account_open_date_display": "account_open_date",
    "lead_assigned_to_display": "assigned_to",
    "team_display": "team",
    "active_assignment_rule_display": "assignment_rule",
    "is_assignable_display": "is_assignable",
    "team_leader_display": "team_leader",
    "previous_agent_display": "previous_agent",
}

DYNAMIC_LEGACY_KEYS = {
    "lead_assigned_to",
    "created_from",
    "created_to",
}

DYNAMIC_ROW_KEYS = {
    "df_field",
    "df_op",
    "df_value",
    "df_value2",
}


def _bool_param(value) -> bool | None:
    normalized = str(value or "").strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return None


def _split_pair(value: str) -> tuple[str, str] | None:
    raw = str(value or "").strip()
    if "," not in raw:
        return None
    first, second = raw.split(",", 1)
    first = first.strip()
    second = second.strip()
    if not first or not second:
        return None
    return first, second


def _parse_int_value(value: str):
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _parse_decimal_value(value: str):
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return Decimal(raw)
    except (InvalidOperation, TypeError, ValueError):
        return None


def _date_preset_bounds(preset: str) -> tuple[date, date] | None:
    today = timezone.localdate()
    this_week_start = today - timedelta(days=today.weekday())
    this_month_start = today.replace(day=1)
    this_year_start = today.replace(month=1, day=1)

    if preset == "today":
        return today, today
    if preset == "yesterday":
        day = today - timedelta(days=1)
        return day, day
    if preset == "this_week":
        return this_week_start, today
    if preset == "this_month":
        return this_month_start, today
    if preset == "previous_week":
        end = this_week_start - timedelta(days=1)
        start = end - timedelta(days=6)
        return start, end
    if preset == "previous_month":
        prev_month_end = this_month_start - timedelta(days=1)
        prev_month_start = prev_month_end.replace(day=1)
        return prev_month_start, prev_month_end
    if preset == "this_year":
        return this_year_start, today
    return None


def _getlist(params, key: str) -> list[str]:
    if hasattr(params, "getlist"):
        return [str(value or "") for value in params.getlist(key)]
    value = params.get(key) if hasattr(params, "get") else None
    if value is None:
        return []
    return [str(value or "")]


def _get_dynamic_filter_rows(params) -> list[dict[str, str]]:
    indexed_rows: dict[int, dict[str, str]] = {}
    if hasattr(params, "lists"):
        for key, values in params.lists():
            cleaned = str(key or "").strip()
            if "_" not in cleaned:
                continue
            base_key, index_str = cleaned.rsplit("_", 1)
            if base_key not in DYNAMIC_ROW_KEYS or not index_str.isdigit():
                continue
            index = int(index_str)
            row = indexed_rows.setdefault(index, {})
            if base_key == "df_value":
                row[base_key] = [str(value or "").strip() for value in values]
            else:
                row[base_key] = str(values[-1] if values else "")

    if indexed_rows:
        rows: list[dict[str, str]] = []
        for index in sorted(indexed_rows):
            row_data = indexed_rows[index]
            raw_values = row_data.get("df_value")
            values = raw_values if isinstance(raw_values, list) else [str(raw_values or "").strip()]
            field = str(row_data.get("df_field") or "").strip()
            op = str(row_data.get("df_op") or "").strip()
            value2 = str(row_data.get("df_value2") or "")
            rows.append(
                {
                    "field": field,
                    "op": op,
                    "value": ",".join([v for v in values if v]) if field and op in {"exact", "ne"} else (next((v for v in values if v), "") if values else ""),
                    "value2": value2,
                }
            )
        return rows

    row_fields = _getlist(params, "df_field")
    row_ops = _getlist(params, "df_op")
    row_values = _getlist(params, "df_value")
    row_values2 = _getlist(params, "df_value2")
    row_count = max(len(row_fields), len(row_ops), len(row_values), len(row_values2))
    rows = []
    for index in range(row_count):
        rows.append(
            {
                "field": str(row_fields[index] if index < len(row_fields) else "").strip(),
                "op": str(row_ops[index] if index < len(row_ops) else "").strip(),
                "value": str(row_values[index] if index < len(row_values) else ""),
                "value2": str(row_values2[index] if index < len(row_values2) else ""),
            }
        )
    return rows


def _apply_dynamic_filter_row(queryset, *, field: str, op: str, value: str, value2: str):
    ui_field = str(field or "").strip()
    operator = str(op or "").strip()
    raw_value = str(value or "").strip()
    raw_value2 = str(value2 or "").strip()
    if not ui_field:
        return queryset

    if ui_field in DYNAMIC_TEXT_FIELDS:
        orm_field = DYNAMIC_TEXT_FIELDS[ui_field]
        if operator == "exact" and raw_value:
            return queryset.filter(**{orm_field: raw_value})
        if operator == "icontains" and raw_value:
            return queryset.filter(**{f"{orm_field}__icontains": raw_value})
        if operator == "not_icontains" and raw_value:
            return queryset.exclude(**{f"{orm_field}__icontains": raw_value})
        if operator == "is_empty":
            return queryset.filter(models.Q(**{f"{orm_field}__isnull": True}) | models.Q(**{orm_field: ""}))
        if operator == "is_not_empty":
            return queryset.filter(**{f"{orm_field}__isnull": False}).exclude(**{orm_field: ""})
        return queryset

    if ui_field in DYNAMIC_NUMBER_FIELDS:
        orm_field = DYNAMIC_NUMBER_FIELDS[ui_field]
        parser = _parse_decimal_value if ui_field == "ftd_amount" else _parse_int_value
        if operator == "exact":
            parsed = parser(raw_value)
            if parsed is not None:
                return queryset.filter(**{orm_field: parsed})
        elif operator == "ne":
            parsed = parser(raw_value)
            if parsed is not None:
                return queryset.exclude(**{orm_field: parsed})
        elif operator in {"lt", "lte", "gt", "gte"}:
            parsed = parser(raw_value)
            if parsed is not None:
                return queryset.filter(**{f"{orm_field}__{operator}": parsed})
        elif operator in {"between", "not_between"}:
            first = parser(raw_value)
            second = parser(raw_value2)
            if first is not None and second is not None:
                lower, upper = min(first, second), max(first, second)
                q = models.Q(**{f"{orm_field}__gte": lower, f"{orm_field}__lte": upper})
                return queryset.exclude(q) if operator == "not_between" else queryset.filter(q)
        elif operator == "is_empty":
            return queryset.filter(**{f"{orm_field}__isnull": True})
        elif operator == "is_not_empty":
            return queryset.filter(**{f"{orm_field}__isnull": False})
        return queryset

    if ui_field in DYNAMIC_DATE_FIELDS:
        config = DYNAMIC_DATE_FIELDS[ui_field]
        lookup_field = config["lookup"]
        null_lookup = config["null_lookup"]
        if operator == "on":
            parsed = parse_date(raw_value)
            if parsed:
                return queryset.filter(**{lookup_field: parsed})
        elif operator == "before":
            parsed = parse_date(raw_value)
            if parsed:
                return queryset.filter(**{f"{lookup_field}__lt": parsed})
        elif operator == "between":
            first = parse_date(raw_value)
            second = parse_date(raw_value2)
            if first and second:
                lower, upper = min(first, second), max(first, second)
                return queryset.filter(**{f"{lookup_field}__gte": lower, f"{lookup_field}__lte": upper})
        elif operator in {
            "today",
            "yesterday",
            "this_week",
            "this_month",
            "previous_week",
            "previous_month",
            "this_year",
        }:
            bounds = _date_preset_bounds(operator)
            if bounds:
                start, end = bounds
                return queryset.filter(**{f"{lookup_field}__gte": start, f"{lookup_field}__lte": end})
        elif operator == "is_empty":
            return queryset.filter(**{f"{null_lookup}__isnull": True})
        elif operator == "is_not_empty":
            return queryset.filter(**{f"{null_lookup}__isnull": False})
        return queryset

    if ui_field in DYNAMIC_SELECT_FIELDS:
        orm_field = DYNAMIC_SELECT_FIELDS[ui_field]
        if operator in {"exact", "ne"} and raw_value and "," in raw_value:
            raw_values = [v.strip() for v in raw_value.split(",") if v.strip()]
            if ui_field in {"source", "language", "assigned_to", "previous_agent", "team"}:
                parsed_ids = []
                for entry in raw_values:
                    parsed = _parse_int_value(entry)
                    if parsed is not None:
                        parsed_ids.append(parsed)
                if not parsed_ids:
                    return queryset
                q = models.Q(**{f"{orm_field}__in": parsed_ids})
                return queryset.exclude(q) if operator == "ne" else queryset.filter(q)
            q = models.Q(**{f"{orm_field}__in": raw_values})
            return queryset.exclude(q) if operator == "ne" else queryset.filter(q)
        parsed = raw_value
        if ui_field in {"source", "language", "assigned_to", "previous_agent", "team"}:
            parsed_id = _parse_int_value(raw_value)
            parsed = parsed_id if parsed_id is not None else ""
        if operator == "exact" and parsed not in ("", None):
            return queryset.filter(**{orm_field: parsed})
        if operator == "ne" and parsed not in ("", None):
            return queryset.exclude(**{orm_field: parsed})
        if operator == "is_empty":
            return queryset.filter(**{f"{orm_field}__isnull": True})
        if operator == "is_not_empty":
            return queryset.filter(**{f"{orm_field}__isnull": False})
        return queryset

    return queryset


def apply_dynamic_filters(queryset, params):
    for row in _get_dynamic_filter_rows(params):
        queryset = _apply_dynamic_filter_row(
            queryset,
            field=row["field"],
            op=row["op"],
            value=row["value"],
            value2=row["value2"],
        )

    include_q = models.Q()
    exclude_q = models.Q()

    for ui_field, orm_field in DYNAMIC_TEXT_FIELDS.items():
        exact_value = str(params.get(ui_field) or params.get(f"{ui_field}__exact") or "").strip()
        if exact_value:
            include_q &= models.Q(**{orm_field: exact_value})

        contains_value = str(params.get(f"{ui_field}__icontains") or "").strip()
        if contains_value:
            include_q &= models.Q(**{f"{orm_field}__icontains": contains_value})

        not_contains_value = str(params.get(f"{ui_field}__not_icontains") or "").strip()
        if not_contains_value:
            exclude_q |= models.Q(**{f"{orm_field}__icontains": not_contains_value})

        isnull_value = _bool_param(params.get(f"{ui_field}__isnull"))
        if isnull_value is True:
            include_q &= models.Q(**{f"{orm_field}__isnull": True}) | models.Q(**{orm_field: ""})
        elif isnull_value is False:
            include_q &= models.Q(**{f"{orm_field}__isnull": False})
            exclude_q |= models.Q(**{orm_field: ""})

    for ui_field, orm_field in DYNAMIC_NUMBER_FIELDS.items():
        parser = _parse_decimal_value if ui_field == "ftd_amount" else _parse_int_value

        for op in ("", "exact", "lt", "lte", "gt", "gte"):
            key = ui_field if op == "" else f"{ui_field}__{op}"
            parsed = parser(params.get(key))
            if parsed is None:
                continue
            if op in ("", "exact"):
                include_q &= models.Q(**{orm_field: parsed})
            else:
                include_q &= models.Q(**{f"{orm_field}__{op}": parsed})

        not_equal = parser(params.get(f"{ui_field}__ne"))
        if not_equal is not None:
            exclude_q |= models.Q(**{orm_field: not_equal})

        between_pair = _split_pair(params.get(f"{ui_field}__between"))
        if between_pair:
            lower = parser(between_pair[0])
            upper = parser(between_pair[1])
            if lower is not None and upper is not None:
                include_q &= models.Q(**{f"{orm_field}__gte": min(lower, upper)})
                include_q &= models.Q(**{f"{orm_field}__lte": max(lower, upper)})

        not_between_pair = _split_pair(params.get(f"{ui_field}__not_between"))
        if not_between_pair:
            lower = parser(not_between_pair[0])
            upper = parser(not_between_pair[1])
            if lower is not None and upper is not None:
                lower, upper = min(lower, upper), max(lower, upper)
                exclude_q |= models.Q(**{f"{orm_field}__gte": lower, f"{orm_field}__lte": upper})

        isnull_value = _bool_param(params.get(f"{ui_field}__isnull"))
        if isnull_value is not None:
            include_q &= models.Q(**{f"{orm_field}__isnull": isnull_value})

    for ui_field, config in DYNAMIC_DATE_FIELDS.items():
        lookup_field = config["lookup"]
        null_lookup = config["null_lookup"]

        exact_date = parse_date(str(params.get(ui_field) or params.get(f"{ui_field}__exact") or "").strip())
        if exact_date:
            include_q &= models.Q(**{lookup_field: exact_date})

        before_date = parse_date(str(params.get(f"{ui_field}__before") or "").strip())
        if before_date:
            include_q &= models.Q(**{f"{lookup_field}__lt": before_date})

        range_pair = _split_pair(params.get(f"{ui_field}__range") or params.get(f"{ui_field}__between"))
        if range_pair:
            start = parse_date(range_pair[0])
            end = parse_date(range_pair[1])
            if start and end:
                start, end = min(start, end), max(start, end)
                include_q &= models.Q(**{f"{lookup_field}__gte": start})
                include_q &= models.Q(**{f"{lookup_field}__lte": end})

        for preset in (
            "today",
            "yesterday",
            "this_week",
            "this_month",
            "previous_week",
            "previous_month",
            "this_year",
        ):
            if _bool_param(params.get(f"{ui_field}__{preset}")) is not True:
                continue
            bounds = _date_preset_bounds(preset)
            if not bounds:
                continue
            start, end = bounds
            include_q &= models.Q(**{f"{lookup_field}__gte": start})
            include_q &= models.Q(**{f"{lookup_field}__lte": end})
            break

        isnull_value = _bool_param(params.get(f"{ui_field}__isnull"))
        if isnull_value is not None:
            include_q &= models.Q(**{f"{null_lookup}__isnull": isnull_value})

    for ui_field, orm_field in DYNAMIC_SELECT_FIELDS.items():
        # Multi-value filter support: check for multiple values with AND/OR
        values = parse_multi_values(params, ui_field)
        if len(values) > 1:
            # Multiple values selected - use multi-value filter
            op = get_filter_op(params, ui_field, default="or")
            queryset = apply_multi_value_filter(queryset, orm_field, values, op)
        else:
            # Single value (original logic)
            raw_value = str(params.get(ui_field) or "").strip()
            if raw_value:
                if ui_field in {"source", "language", "assigned_to", "previous_agent", "team"}:
                    parsed_id = _parse_int_value(raw_value)
                    if parsed_id is not None:
                        include_q &= models.Q(**{orm_field: parsed_id})
                elif ui_field == "status":
                    include_q &= models.Q(**{orm_field: raw_value})

            raw_not_value = str(params.get(f"{ui_field}__ne") or "").strip()
            if raw_not_value:
                if ui_field in {"source", "language", "assigned_to", "previous_agent", "team"}:
                    parsed_not_id = _parse_int_value(raw_not_value)
                    if parsed_not_id is not None:
                        exclude_q |= models.Q(**{orm_field: parsed_not_id})
                elif ui_field == "status":
                    exclude_q |= models.Q(**{orm_field: raw_not_value})

            isnull_value = _bool_param(params.get(f"{ui_field}__isnull"))
            if isnull_value is not None:
                include_q &= models.Q(**{f"{orm_field}__isnull": isnull_value})

    owner_param = str(params.get("lead_assigned_to") or "").strip()
    if owner_param == "__unassigned__":
        include_q &= models.Q(assigned_to_id__isnull=True)
    elif owner_param.isdigit():
        include_q &= models.Q(assigned_to_id=int(owner_param))

    created_from = parse_date(str(params.get("created_from") or "").strip())
    if created_from:
        include_q &= models.Q(created_at__date__gte=created_from)
    created_to = parse_date(str(params.get("created_to") or "").strip())
    if created_to:
        include_q &= models.Q(created_at__date__lte=created_to)

    if include_q.children:
        queryset = queryset.filter(include_q)
    if exclude_q.children:
        queryset = queryset.exclude(exclude_q)
    return queryset


def _agents_for_team_queryset(team_id):
    queryset = User.objects.filter(
        groups__name="Agent",
        agent_profile__isnull=False,
    )
    if team_id:
        queryset = queryset.filter(agent_profile__team_id=team_id)
    return queryset.distinct().order_by("name", "id")


def _all_agents_queryset():
    return (
        User.objects.filter(
            groups__name="Agent",
            agent_profile__isnull=False,
            agent_profile__is_online=True,
        )
        .select_related("agent_profile", "agent_profile__team")
        .prefetch_related("agent_profile__languages")
        .distinct()
        .order_by("name", "id")
    )


def _agent_option_label(user: User) -> str:
    profile = getattr(user, "agent_profile", None)
    if not profile:
        return user.name or user.email or str(user.id)
    grade = profile.grade.code if profile.grade_id else "-"
    team_name = profile.team.name if (profile.team_id and profile.team) else "-"
    languages = ", ".join(profile.languages.values_list("name", flat=True).order_by("name")) or "-"
    return f"{user.name or user.email or user.id} | {grade} | {team_name} | {languages}"


def _agent_option_payload(queryset):
    return [
        {
            "id": user.id,
            "label": _agent_option_label(user),
        }
        for user in queryset
    ]


def _extract_lead_id(search_term: str) -> int | None:
    raw = (search_term or "").strip()
    if not raw:
        return None

    upper = raw.upper()
    if upper.startswith("LEAD-"):
        suffix = raw[5:].strip()
        if suffix.isdigit():
            return int(suffix)
        return None

    if raw.isdigit():
        return int(raw)
    return None


def _safe_unix_timestamp(value):
    try:
        if value in (None, ""):
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


class DatePeriodFilter(admin.SimpleListFilter):
    """Reusable period filter for date/datetime fields. Subclasses set field_name and title."""
    field_name = None
    title = "period"
    parameter_name = "period"

    def lookups(self, request, model_admin):
        return (
            ("today", "Today"),
            ("yesterday", "Yesterday"),
            ("this_week", "This Week"),
            ("this_month", "This Month"),
        )

    def queryset(self, request, queryset):
        now = timezone.now()
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

        if self.value() == "today":
            return queryset.filter(**{f"{self.field_name}__gte": today_start})
        if self.value() == "yesterday":
            return queryset.filter(
                **{f"{self.field_name}__gte": today_start - timedelta(days=1)},
                **{f"{self.field_name}__lt": today_start},
            )
        if self.value() == "this_week":
            return queryset.filter(**{f"{self.field_name}__gte": today_start - timedelta(days=today_start.weekday())})
        if self.value() == "this_month":
            return queryset.filter(**{f"{self.field_name}__gte": today_start.replace(day=1)})
        return queryset


class PlacedAtPeriodFilter(DatePeriodFilter):
    field_name = "placed_at"
    title = "placed at period"
    parameter_name = "placed_at"


class RemindAtPeriodFilter(DatePeriodFilter):
    field_name = "remind_at"
    title = "remind at period"
    parameter_name = "remind_at"


class AssignedAtPeriodFilter(DatePeriodFilter):
    field_name = "assigned_at"
    title = "assignment period"
    parameter_name = "assigned_at"


class LeadAdminForm(forms.ModelForm):
    class Meta:
        model = Lead
        exclude = ("mobile", "email")

    class Media:
        js = ("leads/admin/lead_agent_filter.js",)

    def __init__(self, *args, **kwargs):
        request = kwargs.pop("request", None)
        super().__init__(*args, **kwargs)
        mobile_field = self.fields.get("mobile")
        if mobile_field:
            mobile_field.widget = UnfoldAdminPasswordToggleWidget(
                attrs=MOBILE_INPUT_ATTRS,
                render_value=False,
            )
            mobile_field.help_text = "Mobile is stored privately and hidden in list views."
            if self.instance and self.instance.pk:
                mobile_field.required = False
                mobile_field.help_text = "Mobile is hidden. Leave blank to keep existing mobile."

        email_field = self.fields.get("email")
        if email_field:
            email_field.widget = UnfoldAdminPasswordToggleWidget(
                attrs={
                    "autocomplete": "off",
                    "inputmode": "email",
                    "placeholder": "Enter email (optional)",
                },
                render_value=False,
            )
            email_field.required = False
            email_field.help_text = "Email is optional and hidden in form/list views."
            if self.instance and self.instance.pk:
                email_field.help_text = "Email is hidden. Leave blank to keep existing email."

        team_id = None
        raw_team = self.data.get("assigned_team") if self.data else None
        if raw_team:
            try:
                team_id = int(raw_team)
            except (TypeError, ValueError):
                team_id = None
        elif self.instance and self.instance.pk and self.instance.assigned_team_id:
            team_id = self.instance.assigned_team_id
        assigned_to_field = self.fields.get("assigned_to")
        if assigned_to_field:
            if (
                request
                and not request.user.is_superuser
                and not is_other_role(request.user)
                and not request.user.has_perm("leads.change_lead")
                and request.user.groups.filter(name="Agent").exists()
            ):
                assigned_to_field.queryset = _agents_for_team_queryset(team_id)
            else:
                assigned_to_field.queryset = _all_agents_queryset()
                assigned_to_field.widget.attrs["data-disable-team-filter"] = "1"
            assigned_to_field.label_from_instance = _agent_option_label

    def clean_mobile(self):
        value = self.cleaned_data.get("mobile")
        if value:
            return value
        if self.instance and self.instance.pk:
            return self.instance.mobile
        return value

    def clean_email(self):
        value = (self.cleaned_data.get("email") or "").strip()
        if value:
            return value
        if self.instance and self.instance.pk:
            return self.instance.email
        return ""

    def clean(self):
        cleaned_data = super().clean()
        assigned_team = cleaned_data.get("assigned_team")
        assigned_to = cleaned_data.get("assigned_to")
        if assigned_to:
            try:
                auto_team = assigned_to.agent_profile.team
            except ObjectDoesNotExist:
                auto_team = None
            cleaned_data["assigned_team"] = auto_team
            assigned_team = auto_team

        if assigned_to and assigned_team:
            try:
                team_id = assigned_to.agent_profile.team_id
            except ObjectDoesNotExist:
                team_id = None
            if team_id != assigned_team.id:
                self.add_error("assigned_to", "Selected agent must belong to the selected team.")
        if assigned_to and not assigned_to.groups.filter(name="Agent").exists():
            self.add_error("assigned_to", "Selected user must belong to auth group 'Agent'.")
        return cleaned_data


class LeadAssignmentAdminForm(forms.ModelForm):
    class Meta:
        model = LeadAssignment
        fields = "__all__"

    class Media:
        js = ("leads/admin/lead_assignment_agent_filter.js",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        team_id = None

        raw_lead = self.data.get("lead") if self.data else None
        if raw_lead:
            try:
                lead_obj = Lead.objects.select_related("assigned_team").filter(id=int(raw_lead)).first()
                team_id = lead_obj.assigned_team_id if lead_obj else None
            except (TypeError, ValueError):
                team_id = None
        elif self.instance and self.instance.pk and self.instance.lead_id:
            team_id = self.instance.lead.assigned_team_id

        self.fields["agent"].queryset = _agents_for_team_queryset(team_id)

    def clean(self):
        cleaned_data = super().clean()
        lead = cleaned_data.get("lead")
        agent = cleaned_data.get("agent")
        if lead and agent:
            if not lead.assigned_team_id:
                self.add_error("lead", "Selected lead has no assigned team.")
            else:
                try:
                    team_id = agent.agent_profile.team_id
                except ObjectDoesNotExist:
                    team_id = None
                if team_id != lead.assigned_team_id:
                    self.add_error("agent", "Selected agent must belong to the selected lead team.")
        return cleaned_data


class LeadCallAdminForm(forms.ModelForm):
    class Meta:
        model = LeadCall
        exclude = ("agent_number", "caller_id", "destination_number", "recording_url")


class AssignmentRuleAdminForm(forms.ModelForm):
    class Meta:
        model = AssignmentRule
        fields = "__all__"

    def clean(self):
        cleaned_data = super().clean()
        sources = cleaned_data.get("sources")
        if not (sources and sources.exists()):
            self.add_error("sources", "Select at least one source.")
        return cleaned_data


class LeadActivityInline(TabularInline):
    model = LeadActivity
    extra = 0
    can_delete = False
    readonly_fields = ("type", "metadata", "created_by", "created_at")
    fields = ("type", "metadata", "created_by", "created_at")
    ordering = ("-created_at",)

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


class LeadAssignmentInline(TabularInline):
    model = LeadAssignment
    extra = 0
    can_delete = False
    readonly_fields = ("agent", "assigned_at", "unassigned_at", "is_active", "visible_from")
    fields = ("agent", "assigned_at", "unassigned_at", "is_active", "visible_from")
    ordering = ("-assigned_at",)

    def has_add_permission(self, request, obj=None):
        return False


class LeadChangeList(ChangeList):
    NON_LOOKUP_PARAMS = {
        "per_page",
        "lead_assigned_to",
        "created_from",
        "created_to",
    }

    def get_filters_params(self, params=None):
        lookup_params = super().get_filters_params(params=params)
        for key in self.NON_LOOKUP_PARAMS:
            lookup_params.pop(key, None)
        is_dynamic_filter_param = getattr(self.model_admin, "_is_dynamic_filter_param", None)
        if callable(is_dynamic_filter_param):
            for key in list(lookup_params.keys()):
                if is_dynamic_filter_param(key):
                    lookup_params.pop(key, None)
        return lookup_params


class LeadExportResource(resources.ModelResource):
    """Export resource for Lead model using DEFAULT_LIST_DISPLAY columns."""

    lead_code = ie_fields.Field(column_name="Lead ID", readonly=True)
    name = ie_fields.Field(column_name="Name", readonly=True)
    ark_account_id = ie_fields.Field(column_name="Account ID", readonly=True)
    account_open_date = ie_fields.Field(column_name="Account Open Date", readonly=True)
    source = ie_fields.Field(column_name="Source", readonly=True)
    language = ie_fields.Field(column_name="Language", readonly=True)
    assigned_to = ie_fields.Field(column_name="Lead Assigned To", readonly=True)
    team = ie_fields.Field(column_name="Team", readonly=True)
    assignment_date = ie_fields.Field(column_name="Assignment Date", readonly=True)
    first_call_time_diff = ie_fields.Field(column_name="1st Call Time Diff", readonly=True)
    team_leader = ie_fields.Field(column_name="Team Leader", readonly=True)
    previous_agent = ie_fields.Field(column_name="Previous Agent", readonly=True)
    assignment_rule = ie_fields.Field(column_name="Assignment Rule", readonly=True)
    is_assignable = ie_fields.Field(column_name="Assignable", readonly=True)
    created_at = ie_fields.Field(column_name="Creation Date", readonly=True)
    status = ie_fields.Field(column_name="Status", readonly=True)
    ftd_amount = ie_fields.Field(column_name="FTD Amount", readonly=True)
    ftd_date = ie_fields.Field(column_name="FTD Date", readonly=True)
    call_attempts = ie_fields.Field(column_name="Call Attempts", readonly=True)
    last_called_at = ie_fields.Field(column_name="Last Called At", readonly=True)
    latest_remark = ie_fields.Field(column_name="Remark (Latest)", readonly=True)

    class Meta:
        model = Lead
        skip_unchanged = True
        use_bulk = False
        fields = (
            "lead_code", "name", "ark_account_id", "account_open_date",
            "source", "language", "assigned_to", "team", "assignment_date",
            "first_call_time_diff", "team_leader", "previous_agent", "assignment_rule", "is_assignable",
            "created_at", "status", "ftd_amount", "ftd_date", "call_attempts",
            "last_called_at", "latest_remark",
        )

    def dehydrate_lead_code(self, lead):
        return lead.lead_code

    def dehydrate_name(self, lead):
        return lead.name or "-"

    def dehydrate_ark_account_id(self, lead):
        return lead.ark_account_id or "-"

    def dehydrate_account_open_date(self, lead):
        if not lead.account_open_date:
            return "-"
        return timezone.localtime(lead.account_open_date).strftime("%Y-%m-%d %H:%M:%S")

    def dehydrate_source(self, lead):
        return str(lead.source) if lead.source_id else "-"

    def dehydrate_language(self, lead):
        return str(lead.language) if lead.language_id else "-"

    def dehydrate_assigned_to(self, lead):
        return str(lead.assigned_to) if lead.assigned_to_id else "-"

    def dehydrate_team(self, lead):
        if lead.assigned_team_id and lead.assigned_team:
            return lead.assigned_team.name
        try:
            if lead.assigned_to_id and lead.assigned_to.agent_profile.team:
                return lead.assigned_to.agent_profile.team.name
        except (AttributeError, TypeError):
            pass
        return "-"

    def dehydrate_team_leader(self, lead):
        if not lead.assigned_to_id:
            return "-"
        try:
            team = lead.assigned_to.agent_profile.team
            if not team:
                return "-"
            leaders = team.team_leaders.all()
            if not leaders:
                return "-"
            return ", ".join(str(leader) for leader in leaders)
        except (AttributeError, TypeError):
            return "-"

    def dehydrate_previous_agent(self, lead):
        name = getattr(lead, "_previous_agent_name", None)
        if name:
            return str(name)
        return "-"

    def dehydrate_assignment_rule(self, lead):
        rule_name = str(getattr(lead, "_active_rule_name", "") or "").strip()
        if rule_name:
            return rule_name
        rule_id = getattr(lead, "_active_rule_id", None)
        if rule_id:
            return f"Rule #{rule_id}"
        return "-"

    def dehydrate_is_assignable(self, lead):
        return "Yes" if lead.is_assignable else "No"

    def dehydrate_created_at(self, lead):
        return timezone.localtime(lead.created_at).strftime("%Y-%m-%d %H:%M:%S")

    def dehydrate_ftd_amount(self, lead):
        if lead.ftd_amount is None:
            return "-"
        return f"{lead.ftd_amount:.2f}"

    def dehydrate_ftd_date(self, lead):
        if not lead.ftd_date:
            return "-"
        return timezone.localtime(lead.ftd_date).strftime("%Y-%m-%d %I:%M %p")

    def dehydrate_call_attempts(self, lead):
        attempts = int(getattr(lead, "_call_attempts", 0) or 0)
        return str(attempts)

    def dehydrate_latest_remark(self, lead):
        remark = str(getattr(lead, "_latest_call_remark", "") or "").strip()
        return remark or "-"

    def dehydrate_assignment_date(self, lead):
        assigned_at = getattr(lead, "_active_assignment_assigned_at", None)
        if not assigned_at:
            return "-"
        return timezone.localtime(assigned_at).strftime("%Y-%m-%d %H:%M:%S")

    def dehydrate_first_call_time_diff(self, lead):
        assigned_at = getattr(lead, "_active_assignment_assigned_at", None)
        first_call = getattr(lead, "_first_connected_call_at", None)
        return format_call_time_diff(assigned_at, first_call)

    def dehydrate_last_called_at(self, lead):
        last_call = getattr(lead, "_last_called_at", None)
        if not last_call:
            return "-"
        return timezone.localtime(last_call).strftime("%Y-%m-%d %H:%M:%S")


@admin.register(Lead)
class LeadAdmin(ModelAdmin):
    ALWAYS_VISIBLE_COLUMNS = ("active_assignment_rule_display", "is_assignable_display")
    DEFAULT_LIST_DISPLAY = DEFAULT_LIST_DISPLAY

    form = LeadAdminForm
    readonly_fields = (
        "lead_reference",
        "call_history_table",
        "reminder_history_table",
        "webhook_events_link",
        "webhook_events_table",
    )
    exclude = ("mobile", "email")
    list_before_template = "admin/leads/lead/changelist_controls.html"
    change_list_template = "admin/leads/lead/change_list.html"
    list_horizontal_scrollbar_top = True
    list_per_page = 20
    PER_PAGE_OPTIONS = (10, 20, 50, 100)

    class Media:
        css = {
            "all": (
                "utils/admin_toast.css",
                "leads/admin/lead_call_action.css",
                "leads/admin/lead_list_columns.css",
                "leads/admin/lead_reminders.css",
                "leads/admin/lead_msg_action.css",
            )
        }
        js = (
            "utils/admin_toast.js",
            "leads/admin/lead_call_action.js",
            "leads/admin/lead_list_columns.js",
            "leads/admin/lead_reminders.js",
            "leads/admin/lead_msg_action.js",
        )


    list_display = DEFAULT_LIST_DISPLAY
    list_filter = ()
    search_fields = (
        "=id",
        "name",
        "ark_account_id",
        "source__name",
        "language__name",
        "assigned_to__email",
        "assigned_to__name",
    )

    AGENT_SEARCH_FIELDS = (
        "=id",
        "name",
        "ark_account_id",
        "source__name",
        "language__name",
    )
    autocomplete_fields = ("assigned_to", "assigned_team", "source", "language")
    inlines = (LeadAssignmentInline, LeadActivityInline)

    MANAGER_GROUP_NAMES = ("Manager", "Manager Group")
    TEAM_LEADER_GROUP_NAMES = ("Team Leader", "Team Leader Group")
    AGENT_GROUP_NAMES = ("Agent", "Agent Group")
    MIN_COLUMN_WIDTH_PX = 80
    MAX_COLUMN_WIDTH_PX = 800

    def _column_label_for_key(self, key: str) -> str:
        attr = getattr(self, key, None)
        description = getattr(attr, "short_description", None)
        if description:
            return str(description)
        try:
            field = self.model._meta.get_field(key)
            return str(field.verbose_name).replace("_", " ").title()
        except Exception:
            return key.replace("_", " ").title()

    def _column_options_for_request(self, request) -> list[dict[str, str]]:
        allowed = get_allowed_columns_for_user(request.user)
        return [
            {
                "key": key,
                "label": self._column_label_for_key(key),
            }
            for key in allowed
        ]

    def _column_options(self) -> list[dict[str, str]]:
        return [
            {
                "key": key,
                "label": self._column_label_for_key(key),
            }
            for key in self.DEFAULT_LIST_DISPLAY
        ]

    def _sanitize_column_preference(self, values) -> list[str]:
        allowed = set(self.DEFAULT_LIST_DISPLAY)
        selected: list[str] = []
        seen: set[str] = set()
        for raw in values or []:
            key = str(raw or "").strip()
            if not key or key in seen or key not in allowed:
                continue
            selected.append(key)
            seen.add(key)
        return selected

    def _sanitize_column_widths(self, values) -> dict[str, int]:
        if not isinstance(values, dict):
            return {}
        allowed = set(self.DEFAULT_LIST_DISPLAY)
        sanitized: dict[str, int] = {}
        for raw_key, raw_width in values.items():
            key = str(raw_key or "").strip()
            if key not in allowed:
                continue
            try:
                width = int(raw_width)
            except (TypeError, ValueError):
                continue
            width = max(self.MIN_COLUMN_WIDTH_PX, min(self.MAX_COLUMN_WIDTH_PX, width))
            sanitized[key] = width
        return sanitized

    def _user_selected_columns(self, request) -> list[str] | None:
        if not request.user.is_authenticated:
            return None
        try:
            raw = (
                LeadListPreference.objects.filter(user_id=request.user.id)
                .values_list("columns", flat=True)
                .first()
            )
        except (ProgrammingError, OperationalError):
            # Allows changelist to load before migrations are applied.
            return None
        if not isinstance(raw, list):
            return None
        selected = self._sanitize_column_preference(raw)
        if not selected:
            return None
        allowed = get_allowed_columns_for_user(request.user)
        selected = [col for col in selected if col in allowed]
        if not selected:
            return None
        return selected

    def _user_column_widths(self, request) -> dict[str, int]:
        if not request.user.is_authenticated:
            return {}
        try:
            raw = (
                LeadListPreference.objects.filter(user_id=request.user.id)
                .values_list("column_widths", flat=True)
                .first()
            )
        except (ProgrammingError, OperationalError):
            return {}
        return self._sanitize_column_widths(raw)

    def get_list_display(self, request):
        allowed = get_allowed_columns_for_user(request.user)
        selected = self._user_selected_columns(request)
        if not selected:
            return tuple(allowed)
        merged = list(selected)
        for required_col in self.ALWAYS_VISIBLE_COLUMNS:
            if required_col in allowed and required_col not in merged:
                insert_after = "lead_assigned_to_display"
                if insert_after in merged:
                    merged.insert(merged.index(insert_after) + 1, required_col)
                else:
                    merged.append(required_col)
        return tuple(merged)

    def _is_group_member(self, request, group_names: list[str] | tuple[str, ...]) -> bool:
        return request.user.groups.filter(name__in=group_names).exists()

    def _is_agent(self, request) -> bool:
        return self._is_group_member(request, self.AGENT_GROUP_NAMES)

    def _is_manager_or_team_leader(self, request) -> bool:
        return self._is_group_member(
            request,
            (*self.MANAGER_GROUP_NAMES, *self.TEAM_LEADER_GROUP_NAMES),
        )

    def _is_manager(self, request) -> bool:
        return self._is_group_member(request, self.MANAGER_GROUP_NAMES)

    def _is_team_leader(self, request) -> bool:
        return self._is_group_member(request, self.TEAM_LEADER_GROUP_NAMES)

    def _is_other_role(self, request) -> bool:
        user = getattr(request, "user", None)
        return is_other_role(user)

    def _is_pure_agent(self, request) -> bool:
        user = getattr(request, "user", None)
        if user is None or not getattr(user, "is_authenticated", False):
            return False
        if getattr(user, "is_superuser", False):
            return False
        if self._is_other_role(request):
            return False
        if self._is_manager(request) or self._is_team_leader(request):
            return False
        return self._is_agent(request)

    def _scope_history_for_viewer(
        self,
        qs,
        request,
        *,
        agent_field: str = "agent",
        creator_field: str = "created_by",
        viewer=None,
    ):
        """Restrict a lead-history queryset to the viewer's own rows for pure agents.

        Pass ``request=None`` to skip scoping. Pass ``viewer=`` (an annotation object
        with ``_viewer_is_pure_agent`` and ``_viewer_id``) to apply the pure-agent
        filter from pre-computed flags — used by admin list-display cells that have
        no request. Pure agents see only rows where they were the actor; everyone
        else sees the full history.
        """
        if request is not None:
            if not self._is_pure_agent(request):
                return qs
            user_id = getattr(request.user, "id", None)
        elif viewer is not None:
            if not bool(getattr(viewer, "_viewer_is_pure_agent", False)):
                return qs
            user_id = getattr(viewer, "_viewer_id", None)
        else:
            return qs
        if not user_id:
            return qs.none()
        return qs.filter(
            Q(**{f"{agent_field}_id": user_id})
            | Q(**{f"{creator_field}_id": user_id})
        )

    def _is_backend_read(self, request) -> bool:
        return self._is_other_role(request)

    def _is_backend_write(self, request) -> bool:
        return self._is_other_role(request) and request.user.has_perm("leads.change_lead")

    def _get_max_reminder_dt(self, lead: Lead, actor) -> str | None:
        """Returns ISO datetime string of max reminder time, or None if window expired."""
        from apps.leads.services.lead_reminders import _get_allowed_reminder_days
        allowed_days, _ = _get_allowed_reminder_days(lead=lead, actor=actor)
        if allowed_days <= 0:
            return None
        from django.utils import timezone
        from datetime import timedelta
        max_dt = timezone.now() + timedelta(days=allowed_days)
        return max_dt.isoformat()

    def _is_dynamic_filter_param(self, key: str) -> bool:
        cleaned = str(key or "").strip()
        if not cleaned:
            return False
        if cleaned in DYNAMIC_ROW_KEYS:
            return True
        if "_" in cleaned:
            base_key, index_str = cleaned.rsplit("_", 1)
            if base_key in DYNAMIC_ROW_KEYS and index_str.isdigit():
                return True
        if cleaned in DYNAMIC_LEGACY_KEYS:
            return True
        for field in DYNAMIC_FILTER_FIELDS:
            if cleaned == field or cleaned.startswith(f"{field}__"):
                return True
        return False

    def _allowed_filter_fields_for_request(self, request):
        allowed_cols = get_allowed_columns_for_user(request.user)

        allowed_filter_fields = {
            COLUMN_TO_FILTER_FIELD_MAP[col]
            for col in allowed_cols
            if col in COLUMN_TO_FILTER_FIELD_MAP
        }
        if self._is_agent(request) and not (self._is_team_leader(request) or self._is_manager(request)):
            allowed_filter_fields &= AGENT_DYNAMIC_FILTER_FIELDS
        return allowed_filter_fields

    def _dynamic_filter_options_payload(self, request):
        return {
            "source": [
                {"value": str(option.id), "label": option.name}
                for option in self._get_filter_source_options_queryset(request)
            ],
            "language": [
                {"value": str(option.id), "label": option.name}
                for option in self._get_filter_language_options_queryset(request)
            ],
            "status": [
                {"value": str(value), "label": str(label)}
                for value, label in self._get_filter_status_options(request)
            ],
            "assigned_to": [
                {"value": str(owner.id), "label": str(owner.name or owner.email or owner.id)}
                for owner in self._get_lead_assigned_to_options_queryset(request)
            ],
            "previous_agent": [
                {"value": str(owner.id), "label": str(owner.name or owner.email or owner.id)}
                for owner in self._get_lead_assigned_to_options_queryset(request)
            ],
            "is_assignable": [
                {"value": "1", "label": "Yes"},
                {"value": "0", "label": "No"},
            ],
            "assignment_rule": [
                {"value": str(option["id"]), "label": str(option["name"])}
                for option in self._get_filter_assignment_rule_options(request)
            ],
            "team_leader": list({
                "value": str(tl.id),
                "label": str(tl.name or tl.email or tl.id),
            } for tl in self._get_filter_team_leader_options_queryset(request)),
            "team": [
                {"value": str(option.id), "label": option.name}
                for option in self._get_filter_team_options_queryset(request)
            ],
        }

    def _dynamic_filter_initial_rows(self, request):
        allowed_fields = self._allowed_filter_fields_for_request(request)
        rows = []
        for row in _get_dynamic_filter_rows(request.GET):
            field = row["field"]
            if not field or field not in allowed_fields:
                continue
            rows.append(
                {
                    "field": field,
                    "op": row["op"],
                    "value": row["value"],
                    "value2": row["value2"],
                }
            )
        return rows

    def _lead_base_queryset_for_filter_options(self, request):
        base = Lead.objects.select_related("source", "language", "assigned_to", "assigned_team")
        return self._apply_role_scoped_visibility(request, base).distinct()

    def _get_filter_source_options_queryset(self, request):
        visible_source_ids = (
            self._lead_base_queryset_for_filter_options(request)
            .exclude(source_id__isnull=True)
            .values_list("source_id", flat=True)
            .distinct()
        )
        return AgentSource.objects.filter(id__in=visible_source_ids).order_by("name", "id")

    def _get_filter_language_options_queryset(self, request):
        visible_language_ids = (
            self._lead_base_queryset_for_filter_options(request)
            .exclude(language_id__isnull=True)
            .values_list("language_id", flat=True)
            .distinct()
        )
        return AgentLanguage.objects.filter(id__in=visible_language_ids).order_by("name", "id")

    def _get_filter_status_options(self, request) -> list[tuple[str, str]]:
        visible_statuses = set(
            self._lead_base_queryset_for_filter_options(request).values_list("status", flat=True).distinct()
        )
        options = [(value, label) for value, label in LeadStatus.choices if value in visible_statuses]
        if options:
            return options
        return list(LeadStatus.choices)

    def _get_filter_assignment_rule_options(self, request) -> list[dict[str, str]]:
        visible_lead_ids = self._lead_base_queryset_for_filter_options(request).values_list("id", flat=True)
        rule_ids = (
            LeadAssignment.objects.filter(
                lead_id__in=visible_lead_ids,
                is_active=True,
                rule_id__isnull=False,
            )
            .values_list("rule_id", flat=True)
            .distinct()
        )
        options: list[dict[str, str]] = []
        for rule in AssignmentRule.objects.filter(id__in=rule_ids).order_by("name", "id"):
            display_name = str(rule.name or "").strip() or f"Rule #{rule.id} ({rule.grade.code})"
            options.append({"id": int(rule.id), "name": display_name})
        return options

    def _get_filter_team_leader_options_queryset(self, request):
        """Return all team leaders for the Team Leader filter dropdown."""
        return User.objects.filter(
            groups__name__in=(*self.TEAM_LEADER_GROUP_NAMES,)
        ).distinct().order_by("name", "id")

    def _get_filter_team_options_queryset(self, request):
        """Return all teams for the Team filter dropdown based on user scope."""
        if request.user.is_superuser or self._is_other_role(request):
            return Team.objects.order_by("name", "id")
        if self._is_manager(request) or self._is_team_leader(request):
            return Team.objects.filter(
                models.Q(managers=request.user) | models.Q(team_leaders=request.user)
            ).distinct().order_by("name", "id")
        return Team.objects.filter(agents__user=request.user).distinct().order_by("name", "id")

    def get_autocomplete_fields(self, request):
        fields = list(super().get_autocomplete_fields(request))
        if self._is_agent(request) and not self._is_other_role(request):
            # Agent role can edit language, but may not have related-model permissions
            # required by Django admin autocomplete endpoint.
            return tuple(field for field in fields if field != "language")
        return tuple(fields)

    def get_form(self, request, obj=None, change=False, **kwargs):
        base_form = super().get_form(request, obj, change=change, **kwargs)

        class RequestAwareLeadForm(base_form):
            def __init__(self2, *args, **inner_kwargs):
                inner_kwargs["request"] = request
                super().__init__(*args, **inner_kwargs)

        return RequestAwareLeadForm

    def _team_scope_q(self, request) -> models.Q:
        return models.Q(assigned_team__managers__id=request.user.id) | models.Q(
            assigned_team__team_leaders__id=request.user.id
        )

    def _team_membership_q(self, request) -> models.Q:
        return models.Q(managers__id=request.user.id) | models.Q(team_leaders__id=request.user.id)

    def _apply_role_scoped_visibility(self, request, queryset):
        if request.user.is_superuser or self._is_other_role(request):
            return queryset

        is_manager_or_tl = self._is_manager(request) or self._is_team_leader(request)
        is_agent = self._is_agent(request)

        if is_manager_or_tl and is_agent:
            # Combined role: union of team scope AND own assigned leads
            return queryset.filter(
                self._team_scope_q(request) | models.Q(assigned_to_id=request.user.id)
            ).distinct()

        if is_manager_or_tl:
            return queryset.filter(self._team_scope_q(request)).distinct()

        if is_agent:
            return queryset.filter(assigned_to_id=request.user.id)

        return queryset.none()

    def _get_lead_assigned_to_options_queryset(self, request):
        queryset = User.objects.filter(groups__name="Agent", agent_profile__isnull=False)
        if request.user.is_superuser or self._is_other_role(request):
            return queryset.distinct().order_by("name", "id")

        is_manager_or_tl = self._is_manager(request) or self._is_team_leader(request)
        is_agent = self._is_agent(request)

        if is_manager_or_tl and is_agent:
            # Combined TL+Agent: team agents OR self
            teams = Team.objects.filter(self._team_membership_q(request))
            return queryset.filter(
                models.Q(agent_profile__team__in=teams) | models.Q(id=request.user.id)
            ).distinct().order_by("name", "id")
        if is_manager_or_tl:
            teams = Team.objects.filter(self._team_membership_q(request))
            return queryset.filter(agent_profile__team__in=teams).distinct().order_by("name", "id")
        if is_agent:
            return queryset.filter(id=request.user.id).distinct().order_by("name", "id")
        return queryset.none()

    def get_inlines(self, request, obj):
        if request.user.is_superuser:
            return super().get_inlines(request, obj)
        return []

    def get_readonly_fields(self, request, obj=None):
        base = list(super().get_readonly_fields(request, obj))
        if request.user.is_superuser:
            return tuple(base)

        # Hide webhook cards from non-superusers by removing from readonly rendered section.
        base = [field for field in base if field not in ("webhook_events_link", "webhook_events_table")]

        editable_fields: set[str] = set()
        if self._is_backend_write(request):
            editable_fields = {f.name for f in self.model._meta.fields} - {"id", "created_at", "updated_at"}
        else:
            is_manager_or_tl = self._is_manager_or_team_leader(request)
            is_agent = self._is_agent(request)
            if is_manager_or_tl and is_agent:
                # Combined role: union of TL and Agent editable fields
                editable_fields = {"status", "assigned_to", "language"}
            elif is_manager_or_tl:
                editable_fields = {"status", "assigned_to"}
            elif is_agent:
                editable_fields = {"status", "language"}

        model_fields = {field.name for field in self.model._meta.fields}
        readonly_model_fields = sorted(model_fields - editable_fields)
        for field in readonly_model_fields:
            if field not in base:
                base.append(field)
        return tuple(base)

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        hidden_fields = {"mobile", "email"}
        if self._is_agent(request):
            hidden_fields.update(
                {
                    "ad_name",
                    "ad_set_name",
                    "campaign_name",
                    "campaign_placement",
                    "dynamic_data",
                    "event_id",
                    "created_at",
                }
            )
        visible_fields = [field for field in fields if field not in hidden_fields]
        if "call_history_table" not in visible_fields:
            visible_fields.append("call_history_table")
        if (
            request.user.is_superuser
            or self._is_other_role(request)
            or self._is_manager(request)
            or self._is_team_leader(request)
            or request.user.has_perm("leads.view_leadreminder")
        ) and "reminder_history_table" not in visible_fields:
            visible_fields.append("reminder_history_table")
        if self._is_backend_read(request):
            pass  # Backend Read sees all fields but they are controlled by get_readonly_fields
        return visible_fields

    def get_queryset(self, request):
        queryset = super().get_queryset(request).select_related(
            "assigned_to", "source", "language", "assigned_team"
        ).prefetch_related(
            "assigned_to__agent_profile__team__team_leaders"
        )
        queryset = self._apply_role_scoped_visibility(request, queryset)
        if self._is_pure_agent(request):
            latest_call_subquery = LeadCall.objects.filter(lead_id=models.OuterRef("pk"), agent=request.user).order_by("-placed_at", "-id")
            first_connected_call_subquery = LeadCall.objects.filter(lead_id=models.OuterRef("pk"), call_connected=True, agent=request.user).order_by("placed_at", "id")
            call_attempts_filter = models.Q(calls__call_connected=True, calls__agent=request.user)
        else:
            latest_call_subquery = LeadCall.objects.filter(lead_id=models.OuterRef("pk")).order_by("-placed_at", "-id")
            first_connected_call_subquery = LeadCall.objects.filter(lead_id=models.OuterRef("pk"), call_connected=True).order_by("placed_at", "id")
            call_attempts_filter = models.Q(calls__call_connected=True)

        active_assignment_subquery = (
            LeadAssignment.objects.filter(lead_id=models.OuterRef("pk"), is_active=True).order_by("-assigned_at", "-id")
        )

        previous_assignment_subquery = (
            LeadAssignment.objects.filter(lead_id=models.OuterRef("pk"), is_active=False).order_by("-assigned_at", "-id")
        )

        viewer_has_agent_profile = AgentProfile.objects.filter(user_id=request.user.id).exists()
        viewer_is_manager_or_tl = self._is_manager(request) or self._is_team_leader(request)
        if request.user.is_superuser:
            can_call_role_expr = models.Value(True, output_field=models.BooleanField())
        else:
            managed_team = Team.objects.filter(id=models.OuterRef("assigned_team_id"), managers__id=request.user.id)
            led_team = Team.objects.filter(id=models.OuterRef("assigned_team_id"), team_leaders__id=request.user.id)
            can_call_role_expr = models.Case(
                models.When(assigned_to_id__isnull=True, then=models.Value(viewer_is_manager_or_tl)),
                models.When(assigned_to_id=request.user.id, then=models.Value(True)),
                models.When(models.Exists(managed_team), then=models.Value(True)),
                models.When(models.Exists(led_team), then=models.Value(True)),
                default=models.Value(False),
                output_field=models.BooleanField(),
            )

        queryset = queryset.annotate(
            _call_attempts=models.Count(
                "calls",
                filter=call_attempts_filter,
                distinct=True,
            ),
            _latest_call_remark=models.Subquery(latest_call_subquery.values("call_remark")[:1]),
            _active_rule_id=models.Subquery(active_assignment_subquery.values("rule_id")[:1]),
            _active_rule_name=models.Subquery(active_assignment_subquery.values("rule__name")[:1]),
            _active_assignment_assigned_at=models.Subquery(active_assignment_subquery.values("assigned_at")[:1]),
            _first_connected_call_at=models.Subquery(first_connected_call_subquery.values("placed_at")[:1]),
            _previous_agent_name=models.Subquery(previous_assignment_subquery.values("agent__name")[:1]),
            _previous_agent_id=models.Subquery(previous_assignment_subquery.values("agent_id")[:1]),
            _viewer_can_call_role=can_call_role_expr,
            _viewer_has_agent_profile=models.Value(viewer_has_agent_profile, output_field=models.BooleanField()),
            _viewer_is_admin=models.Value(bool(request.user.is_superuser), output_field=models.BooleanField()),
            _viewer_is_manager_or_tl=models.Value(viewer_is_manager_or_tl, output_field=models.BooleanField()),
            _viewer_is_pure_agent=models.Value(self._is_pure_agent(request), output_field=models.BooleanField()),
            _viewer_id=models.Value(request.user.id, output_field=models.IntegerField()),
            _last_called_at=models.Subquery(latest_call_subquery.values("placed_at")[:1]),
            _my_last_call_at=models.Subquery(
                LeadCall.objects.filter(
                    lead_id=models.OuterRef("pk"),
                    agent=request.user,
                ).order_by("-placed_at").values("placed_at")[:1]
            ),
        )

        # For single-most-recent highlight: find which lead was called most recently by this agent
        most_recent_lead_id_subquery = models.Subquery(
            LeadCall.objects.filter(
                agent=request.user,
            ).order_by("-placed_at").values("lead_id")[:1]
        )
        queryset = queryset.annotate(
            _is_my_most_recent_call=models.Case(
                models.When(id=most_recent_lead_id_subquery, then=models.Value(True)),
                default=models.Value(False),
                output_field=models.BooleanField(),
            )
        )

        allowed_fields = self._allowed_filter_fields_for_request(request)
        rows = _get_dynamic_filter_rows(request.GET)
        for row in rows:
            if row["field"] in allowed_fields:
                queryset = _apply_dynamic_filter_row(
                    queryset,
                    field=row["field"],
                    op=row["op"],
                    value=row["value"],
                    value2=row["value2"],
                )
        return queryset

    def get_changelist_instance(self, request):
        original_list_per_page = self.list_per_page
        self.list_per_page = self._get_requested_per_page(request)
        try:
            return super().get_changelist_instance(request)
        finally:
            self.list_per_page = original_list_per_page

    def changelist_view(self, request, extra_context=None):
        selected_per_page = self._get_requested_per_page(request)
        selected_columns = list(self.get_list_display(request))
        selected_column_widths = self._user_column_widths(request)
        allowed_cols = get_allowed_columns_for_user(request.user)
        extra_context = extra_context or {}
        extra_context.update(
            {
                "lead_list_per_page_options": self.PER_PAGE_OPTIONS,
                "lead_list_selected_per_page": selected_per_page,
                "lead_assigned_to_options": self._get_lead_assigned_to_options_queryset(request),
                "lead_filter_source_options": self._get_filter_source_options_queryset(request),
                "lead_filter_language_options": self._get_filter_language_options_queryset(request),
                "lead_filter_status_options": self._get_filter_status_options(request),
                "lead_changelist_base_url": request.path,
                "lead_dynamic_filter_hidden_query_items": self._get_hidden_query_items(
                    request,
                    exclude_keys={"p"},
                    exclude_dynamic_filters=True,
                ),
                "lead_per_page_hidden_query_items": self._get_hidden_query_items(
                    request,
                    exclude_keys={"per_page"},
                ),
                "lead_column_options_json": json.dumps(self._column_options_for_request(request)),
                "lead_selected_columns_json": json.dumps(selected_columns),
                "lead_column_widths_json": json.dumps(selected_column_widths),
                "lead_has_custom_columns": (
                    selected_columns != list(allowed_cols)
                    or bool(selected_column_widths)
                ),
                "lead_column_pref_save_url": self._reverse_url("column_preferences"),
                "lead_export_url": self._reverse_url("export") if (request.user.is_superuser or self._is_other_role(request) or request.user.has_perm("leads.change_lead")) else None,
                "lead_select_count_url": self._reverse_url("select_count_ids"),
                "lead_dynamic_filter_options_json": json.dumps(self._dynamic_filter_options_payload(request)),
                "lead_dynamic_filter_rows_json": json.dumps(self._dynamic_filter_initial_rows(request)),
                "lead_dynamic_filter_fields_json": json.dumps(
                    list(self._allowed_filter_fields_for_request(request))
                ),
                "lead_saved_filters_json": json.dumps(
                    self._saved_filters_payload(request)
                ),
                "lead_saved_filter_form_url": json.dumps(self._reverse_url("saved_filters")),
            }
        )
        return super().changelist_view(request, extra_context=extra_context)

    def get_changelist(self, request, **kwargs):
        return LeadChangeList

    def lookup_row_class(self, request, obj):
        """Add .lead-recently-called class to rows where the current agent has called this lead."""
        if getattr(obj, "_my_last_call_at", None):
            return "lead-recently-called"
        return ""

    def _parse_date_param(self, value) -> date | None:
        parsed = parse_date(str(value or "").strip())
        if not parsed:
            return None
        return parsed

    def _get_requested_per_page(self, request) -> int:
        raw_value = str(request.GET.get("per_page") or "").strip()
        if raw_value.isdigit():
            requested = int(raw_value)
            if requested in self.PER_PAGE_OPTIONS:
                return requested
        return self.list_per_page

    def _get_hidden_query_items(
        self,
        request,
        *,
        exclude_keys: set[str],
        exclude_dynamic_filters: bool = False,
    ) -> list[tuple[str, str]]:
        items: list[tuple[str, str]] = []
        for key, values in request.GET.lists():
            if key in exclude_keys:
                continue
            if exclude_dynamic_filters and self._is_dynamic_filter_param(key):
                continue
            for value in values:
                items.append((key, value))
        return items

    def get_search_fields(self, request):
        if self._is_agent(request) and not (self._is_team_leader(request) or self._is_manager(request)):
            return self.AGENT_SEARCH_FIELDS
        return self.search_fields

    def get_search_results(self, request, queryset, search_term):
        queryset, use_distinct = super().get_search_results(request, queryset, search_term)
        lead_id = _extract_lead_id(search_term)
        if lead_id is not None:
            queryset = (queryset | self.get_queryset(request).filter(id=lead_id)).distinct()
            use_distinct = True
        return queryset, use_distinct

    def _language_change_requires_reassignment(
        self,
        *,
        lead: Lead,
        previous_language_id: int | None,
        previous_assigned_to_id: int | None,
    ) -> bool:
        if previous_language_id == lead.language_id:
            return False
        if not previous_assigned_to_id:
            return False
        if not lead.language_id:
            return False
        try:
            profile = lead.assigned_to.agent_profile
        except AttributeError:
            return False
        if profile.languages.filter(id=lead.language_id).exists():
            return False
        return True

    def _reassign_after_language_change(self, *, lead: Lead, actor) -> None:
        now = timezone.now()
        previous_assigned_to_id = lead.assigned_to_id
        LeadAssignment.objects.filter(lead=lead, is_active=True).update(
            is_active=False,
            unassigned_at=now,
            deactivation_reason="language_mismatch",
        )
        lead.assigned_to = None
        lead.assigned_team = None
        lead.save(update_fields=["assigned_to", "assigned_team", "updated_at"])
        if previous_assigned_to_id:
            transaction.on_commit(
                lambda lead_id=lead.id, user_id=previous_assigned_to_id: clear_agent_lead_workload(
                    lead_id=lead_id,
                    agent_id=user_id,
                )
            )

        LeadActivity.objects.create(
            lead=lead,
            type=LeadActivityType.SYSTEM_EVENT,
            metadata={
                "event": "reassignment_requested",
                "trigger": "language_mismatch",
            },
            created_by=actor,
        )
        # Moving assignment logic to one place, running every 15s for equal distribution.
        # if should_enqueue_assignment_async():
        #     transaction.on_commit(lambda lead_id=lead.id: assign_lead_task.delay(lead_id))  # type: ignore[attr-defined]
        #     return
        # transaction.on_commit(
        #     lambda lead_id=lead.id: attempt_auto_assignment(
        #         lead_id=lead_id,
        #         trigger="language_mismatch",
        #     )
        # )

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        previous_assigned_to_id = None
        previous_language_id = None
        if obj.pk:
            previous_row = Lead.objects.filter(pk=obj.pk).values("assigned_to_id", "language_id").first() or {}
            previous_assigned_to_id = previous_row.get("assigned_to_id")
            previous_language_id = previous_row.get("language_id")

        if obj.assigned_to_id:
            try:
                obj.assigned_team = obj.assigned_to.agent_profile.team
            except ObjectDoesNotExist:
                obj.assigned_team = None

        super().save_model(request, obj, form, change)

        if self._language_change_requires_reassignment(
            lead=obj,
            previous_language_id=previous_language_id,
            previous_assigned_to_id=previous_assigned_to_id,
        ):
            self._reassign_after_language_change(lead=obj, actor=request.user)
            return

        if previous_assigned_to_id == obj.assigned_to_id:
            return

        now = timezone.now()
        if previous_assigned_to_id:
            transaction.on_commit(
                lambda lead_id=obj.id, user_id=previous_assigned_to_id: clear_agent_lead_workload(
                    lead_id=lead_id,
                    agent_id=user_id,
                )
            )
        LeadAssignment.objects.filter(lead=obj, is_active=True).update(
            is_active=False,
            unassigned_at=now,
        )

        if obj.assigned_to_id:
            matched_rule = _resolve_rule_for_lead_and_agent(lead=obj, agent_user_id=obj.assigned_to_id)
            LeadAssignment.objects.create(
                lead=obj,
                rule=matched_rule,
                agent=obj.assigned_to,
                is_active=True,
                visible_from=now,
            )
            LeadActivity.objects.create(
                lead=obj,
                type=LeadActivityType.ASSIGNMENT,
                metadata={
                    "agent_id": obj.assigned_to_id,
                    "source": "lead_admin_edit",
                },
                created_by=request.user,
            )
            transaction.on_commit(
                lambda: create_lead_call_notification(user_id=obj.assigned_to_id, lead_id=obj.id)
            )
        else:
            LeadActivity.objects.create(
                lead=obj,
                type=LeadActivityType.SYSTEM_EVENT,
                metadata={
                    "event": "unassigned",
                    "source": "lead_admin_edit",
                },
                created_by=request.user,
            )

    def _reverse_url(self, name: str, *args, **kwargs):
        info = self.model._meta.app_label, self.model._meta.model_name
        return reverse(f"admin:{info[0]}_{info[1]}_{name}", *args, **kwargs)

    def get_urls(self):
        urls = super().get_urls()
        info = self.model._meta.app_label, self.model._meta.model_name
        custom_urls = [
            path(
                "column-preferences/",
                self.admin_site.admin_view(self.column_preferences_view),
                name=f"{info[0]}_{info[1]}_column_preferences",
            ),
            path(
                "export/",
                self.admin_site.admin_view(self.export_leads_view),
                name=f"{info[0]}_{info[1]}_export",
            ),
            path(
                "select-count-ids/",
                self.admin_site.admin_view(self.select_count_ids_view),
                name=f"{info[0]}_{info[1]}_select_count_ids",
            ),
            path(
                "<int:lead_id>/reminders/",
                self.admin_site.admin_view(self.reminders_view),
                name=f"{info[0]}_{info[1]}_reminders",
            ),
            path(
                "<int:lead_id>/reminders/<int:reminder_id>/delete/",
                self.admin_site.admin_view(self.reminder_delete_view),
                name=f"{info[0]}_{info[1]}_reminder_delete",
            ),
            path(
                "<int:lead_id>/place-call/",
                self.admin_site.admin_view(self.place_call_view),
                name=f"{info[0]}_{info[1]}_place_call",
            ),
            path(
                "<int:lead_id>/send-sms/",
                self.admin_site.admin_view(self.send_sms_view),
                name=f"{info[0]}_{info[1]}_send_sms",
            ),

            path(
                "<int:lead_id>/call-followup/",
                self.admin_site.admin_view(self.call_followup_view),
                name=f"{info[0]}_{info[1]}_call_followup",
            ),
            path(
                "<int:lead_id>/call-followup-data/",
                self.admin_site.admin_view(self.call_followup_data_view),
                name=f"{info[0]}_{info[1]}_call_followup_data",
            ),
            path(
                "<int:lead_id>/call-followup-modal/",
                self.admin_site.admin_view(self.call_followup_modal_view),
                name=f"{info[0]}_{info[1]}_call_followup_modal",
            ),
            path(
                "agents-by-team/",
                self.admin_site.admin_view(self.agents_by_team_view),
                name=f"{info[0]}_{info[1]}_agents_by_team",
            ),
            path(
                "bulk-preview/",
                self.admin_site.admin_view(self.bulk_preview_view),
                name=f"{info[0]}_{info[1]}_bulk_preview",
            ),
            path(
                "bulk-assign/",
                self.admin_site.admin_view(self.bulk_assign_view),
                name=f"{info[0]}_{info[1]}_bulk_assign",
            ),
            path(
                "bulk-reset-to-pool/",
                self.admin_site.admin_view(self.bulk_reset_to_pool_view),
                name=f"{info[0]}_{info[1]}_bulk_reset_to_pool",
            ),
            path(
                "bulk-lead-actions/",
                self.admin_site.admin_view(self.bulk_lead_actions_view),
                name=f"{info[0]}_{info[1]}_bulk_actions_list",
            ),
            path(
                "get-lead-ids/",
                self.admin_site.admin_view(self.get_lead_ids_view),
                name=f"{info[0]}_{info[1]}_get_lead_ids",
            ),
            path(
                "saved-filters/",
                self.admin_site.admin_view(self.saved_filters_view),
                name=f"{info[0]}_{info[1]}_saved_filters",
            ),
            path(
                "saved-filters/<int:filter_id>/delete/",
                self.admin_site.admin_view(self.saved_filter_delete_view),
                name=f"{info[0]}_{info[1]}_saved_filter_delete",
            ),
        ]
        return custom_urls + urls

    def column_preferences_view(self, request):
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Authentication required"}, status=403)

        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({"ok": False, "error": "Invalid JSON payload"}, status=400)

        try:
            if bool(payload.get("reset")):
                default_cols = get_allowed_columns_for_user(request.user)
                LeadListPreference.objects.filter(user_id=request.user.id).delete()
                return JsonResponse(
                    {
                        "ok": True,
                        "columns": default_cols,
                        "column_widths": {},
                        "is_default": True,
                    },
                    status=200,
                )

            has_columns_payload = "columns" in payload
            has_widths_payload = "column_widths" in payload
            if not has_columns_payload and not has_widths_payload:
                return JsonResponse({"ok": False, "error": "Nothing to update."}, status=400)

            existing = LeadListPreference.objects.filter(user_id=request.user.id).first()
            allowed = get_allowed_columns_for_user(request.user)
            selected = self._sanitize_column_preference(
                payload.get("columns")
                if has_columns_payload
                else (existing.columns if existing else allowed)
            )
            if not selected:
                return JsonResponse({"ok": False, "error": "Select at least one column."}, status=400)

            widths = self._sanitize_column_widths(
                payload.get("column_widths") if has_widths_payload else (existing.column_widths if existing else {})
            )

            # Enforce allowed columns restriction on save
            selected = [col for col in selected if col in allowed]
            if not selected:
                return JsonResponse({"ok": False, "error": "Select at least one allowed column."}, status=400)
            # Also filter widths to allowed columns.
            widths = {k: v for k, v in widths.items() if k in allowed}

            is_default = selected == list(allowed) and not widths
            if is_default:
                LeadListPreference.objects.filter(user_id=request.user.id).delete()
            else:
                LeadListPreference.objects.update_or_create(
                    user_id=request.user.id,
                    defaults={"columns": selected, "column_widths": widths},
                )
            return JsonResponse(
                {"ok": True, "columns": selected, "column_widths": widths, "is_default": is_default},
                status=200,
            )
        except (ProgrammingError, OperationalError):
            return JsonResponse({"ok": False, "error": "Column preferences are unavailable until migrations run."}, status=503)

    def saved_filters_view(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Authentication required"}, status=403)

        if request.method == "POST":
            try:
                payload = json.loads(request.body.decode("utf-8") or "{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                return JsonResponse({"ok": False, "error": "Invalid JSON payload"}, status=400)

            name = payload.get("name", "").strip()
            filter_rows = payload.get("filter_rows", [])

            if not name:
                return JsonResponse({"ok": False, "error": "Filter name is required."}, status=400)
            if not isinstance(filter_rows, list):
                return JsonResponse({"ok": False, "error": "filter_rows must be a list."}, status=400)

            # Validate row structure — keep only rows that have field + op and are allowed
            allowed_fields = self._allowed_filter_fields_for_request(request)
            cleaned_rows = [
                row for row in filter_rows
                if isinstance(row, dict) and row.get("field") in allowed_fields and row.get("op")
            ]

            obj = SavedLeadFilter.objects.create(
                user_id=request.user.id,
                name=name[:255],
                filter_rows=cleaned_rows,
            )

            # Compute count for response
            count = self._count_filter_leads(cleaned_rows, request)

            return JsonResponse(
                {
                    "ok": True,
                    "filter": {
                        "id": obj.id,
                        "name": obj.name,
                        "filter_rows": obj.filter_rows,
                        "count": count,
                        "created_at": obj.created_at,
                    },
                },
                status=201,
            )

        # GET — return all saved filters for user with live counts
        filters = SavedLeadFilter.objects.filter(user_id=request.user.id).order_by("-created_at")
        result = []
        allowed_fields = self._allowed_filter_fields_for_request(request)
        for f in filters:
            cleaned_f_rows = [
                row for row in f.filter_rows
                if isinstance(row, dict) and row.get("field") in allowed_fields
            ]
            count = self._count_filter_leads(cleaned_f_rows, request)
            result.append({
                "id": f.id,
                "name": f.name,
                "filter_rows": cleaned_f_rows,
                "count": count,
                "created_at": f.created_at.isoformat(),
            })
        return JsonResponse({"ok": True, "filters": result}, status=200)

    def saved_filter_delete_view(self, request, filter_id):
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Authentication required"}, status=403)
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)

        deleted, _ = SavedLeadFilter.objects.filter(id=filter_id, user_id=request.user.id).delete()
        if not deleted:
            return JsonResponse({"ok": False, "error": "Filter not found."}, status=404)
        return JsonResponse({"ok": True}, status=200)

    def _saved_filters_payload(self, request):
        """Return list of {id, name, filter_rows, count, created_at} for the current user."""
        filters = SavedLeadFilter.objects.filter(user_id=request.user.id).order_by("-created_at")
        result = []
        allowed_fields = self._allowed_filter_fields_for_request(request)
        for f in filters:
            cleaned_rows = [
                row for row in f.filter_rows
                if isinstance(row, dict) and row.get("field") in allowed_fields
            ]
            count = self._count_filter_leads(cleaned_rows, request)
            result.append({
                "id": f.id,
                "name": f.name,
                "filter_rows": cleaned_rows,
                "count": count,
                "created_at": f.created_at.isoformat(),
            })
        return result

    def _count_filter_leads(self, filter_rows, request):
        """Apply filter_rows to a base Lead queryset and return the count."""
        queryset = Lead.objects.all()
        queryset = self._apply_role_scoped_visibility(request, queryset)
        latest_call_subquery = LeadCall.objects.filter(lead_id=models.OuterRef("pk")).order_by("-placed_at", "-id")
        first_connected_call_subquery = LeadCall.objects.filter(lead_id=models.OuterRef("pk"), call_connected=True).order_by("placed_at", "id")
        active_assignment_subquery = (
            LeadAssignment.objects.filter(lead_id=models.OuterRef("pk"), is_active=True).order_by("-assigned_at", "-id")
        )
        previous_assignment_subquery = (
            LeadAssignment.objects.filter(lead_id=models.OuterRef("pk"), is_active=False).order_by("-assigned_at", "-id")
        )
        queryset = queryset.annotate(
            _call_attempts=models.Count(
                "calls",
                filter=models.Q(calls__call_connected=True),
                distinct=True,
            ),
            _latest_call_remark=models.Subquery(latest_call_subquery.values("call_remark")[:1]),
            _last_called_at=models.Subquery(latest_call_subquery.values("placed_at")[:1]),
            _active_rule_id=models.Subquery(active_assignment_subquery.values("rule_id")[:1]),
            _active_assignment_assigned_at=models.Subquery(active_assignment_subquery.values("assigned_at")[:1]),
            _first_connected_call_at=models.Subquery(first_connected_call_subquery.values("placed_at")[:1]),
            _previous_agent_id=models.Subquery(previous_assignment_subquery.values("agent_id")[:1]),
        )
        allowed_fields = self._allowed_filter_fields_for_request(request)
        for row in filter_rows:
            if isinstance(row, dict) and row.get("field") and row.get("op"):
                field = row.get("field", "")
                if field not in allowed_fields:
                    continue
                queryset = _apply_dynamic_filter_row(
                    queryset,
                    field=field,
                    op=row.get("op", ""),
                    value=row.get("value", ""),
                    value2=row.get("value2", ""),
                )
        return queryset.count()

    def _get_export_queryset(self, request, params=None, limit=None, offset=None):
        """Optimized queryset for export - annotates first so filters can resolve annotated fields."""
        # First: basic queryset
        queryset = Lead.objects.select_related(
            "source", "language", "assigned_to", "assigned_team"
        ).prefetch_related(
            "assigned_to__agent_profile__team__team_leaders"
        )
        # Apply role-scoped visibility for admin
        queryset = self._apply_role_scoped_visibility(request, queryset)

        # Annotate required fields for dynamic filters and export
        latest_call_subquery = LeadCall.objects.filter(lead_id=models.OuterRef("pk")).order_by("-placed_at", "-id")
        first_connected_call_subquery = LeadCall.objects.filter(lead_id=models.OuterRef("pk"), call_connected=True).order_by("placed_at", "id")
        active_assignment_subquery = (
            LeadAssignment.objects.filter(lead_id=models.OuterRef("pk"), is_active=True).order_by("-assigned_at", "-id")
        )
        previous_assignment_subquery = (
            LeadAssignment.objects.filter(lead_id=models.OuterRef("pk"), is_active=False).order_by("-assigned_at", "-id")
        )

        queryset = queryset.annotate(
            _call_attempts=models.Count(
                "calls",
                filter=models.Q(calls__call_connected=True),
                distinct=True,
            ),
            _latest_call_remark=models.Subquery(latest_call_subquery.values("call_remark")[:1]),
            _last_called_at=models.Subquery(latest_call_subquery.values("placed_at")[:1]),
            _active_rule_id=models.Subquery(active_assignment_subquery.values("rule_id")[:1]),
            _active_rule_name=models.Subquery(active_assignment_subquery.values("rule__name")[:1]),
            _active_assignment_assigned_at=models.Subquery(active_assignment_subquery.values("assigned_at")[:1]),
            _first_connected_call_at=models.Subquery(first_connected_call_subquery.values("placed_at")[:1]),
            _previous_agent_id=models.Subquery(previous_assignment_subquery.values("agent_id")[:1]),
            _previous_agent_name=models.Subquery(previous_assignment_subquery.values("agent__name")[:1]),
        )

        # Apply dynamic filters (can now resolve annotated fields safely)
        queryset = apply_dynamic_filters(queryset, params if params is not None else request.GET)

        # Apply limit/offset for chunked export
        if offset:
            queryset = queryset[offset:]
        if limit:
            queryset = queryset[:limit]

        return queryset

    def _export_request_params(self, request):
        """
        Prefer explicit export query params.
        Fallback: recover filter params from changelist referer query.
        """
        params = request.GET.copy()
        has_dynamic_filters = any(self._is_dynamic_filter_param(key) for key in params.keys())
        if has_dynamic_filters:
            return params

        referer = str(request.META.get("HTTP_REFERER") or "").strip()
        if not referer:
            return params

        referer_query = urlparse(referer).query
        if not referer_query:
            return params

        recovered = QueryDict("", mutable=True)
        for key, value in parse_qsl(referer_query, keep_blank_values=True):
            recovered.appendlist(key, value)
        if not any(self._is_dynamic_filter_param(key) for key in recovered.keys()):
            return params

        for key, values in recovered.lists():
            if key in params:
                continue
            for value in values:
                params.appendlist(key, value)
        return params

    def export_leads_view(self, request):
        """Stream leads as CSV respecting current filters and role-allowed table columns. Admin only."""
        if not (request.user.is_superuser or self._is_other_role(request) or request.user.has_perm("leads.change_lead")):
            return JsonResponse({"ok": False, "error": "Permission denied"}, status=403)

        export_column_map = {
            "lead_id_display": ("Lead ID", lambda lead: lead.lead_code),
            "name": ("Name", lambda lead: lead.name or "-"),
            "account_id_display": ("Account ID", lambda lead: lead.ark_account_id or "-"),
            "account_open_date_display": ("Account Open Date", lambda lead: timezone.localtime(lead.account_open_date).strftime("%Y-%m-%d %H:%M:%S") if lead.account_open_date else "-"),
            "source": ("Source", lambda lead: str(lead.source) if lead.source_id else "-"),
            "language": ("Language", lambda lead: str(lead.language) if lead.language_id else "-"),
            "lead_assigned_to_display": ("Lead Assigned To", lambda lead: str(lead.assigned_to) if lead.assigned_to_id else "-"),
            "team_display": ("Team", self._get_export_team),
            "assignment_date_display": ("Assignment Date", lambda lead: timezone.localtime(getattr(lead, "_active_assignment_assigned_at", None)).strftime("%Y-%m-%d %H:%M:%S") if getattr(lead, "_active_assignment_assigned_at", None) else "-"),
            "first_call_time_diff_display": ("1st Call Time Diff", self._get_export_first_call_time_diff),
            "team_leader_display": ("Team Leader", self._get_export_team_leader),
            "previous_agent_display": ("Previous Agent", self._get_export_previous_agent),
            "active_assignment_rule_display": ("Assignment Rule", self._get_export_assignment_rule),
            "is_assignable_display": ("Assignable", lambda lead: "Yes" if lead.is_assignable else "No"),
            "creation_date_display": ("Creation Date", lambda lead: timezone.localtime(lead.created_at).strftime("%Y-%m-%d %H:%M:%S")),
            "status": ("Status", lambda lead: lead.status or "-"),
            "ftd_amount_display": ("FTD Amount", lambda lead: f"{lead.ftd_amount:.2f}" if lead.ftd_amount is not None else "-"),
            "ftd_date_display": ("FTD Date", lambda lead: timezone.localtime(lead.ftd_date).strftime("%Y-%m-%d %I:%M %p") if lead.ftd_date else "-"),
            "call_attempts_display": ("Call Attempts", lambda lead: str(int(getattr(lead, "_call_attempts", 0) or 0))),
            "last_called_at_display": ("Last Called At", self._get_export_last_called_at),
            "latest_remark_display": ("Remark (Latest)", lambda lead: str(getattr(lead, "_latest_call_remark", "") or "").strip() or "-"),
        }

        allowed_cols = get_allowed_columns_for_user(request.user)
        active_export_columns = [
            export_column_map[col] for col in allowed_cols if col in export_column_map
        ]
        if not active_export_columns:
            active_export_columns = [
                export_column_map[col] for col in DEFAULT_LIST_DISPLAY if col in export_column_map
            ]

        headers = [col[0] for col in active_export_columns]

        chunk_size = 1000
        flush_every = 500
        export_params = self._export_request_params(request)
        queryset = self._get_export_queryset(request, params=export_params)

        def row_iter():
            # UTF-8 BOM helps Excel open CSV with correct encoding.
            yield "\ufeff"

            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(headers)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)

            rows_in_buffer = 0
            for lead in queryset.iterator(chunk_size=chunk_size):
                writer.writerow([extractor(lead) for _, extractor in active_export_columns])
                rows_in_buffer += 1
                if rows_in_buffer >= flush_every:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate(0)
                    rows_in_buffer = 0

            remaining = buffer.getvalue()
            if remaining:
                yield remaining

        filename = f"leads_export_{timezone.now():%Y%m%d_%H%M%S}.csv"
        response = StreamingHttpResponse(row_iter(), content_type="text/csv; charset=utf-8")
        response["X-Accel-Buffering"] = "no"
        response["Cache-Control"] = "no-cache, no-store, must-revalidate, no-transform"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        response["Content-Encoding"] = "identity"
        response["X-Export-Mode"] = "streaming-csv"
        response["X-Export-Chunk-Rows"] = str(flush_every)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    def _get_export_team(self, lead):
        """Get assigned team name for export (mirrors team_display logic)."""
        if lead.assigned_team_id and lead.assigned_team:
            return lead.assigned_team.name
        try:
            if lead.assigned_to_id and lead.assigned_to.agent_profile.team:
                return lead.assigned_to.agent_profile.team.name
        except (AttributeError, TypeError):
            pass
        return "-"

    def _get_export_first_call_time_diff(self, lead):
        """Get formatted first connected call time diff for export."""
        assigned_at = getattr(lead, "_active_assignment_assigned_at", None)
        first_call = getattr(lead, "_first_connected_call_at", None)
        return format_call_time_diff(assigned_at, first_call)

    def _get_export_team_leader(self, lead):
        """Get team leader for export (mirrors dehydrate_team_leader logic)."""
        if not lead.assigned_to_id:
            return "-"
        try:
            team = lead.assigned_to.agent_profile.team
            if not team:
                return "-"
            leaders = team.team_leaders.all()
            if not leaders:
                return "-"
            return ", ".join(str(leader) for leader in leaders)
        except (AttributeError, TypeError):
            pass
        return "-"

    def _get_export_previous_agent(self, lead):
        """Get previous agent name for export (mirrors previous_agent_display logic)."""
        name = getattr(lead, "_previous_agent_name", None)
        if name:
            return str(name)
        return "-"

    def _get_export_assignment_rule(self, lead):
        """Get assignment rule name for export (mirrors dehydrate_assignment_rule logic)."""
        rule_name = str(getattr(lead, "_active_rule_name", "") or "").strip()
        if rule_name:
            return rule_name
        rule_id = getattr(lead, "_active_rule_id", None)
        if rule_id:
            return f"Rule #{rule_id}"
        return "-"

    def _get_export_last_called_at(self, lead):
        """Get formatted last called at timestamp for export."""
        last_call = getattr(lead, "_last_called_at", None)
        if not last_call:
            return "-"
        return timezone.localtime(last_call).strftime("%Y-%m-%d %H:%M:%S")

    def select_count_ids_view(self, request):
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Authentication required"}, status=403)

        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({"ok": False, "error": "Invalid JSON payload"}, status=400)

        try:
            requested = int(payload.get("count") or 0)
        except (TypeError, ValueError):
            requested = 0
        if requested < 1:
            return JsonResponse({"ok": False, "error": "Count must be >= 1."}, status=400)

        # Keep response practical/safe for admin bulk actions.
        requested = min(requested, 5000)
        query_string = str(payload.get("query") or "")

        original_get = request.GET
        try:
            synthetic_get = QueryDict(query_string, mutable=True)
            synthetic_get.pop("p", None)
            request.GET = synthetic_get
            cl = self.get_changelist_instance(request)
            queryset = cl.get_queryset(request)
            ids = list(queryset.values_list("pk", flat=True)[:requested])
            return JsonResponse(
                {
                    "ok": True,
                    "ids": [str(pk) for pk in ids],
                    "selected_count": len(ids),
                },
                status=200,
            )
        finally:
            request.GET = original_get

    def _visible_lead_for_request(self, request, lead_id: int) -> Lead | None:
        queryset = Lead.objects.select_related("source", "language", "assigned_to", "assigned_team").filter(id=lead_id)
        queryset = self._apply_role_scoped_visibility(request, queryset)
        return queryset.first()

    def reminders_view(self, request, lead_id: int):
        has_reminder_perm = request.user.has_perm("leads.view_leadreminder") or request.user.has_perm("leads.change_lead")
        if not (request.user.is_superuser or self._is_other_role(request) or self._is_manager_or_team_leader(request) or self._is_agent(request) or has_reminder_perm):
            return JsonResponse({"ok": False, "error": "Forbidden"}, status=403)

        lead = self._visible_lead_for_request(request, lead_id)
        if not lead:
            return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)

        if not (request.user.is_superuser or self._is_other_role(request) or has_reminder_perm):
            if self._is_agent(request) and lead.assigned_to_id != request.user.id:
                return JsonResponse({"ok": False, "error": "Forbidden"}, status=403)
            if self._is_manager_or_team_leader(request):
                if not self._team_scope_q(request).filter(pk=lead.pk).exists():
                    return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)

        if request.method == "GET":
            rows = list_lead_reminders(lead=lead, actor=request.user)
            return JsonResponse(
                {
                    "ok": True,
                    "lead_id": lead.id,
                    "lead_code": lead.lead_code,
                    "max_reminder_dt": self._get_max_reminder_dt(lead, request.user),
                    "upcoming": rows["upcoming"],
                    "history": rows["history"],
                },
                status=200,
            )

        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)

        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({"ok": False, "error": "Invalid JSON payload"}, status=400)

        remind_at_raw = str(payload.get("remind_at") or "").strip()
        note = str(payload.get("note") or "").strip()
        remind_at = parse_datetime(remind_at_raw)
        if not remind_at:
            return JsonResponse({"ok": False, "error": "Invalid remind_at value."}, status=400)
        if timezone.is_naive(remind_at):
            remind_at = timezone.make_aware(remind_at, timezone.get_current_timezone())

        try:
            create_lead_reminder(
                lead=lead,
                actor=request.user,
                remind_at=remind_at,
                note=note,
            )
        except ValueError as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)

        rows = list_lead_reminders(lead=lead, actor=request.user)
        return JsonResponse({"ok": True, "upcoming": rows["upcoming"], "history": rows["history"]}, status=200)

    def reminder_delete_view(self, request, lead_id: int, reminder_id: int):
        has_reminder_delete_perm = request.user.has_perm("leads.delete_leadreminder") or request.user.has_perm("leads.change_lead")
        if not (request.user.is_superuser or self._is_other_role(request) or self._is_manager_or_team_leader(request) or self._is_agent(request) or has_reminder_delete_perm):
            return JsonResponse({"ok": False, "error": "Forbidden"}, status=403)

        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)

        lead = self._visible_lead_for_request(request, lead_id)
        if not lead:
            return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)

        if not (request.user.is_superuser or self._is_other_role(request) or has_reminder_delete_perm):
            if self._is_agent(request) and lead.assigned_to_id != request.user.id:
                return JsonResponse({"ok": False, "error": "Forbidden"}, status=403)
            if self._is_manager_or_team_leader(request):
                if not self._team_scope_q(request).filter(pk=lead.pk).exists():
                    return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)

        reminder = LeadReminder.objects.filter(id=reminder_id, lead_id=lead.id).first()
        if not reminder:
            return JsonResponse({"ok": False, "error": "Reminder not found"}, status=404)

        try:
            delete_future_reminder(reminder=reminder, actor=request.user)
        except (ValueError, PermissionError) as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)

        rows = list_lead_reminders(lead=lead, actor=request.user)
        return JsonResponse({"ok": True, "upcoming": rows["upcoming"], "history": rows["history"]}, status=200)

    def agents_by_team_view(self, request):
        raw_team = request.GET.get("team_id")
        try:
            team_id = int(raw_team)
        except (TypeError, ValueError):
            team_id = None
        if self._is_agent(request):
            agents = _agents_for_team_queryset(team_id)
        else:
            agents = _all_agents_queryset()
        return JsonResponse({"results": _agent_option_payload(agents)})

    def _can_bulk_assign(self, request) -> bool:
        if request.user.is_superuser:
            return True
        if self._is_other_role(request):
            return request.user.has_perm("leads.change_lead")
        return self._is_manager(request)

    def bulk_preview_view(self, request):
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Authentication required"}, status=403)
        if not self._can_bulk_assign(request):
            return JsonResponse({"ok": False, "error": "Permission denied"}, status=403)

        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({"ok": False, "error": "Invalid JSON payload"}, status=400)

        action = payload.get("action")
        lead_ids_raw = payload.get("lead_ids", [])
        try:
            lead_ids = [int(x) for x in lead_ids_raw]
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "lead_ids must be a list of integers"}, status=400)

        if action == "assign_to_agent":
            agent_id = payload.get("agent_id")
            if not agent_id:
                return JsonResponse({"ok": False, "error": "agent_id is required"}, status=400)
            agent_user = User.objects.filter(id=int(agent_id), groups__name="Agent").first()
            if not agent_user:
                return JsonResponse({"ok": False, "error": "Agent not found"}, status=404)
            results = preview_bulk_assign_to_agent(lead_ids=lead_ids, agent_user=agent_user)
        elif action == "reset_to_pool":
            mode = payload.get("mode", "pool_to_reassign")
            if mode not in ("pool_to_reassign", "unassignable"):
                return JsonResponse({"ok": False, "error": "Invalid mode"}, status=400)
            results = preview_bulk_reset_to_pool(lead_ids=lead_ids, mode=mode)
        else:
            return JsonResponse({"ok": False, "error": "Invalid action"}, status=400)

        succeeded = sum(1 for r in results if r.get("ok"))
        failed = len(results) - succeeded
        return JsonResponse({
            "ok": True,
            "results": results,
            "summary": {"total": len(results), "will_succeed": succeeded, "will_fail": failed},
        })

    def bulk_assign_view(self, request):
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Authentication required"}, status=403)
        if not self._can_bulk_assign(request):
            return JsonResponse({"ok": False, "error": "Permission denied"}, status=403)

        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({"ok": False, "error": "Invalid JSON payload"}, status=400)

        lead_ids_raw = payload.get("lead_ids", [])
        try:
            lead_ids = [int(x) for x in lead_ids_raw]
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "lead_ids must be a list of integers"}, status=400)

        agent_id = payload.get("agent_id")
        if not agent_id:
            return JsonResponse({"ok": False, "error": "agent_id is required"}, status=400)
        agent_user = User.objects.filter(id=int(agent_id), groups__name="Agent").first()
        if not agent_user:
            return JsonResponse({"ok": False, "error": "Agent not found"}, status=404)

        results, bulk_action = bulk_assign_leads_to_agent(
            lead_ids=lead_ids,
            agent_user=agent_user,
            performed_by=request.user,
        )

        succeeded = sum(1 for r in results if r.get("ok"))
        failed = len(results) - succeeded
        return JsonResponse({
            "ok": True,
            "bulk_action_id": bulk_action.id,
            "results": results,
            "summary": {"total": len(results), "succeeded": succeeded, "failed": failed},
        })

    def bulk_reset_to_pool_view(self, request):
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Authentication required"}, status=403)
        if not self._can_bulk_assign(request):
            return JsonResponse({"ok": False, "error": "Permission denied"}, status=403)

        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({"ok": False, "error": "Invalid JSON payload"}, status=400)

        lead_ids_raw = payload.get("lead_ids", [])
        try:
            lead_ids = [int(x) for x in lead_ids_raw]
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "lead_ids must be a list of integers"}, status=400)

        mode = payload.get("mode", "pool_to_reassign")
        if mode not in ("pool_to_reassign", "unassignable"):
            return JsonResponse({"ok": False, "error": "Invalid mode"}, status=400)

        results, bulk_action = reset_leads_to_pool(
            lead_ids=lead_ids,
            performed_by=request.user,
            mode=mode,
        )

        succeeded = sum(1 for r in results if r.get("ok"))
        failed = len(results) - succeeded
        return JsonResponse({
            "ok": True,
            "bulk_action_id": bulk_action.id,
            "results": results,
            "summary": {"total": len(results), "succeeded": succeeded, "failed": failed},
        })

    def bulk_lead_actions_view(self, request):
        if request.method != "GET":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Authentication required"}, status=403)
        if not self._can_bulk_assign(request):
            return JsonResponse({"ok": False, "error": "Permission denied"}, status=403)

        actions = (
            BulkLeadAction.objects.select_related("performed_by", "target_agent")
            .order_by("-executed_at")[:50]
        )
        data = []
        for action in actions:
            data.append({
                "id": action.id,
                "action_type": action.action_type,
                "performed_by": action.performed_by.username if action.performed_by else None,
                "target_agent": action.target_agent.username if action.target_agent else None,
                "lead_count": action.lead_count,
                "results_summary": action.results_summary,
                "executed_at": action.executed_at.isoformat() if action.executed_at else None,
            })
        return JsonResponse({"ok": True, "actions": data})

    def get_lead_ids_view(self, request):
        if request.method != "GET":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        if not request.user.is_authenticated:
            return JsonResponse({"ok": False, "error": "Authentication required"}, status=403)
        if not self._can_bulk_assign(request):
            return JsonResponse({"ok": False, "error": "Permission denied"}, status=403)

        # Use the changelist queryset (respects filters/search) to get all matching lead IDs
        # We need to rebuild what the changelist would return to get proper filter handling
        try:
            cl = self.get_changelist_instance(request)
        except Exception:
            return JsonResponse({"ok": False, "error": "Could not build changelist"}, status=500)

        queryset = cl.queryset.values_list("id", flat=True)
        lead_ids = list(queryset)
        return JsonResponse({"ok": True, "lead_ids": lead_ids})

    def place_call_view(self, request, lead_id: int):
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)

        lead = self._visible_lead_for_request(request, lead_id)
        if not lead:
            return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)

        call_source = ""
        if "failedftdlead" in request.path:
            call_source = "failed_ftd"
        elif "customerloginlead" in request.path:
            call_source = "customer_login"
        elif lead.assigned_to_id:
            pending_lead_notification = Notification.objects.filter(
                user_id=lead.assigned_to_id,
                type="lead",
                action="call",
                is_cleared=False,
                reference_id=lead_id,
            ).first()
            if pending_lead_notification:
                call_source = pending_lead_notification.extra_data.get("call_source", "")

        pending_notification = Notification.objects.filter(
            user=request.user,
            type="lead",
            action="remark_pending",
            is_cleared=False
        ).first()
        if pending_notification:
            followup_url = self._reverse_url("call_followup_modal", args=[pending_notification.reference_id])
            return JsonResponse({
                "ok": False,
                "error": "Please complete previous call remark before placing a new call.",
                "blocked": True,
                "followup_url": followup_url,
            }, status=400)

        can_call, reason = can_user_place_call_for_lead(lead=lead, actor=request.user)
        if not can_call:
            return JsonResponse({"ok": False, "error": reason}, status=403)

        try:
            call = place_call_for_lead(lead=lead, actor=request.user, call_source=call_source)
        except (ValueError, PermissionError) as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)
        except CallingProviderError as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=502)
        except TimeoutError:
            return JsonResponse({"ok": False, "error": PROVIDER_TIMEOUT_MESSAGE}, status=502)

        return JsonResponse(
            {
                "ok": True,
                "lead_id": lead.id,
                "call_id": call.id,
                "ref_id": call.ref_id,
                "status": call.status,
                "message": call.remark,
                "lead_status": lead.status,
                "status_options": [{"value": value, "label": label} for value, label in LeadStatus.choices],
                "call_history": self._serialize_call_history(lead, request),
                "lead_meta": self._serialize_lead_meta(lead),
                "followup_url": self._reverse_url("call_followup", args=[lead.id]),
                "call_admin_url": reverse("admin:leads_leadcall_change", args=[call.id]),
            },
            status=200,
        )

    def send_sms_view(self, request, lead_id: int):
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        lead = self._visible_lead_for_request(request, lead_id)
        if not lead:
            return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)

        from .services.messaging import send_lead_sms
        ok, msg = send_lead_sms(lead=lead, actor=request.user, msg_type="whatsapp_support")
        if ok:
            return JsonResponse({"ok": True, "message": msg, "lead_id": lead.id}, status=200)
        else:
            return JsonResponse({"ok": False, "error": msg, "lead_id": lead.id}, status=400)


    def _visible_lead_for_followup(self, request, lead_id: int) -> Lead | None:
        lead = self._visible_lead_for_request(request, lead_id)
        if lead:
            return lead
        lead = Lead.objects.filter(id=lead_id).first()
        if lead:
            if LeadCall.objects.filter(lead_id=lead_id, agent=request.user).exists():
                return lead
        return None

    def call_followup_data_view(self, request, lead_id: int):
        if request.method != "GET":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)

        lead = self._visible_lead_for_followup(request, lead_id)
        if not lead:
            return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)

        return JsonResponse(
            {
                "ok": True,
                "lead_id": lead.id,
                "lead_status": lead.status,
                "status_options": [{"value": value, "label": label} for value, label in LeadStatus.choices],
                "call_history": self._serialize_call_history(lead, request),
                "lead_meta": self._serialize_lead_meta(lead),
                "view_only": True,
            },
            status=200,
        )

    def call_followup_modal_view(self, request, lead_id: int):
        if request.method != "GET":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)

        lead = self._visible_lead_for_followup(request, lead_id)
        if not lead:
            return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)

        pending_notification = Notification.objects.filter(
            user=request.user,
            type="lead",
            action="remark_pending",
            reference_id=lead_id,
            is_cleared=False
        ).first()

        call_id = None
        view_only = False
        if pending_notification:
            call = LeadCall.objects.filter(lead_id=lead_id, agent=request.user, remark_pending=True).order_by("-id").first()
            if call:
                call_id = call.id
                if not call.is_outgoing and lead.assigned_to_id != request.user.id:
                    view_only = True

        return JsonResponse(
            {
                "ok": True,
                "lead_id": lead.id,
                "call_id": call_id,
                "lead_status": lead.status,
                "status_options": [{"value": value, "label": label} for value, label in LeadStatus.choices],
                "call_history": self._serialize_call_history(lead, request),
                "lead_meta": self._serialize_lead_meta(lead),
                "followup_url": self._reverse_url("call_followup", args=[lead.id]),
                "max_reminder_dt": self._get_max_reminder_dt(lead, request.user),
                "view_only": view_only,
            },
            status=200,
        )

    def call_followup_view(self, request, lead_id: int):
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)

        lead = self._visible_lead_for_followup(request, lead_id)
        if not lead:
            return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)

        can_call, reason = can_user_place_call_for_lead(lead=lead, actor=request.user)
        if not can_call:
            return JsonResponse({"ok": False, "error": reason}, status=403)

        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({"ok": False, "error": "Invalid JSON payload"}, status=400)

        raw_call_id = payload.get("call_id")
        raw_status = str(payload.get("status") or "").strip()
        raw_remark = str(payload.get("remark") or "").strip()
        raw_reminder_at = payload.get("reminder_at")
        raw_reminder_note = str(payload.get("reminder_note") or "").strip()

        if not str(raw_call_id or "").isdigit():
            return JsonResponse({"ok": False, "error": "Invalid call id"}, status=400)
        call_id = int(raw_call_id)

        if not raw_remark:
            return JsonResponse({"ok": False, "error": "Call remark is required"}, status=400)

        valid_status_values = {value for value, _ in LeadStatus.choices}
        if raw_status not in valid_status_values:
            return JsonResponse({"ok": False, "error": "Invalid lead status"}, status=400)

        reminder_dt = None
        if raw_status == LeadStatus.FOLLOW_UP:
            if not raw_reminder_at:
                return JsonResponse({"ok": False, "error": "Reminder date and time is required for Follow Up status"}, status=400)
            reminder_dt = parse_datetime(str(raw_reminder_at))
            if not reminder_dt:
                return JsonResponse({"ok": False, "error": "Invalid reminder datetime"}, status=400)
            if timezone.is_naive(reminder_dt):
                reminder_dt = timezone.make_aware(reminder_dt, timezone.get_current_timezone())
            if reminder_dt <= timezone.now():
                return JsonResponse({"ok": False, "error": "Reminder time must be in the future."}, status=400)

        call = LeadCall.objects.filter(id=call_id, lead_id=lead.id).first()
        if not call:
            return JsonResponse({"ok": False, "error": "Call record not found"}, status=404)

        try:
            with transaction.atomic():
                old_status = lead.status
                if lead.status != raw_status:
                    lead.status = raw_status
                    lead.save(update_fields=["status", "updated_at"])
                    LeadActivity.objects.create(
                        lead=lead,
                        type=LeadActivityType.STATUS_CHANGE,
                        metadata={
                            "from_status": old_status,
                            "to_status": raw_status,
                            "source": "lead_call_followup_modal",
                        },
                        created_by=request.user,
                    )

                call.call_remark = raw_remark
                call.remark_pending = False
                call.save(update_fields=["call_remark", "remark_pending"])
                LeadActivity.objects.create(
                    lead=lead,
                    type=LeadActivityType.CALL,
                    metadata={
                        "event": "call_remark_added",
                        "call_id": call.id,
                        "source": "lead_call_followup_modal",
                    },
                    created_by=request.user,
                )

                from apps.notifications.services.notification_service import clear_remark_pending_notification
                clear_remark_pending_notification(user_id=request.user.id, lead_id=lead.id)

                notify_group(
                    group_name=f"agent_{request.user.id}",
                    payload={
                        "type": "remark_cleared",
                        "call_id": call.id,
                    },
                )
                if reminder_dt:
                    complete_active_reminders_for_user(lead=lead, actor=request.user)
                    create_lead_reminder(
                        lead=lead,
                        actor=request.user,
                        remind_at=reminder_dt,
                        note=raw_reminder_note,
                    )
        except ValueError as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)

        return JsonResponse(
            {
                "ok": True,
                "lead_status": lead.status,
                "call_history": self._serialize_call_history(lead, request),
            },
            status=200,
        )

    def _serialize_call_history(self, lead: Lead, request=None, *, limit: int = 20, viewer=None) -> list[dict]:
        calls = (
            LeadCall.objects.filter(lead_id=lead.id)
            .select_related("agent")
            .order_by("-placed_at", "-id")
        )
        calls = self._scope_history_for_viewer(
            calls, request, agent_field="agent", creator_field="agent", viewer=viewer
        )
        calls = calls[:limit]
        rows: list[dict] = []
        for call in calls:
            rows.append(
                {
                    "placed_at": timezone.localtime(call.placed_at).strftime("%Y-%m-%d %H:%M:%S"),
                    "agent_name": str(call.agent) if call.agent else "-",
                    "status": call.status or "-",
                    "outbound_sec": call.outbound_sec if call.outbound_sec is not None else "-",
                    "is_outgoing": call.is_outgoing,
                    "inbound_sec": call.inbound_sec if call.inbound_sec is not None else "-",
                    "call_remark": call.call_remark or "-",
                    "recording_url": call.recording_url or "",
                }
            )
        return rows

    def _serialize_lead_meta(self, lead: Lead) -> dict:
        return {
            "id": lead.lead_code,
            "name": lead.name or "-",
            "account_id": lead.ark_account_id or "-",
            "source": lead.source.name if lead.source_id and lead.source else "-",
            "language": lead.language.name if lead.language_id and lead.language else "-",
        }

    def _serialize_reminder_history(self, lead: Lead, request=None, *, limit: int = 50, viewer=None) -> list[dict]:
        reminders = (
            LeadReminder.objects.filter(lead_id=lead.id)
            .select_related("created_by")
            .order_by("-remind_at", "-id")
        )
        reminders = self._scope_history_for_viewer(
            reminders, request, agent_field="created_by", creator_field="created_by", viewer=viewer
        )
        reminders = reminders[:limit]
        rows: list[dict] = []
        for reminder in reminders:
            state = "Pending"
            if reminder.is_completed:
                state = "Completed"
            elif reminder.is_triggered:
                state = "Triggered"
            rows.append(
                {
                    "remind_at": timezone.localtime(reminder.remind_at).strftime("%Y-%m-%d %H:%M:%S"),
                    "created_by": str(reminder.created_by),
                    "note": reminder.note or "-",
                    "state": state,
                    "triggered_at": timezone.localtime(reminder.triggered_at).strftime("%Y-%m-%d %H:%M:%S")
                    if reminder.triggered_at
                    else "-",
                    "completed_at": timezone.localtime(reminder.completed_at).strftime("%Y-%m-%d %H:%M:%S")
                    if reminder.completed_at
                    else "-",
                }
            )
        return rows

    @admin.display(description="ID", ordering="id")
    def lead_id_display(self, obj: Lead) -> str:
        return obj.lead_code

    @admin.display(description="Account ID", ordering="ark_account_id")
    def account_id_display(self, obj: Lead) -> str:
        return obj.ark_account_id or "-"

    @admin.display(description="Account Open Date", ordering="account_open_date")
    def account_open_date_display(self, obj: Lead) -> str:
        if not obj.account_open_date:
            return "-"
        return timezone.localtime(obj.account_open_date).strftime("%Y-%m-%d %H:%M:%S")

    @admin.display(description="Lead Assigned To", ordering="assigned_to__name")
    def lead_assigned_to_display(self, obj: Lead) -> str:
        if obj.assigned_to_id:
            return str(obj.assigned_to)
        return "-"

    @admin.display(description="Team", ordering="assigned_team__name")
    def team_display(self, obj: Lead) -> str:
        if obj.assigned_team_id and obj.assigned_team:
            return obj.assigned_team.name
        try:
            if obj.assigned_to_id and obj.assigned_to.agent_profile.team:
                return obj.assigned_to.agent_profile.team.name
        except (AttributeError, TypeError):
            pass
        return "-"

    @admin.display(description="Team Leader")
    def team_leader_display(self, obj: Lead) -> str:
        if not obj.assigned_to_id:
            return "-"
        try:
            team = obj.assigned_to.agent_profile.team
            if not team:
                return "-"
            leaders = team.team_leaders.all()
            if not leaders:
                return "-"
            return ", ".join(str(leader) for leader in leaders)
        except (AttributeError, TypeError):
            return "-"

    @admin.display(description="Previous Agent", ordering="_previous_agent_name")
    def previous_agent_display(self, obj: Lead) -> str:
        name = getattr(obj, "_previous_agent_name", None)
        if name:
            return str(name)
        return "-"

    @admin.display(description="Assignment Rule", ordering="_active_rule_name")
    def active_assignment_rule_display(self, obj: Lead) -> str:
        rule_name = str(getattr(obj, "_active_rule_name", "") or "").strip()
        if rule_name:
            return rule_name
        rule_id = getattr(obj, "_active_rule_id", None)
        if rule_id:
            return f"Rule #{rule_id}"
        return "-"

    @admin.display(description="Assignable", ordering="is_assignable")
    def is_assignable_display(self, obj: Lead) -> str:
        return "Yes" if obj.is_assignable else "No"

    @admin.display(description="Creation Date", ordering="created_at")
    def creation_date_display(self, obj: Lead) -> str:
        return timezone.localtime(obj.created_at).strftime("%Y-%m-%d %H:%M:%S")

    @admin.display(description="Assignment Date", ordering="_active_assignment_assigned_at")
    def assignment_date_display(self, obj: Lead) -> str:
        assigned_at = getattr(obj, "_active_assignment_assigned_at", None)
        if not assigned_at:
            return "-"
        return timezone.localtime(assigned_at).strftime("%Y-%m-%d %H:%M:%S")

    @admin.display(description="1st Call Time Diff", ordering="_first_connected_call_at")
    def first_call_time_diff_display(self, obj: Lead) -> str:
        assigned_at = getattr(obj, "_active_assignment_assigned_at", None)
        first_call_at = getattr(obj, "_first_connected_call_at", None)
        return format_call_time_diff(assigned_at, first_call_at)

    @admin.display(description="No of Call Attempts", ordering="_call_attempts")
    def call_attempts_display(self, obj: Lead) -> str:
        attempts = int(getattr(obj, "_call_attempts", 0) or 0)
        history_url = self._reverse_url("call_followup_data", args=[obj.id])
        return format_html(
            '<button type="button" class="smartflo-call-attempts-btn js-smartflo-call-history-btn" data-history-url="{}" title="View call history">{}</button>',
            history_url,
            attempts,
        )

    @admin.display(description="FTD Amount", ordering="ftd_amount")
    def ftd_amount_display(self, obj: Lead) -> str:
        if obj.ftd_amount is None:
            return "-"
        return f"{obj.ftd_amount:.2f}"

    @admin.display(description="FTD Date", ordering="ftd_date")
    def ftd_date_display(self, obj: Lead) -> str:
        if not obj.ftd_date:
            return "-"
        return timezone.localtime(obj.ftd_date).strftime("%Y-%m-%d %I:%M %p")

    @admin.display(description="Last Called At", ordering="_last_called_at")
    def last_called_at_display(self, obj: Lead) -> str:
        last_call = getattr(obj, "_last_called_at", None)
        if not last_call:
            return "-"
        return timezone.localtime(last_call).strftime("%Y-%m-%d %H:%M:%S")

    @admin.display(description="Remark (Latest)", ordering="_latest_call_remark")
    def latest_remark_display(self, obj: Lead) -> str:
        remark = str(getattr(obj, "_latest_call_remark", "") or "").strip()
        return remark or "-"

    @admin.display(description="Reminder")
    def reminder_action(self, obj: Lead) -> str:
        # Show reminder icon for any user who can see the lead in the list:
        # superuser, manager/TL, or agent (leads filtered to their assigned ones by queryset).
        has_access = bool(getattr(obj, "_viewer_is_admin", False)) or bool(getattr(obj, "_viewer_is_manager_or_tl", False))
        if not has_access:
            # Agents see their own assigned leads via queryset filtering.
            request = getattr(self, "request", None)
            has_access = self._is_agent(request) if request else False
        if not has_access:
            return "-"
        list_url = self._reverse_url("reminders", args=[obj.id])
        delete_url_template = self._reverse_url("reminder_delete", args=[obj.id, 0])
        return format_html(
            '<button type="button" '
            'class="button js-lead-reminder-btn" '
            'data-reminder-list-url="{}" '
            'data-reminder-delete-template="{}" '
            'title="Lead reminders" '
            'aria-label="Lead reminders">⏰</button>',
            list_url,
            delete_url_template.replace("/0/delete/", "/__id__/delete/"),
        )

    @admin.display(description="Call")
    def call_action(self, obj: Lead) -> str:
        toast_config = self._get_call_toast_config()
        icon = (
            '<svg aria-hidden="true" viewBox="0 0 16 16" class="smartflo-call__icon">'
            '<path d="M3.654 1.328a.678.678 0 0 1 .737-.168l2.522 1.01a.678.678 0 0 1 .39.49l.43 2.39a.678.678 0 0 1-.188.605L6.39 6.81a11.725 11.725 0 0 0 2.8 2.8l1.154-1.154a.678.678 0 0 1 .605-.188l2.39.43a.678.678 0 0 1 .49.39l1.01 2.522a.678.678 0 0 1-.168.737l-1.08 1.08c-.685.685-1.726.94-2.667.64-2.386-.764-4.655-2.56-6.548-4.452C2.484 7.722.688 5.453-.076 3.067c-.3-.94-.045-1.982.64-2.667z"/>'
            "</svg>"
        )
        viewer_can_call_role = bool(getattr(obj, "_viewer_can_call_role", False))
        viewer_has_agent_profile = bool(getattr(obj, "_viewer_has_agent_profile", False))
        if not viewer_can_call_role:
            return format_html(
                '<button type="button" class="button js-smartflo-call-btn is-disabled" disabled title="You do not have permission to place a call for this lead">{}</button>',
                format_html(icon),
            )
        if not viewer_has_agent_profile:
            return format_html(
                '<button type="button" class="button js-smartflo-call-btn is-disabled" disabled title="Your account needs an Agent Profile with mobile number to place calls">{}</button>',
                format_html(icon),
            )
        url = self._reverse_url("place_call", args=[obj.id])
        return format_html(
            '<button '
            'type="button" '
            'class="button js-smartflo-call-btn" '
            'data-url="{}" '
            'data-toast-position="{}" '
            'data-toast-delay-ms="{}" '
            'data-toast-max-stack="{}" '
            'title="Place call" '
            'aria-label="Place call">'
            "{}"
            "</button>",
            url,
            toast_config["position"],
            toast_config["delay_ms"],
            toast_config["max_stack"],
            format_html(icon),
        )

    @admin.display(description="Msg")
    def msg_action(self, obj: Lead) -> str:
        toast_config = self._get_call_toast_config()
        icon = (
            '<svg aria-hidden="true" viewBox="0 0 16 16" class="lead-msg__icon" fill="currentColor">'
            '<path d="M14 1a1 1 0 0 1 1 1v8a1 1 0 0 1-1 1H4.414A1 1 0 0 0 3.707 11.293L1 14V2a1 1 0 0 1 1-1h12zM2 0a2 2 0 0 0-2 2v12.793a.5.5 0 0 0 .854.353l2.853-2.853A.5.5 0 0 1 4.06 12H14a2 2 0 0 0 2-2V2a2 2 0 0 0-2-2H2z"/>'
            "</svg>"
        )
        if not obj.mobile:
            return format_html(
                '<button type="button" class="button js-lead-msg-btn is-disabled" disabled title="Lead does not have a mobile number">{}</button>',
                format_html(icon),
            )
        url = self._reverse_url("send_sms", args=[obj.id])
        return format_html(
            '<button '
            'type="button" '
            'class="button js-lead-msg-btn" '
            'data-url="{}" '
            'data-toast-position="{}" '
            'data-toast-delay-ms="{}" '
            'data-toast-max-stack="{}" '
            'title="Send SMS / WhatsApp" '
            'aria-label="Send SMS / WhatsApp">'
            "{}"
            "</button>",
            url,
            toast_config["position"],
            toast_config["delay_ms"],
            toast_config["max_stack"],
            format_html(icon),
        )


    def _get_call_toast_config(self) -> dict:
        configured = getattr(settings, "ADMIN_TOAST", {}) or {}
        position = str(configured.get("position", CALL_TOAST_DEFAULTS["position"])).strip().lower()
        if position not in CALL_TOAST_POSITIONS:
            position = CALL_TOAST_DEFAULTS["position"]
        try:
            delay_ms = int(configured.get("delay_ms", CALL_TOAST_DEFAULTS["delay_ms"]))
        except (TypeError, ValueError):
            delay_ms = CALL_TOAST_DEFAULTS["delay_ms"]
        try:
            max_stack = int(configured.get("max_stack", CALL_TOAST_DEFAULTS["max_stack"]))
        except (TypeError, ValueError):
            max_stack = CALL_TOAST_DEFAULTS["max_stack"]

        return {
            "position": position,
            "delay_ms": max(1000, min(delay_ms, 60000)),
            "max_stack": max(1, min(max_stack, 10)),
        }

    @admin.display(description="Lead ID")
    def lead_reference(self, obj: Lead) -> str:
        if not obj or not obj.pk:
            return "-"
        return obj.lead_code

    @admin.display(description="Webhook Events")
    def webhook_events_link(self, obj: Lead) -> str:
        if not obj or not obj.pk:
            return "-"
        base_url = reverse("admin:integrations_webhookevent_changelist")
        query = urlencode({"lead_id": obj.id})
        return format_html('<a href="{}?{}">View webhook events for this lead</a>', base_url, query)

    @admin.display(description="Lead Call History")
    def call_history_table(self, obj: Lead) -> str:
        if not obj or not obj.pk:
            return "-"
        rows = self._serialize_call_history(obj, request=None, viewer=obj, limit=30)
        if not rows:
            return "No calls yet."

        html_rows = []
        for row in rows:
            recording_url = str(row.get("recording_url") or "").strip()
            if recording_url:
                recording_value = format_html(
                    '<details class="group">'
                    '<summary class="cursor-pointer text-primary-600 dark:text-primary-500 font-medium">Play</summary>'
                    '<audio class="mt-2 w-56" controls preload="none" src="{}"></audio>'
                    "</details>",
                    reverse('audio-proxy') + '?url=' + recording_url,
                )
            else:
                recording_value = "-"
            html_rows.append(
                (
                    row.get("placed_at") or "-",
                    row.get("agent_name") or "-",
                    row.get("status") or "-",
                    "Outbound" if row.get("is_outgoing", True) else "Inbound",
                    row.get("outbound_sec") if row.get("outbound_sec") is not None else "-",
                    row.get("inbound_sec") if row.get("inbound_sec") is not None else "-",
                    row.get("call_remark") or "-",
                    recording_value,
                )
            )

        body = format_html_join(
            "",
            "<tr>"
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            "</tr>",
            html_rows,
        )
        return format_html(
            '<div class="overflow-x-auto border border-base-200 rounded-default shadow-xs dark:border-base-800">'
            '<table class="w-full border-spacing-none border-separate text-xs">'
            '<thead class="text-base-900 dark:text-base-100">'
            '<tr class="bg-base-50 dark:bg-white/[.02]">'
            '<th class="px-3 py-2 text-left">Last Call Time</th>'
            '<th class="px-3 py-2 text-left">Agent</th>'
            '<th class="px-3 py-2 text-left">Status</th>'
            '<th class="px-3 py-2 text-left">Direction</th>'
            '<th class="px-3 py-2 text-left">Outbound Sec</th>'
            '<th class="px-3 py-2 text-left">Inbound Sec</th>'
            '<th class="px-3 py-2 text-left">Call Remark</th>'
            '<th class="px-3 py-2 text-left">Recording</th>'
            "</tr></thead>"
            "<tbody>{}</tbody>"
            "</table></div>",
            body,
        )

    @admin.display(description="Lead Reminder History")
    def reminder_history_table(self, obj: Lead) -> str:
        has_access = bool(getattr(obj, "_viewer_is_admin", False)) or bool(
            getattr(obj, "_viewer_is_manager_or_tl", False)
        )
        if not has_access:
            return "-"
        if not obj or not obj.pk:
            return "-"
        rows = self._serialize_reminder_history(obj, request=None, viewer=obj, limit=50)
        if not rows:
            return "No reminders yet."

        body = format_html_join(
            "",
            "<tr>"
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            '<td class="px-3 py-2 border-t border-base-100 dark:border-base-800">{}</td>'
            "</tr>",
            (
                (
                    row.get("remind_at") or "-",
                    row.get("created_by") or "-",
                    row.get("note") or "-",
                    row.get("state") or "-",
                    row.get("triggered_at") or "-",
                    row.get("completed_at") or "-",
                )
                for row in rows
            ),
        )
        return format_html(
            '<div class="overflow-x-auto border border-base-200 rounded-default shadow-xs dark:border-base-800">'
            '<table class="w-full border-spacing-none border-separate text-xs">'
            '<thead class="text-base-900 dark:text-base-100">'
            '<tr class="bg-base-50 dark:bg-white/[.02]">'
            '<th class="px-3 py-2 text-left">Remind At</th>'
            '<th class="px-3 py-2 text-left">Created By</th>'
            '<th class="px-3 py-2 text-left">Note</th>'
            '<th class="px-3 py-2 text-left">State</th>'
            '<th class="px-3 py-2 text-left">Triggered At</th>'
            '<th class="px-3 py-2 text-left">Completed At</th>'
            "</tr></thead>"
            "<tbody>{}</tbody>"
            "</table></div>",
            body,
        )

    @admin.display(description="Webhook Events (By Mobile)")
    def webhook_events_table(self, obj: Lead) -> str:
        if not obj or not obj.pk:
            return "-"
        events = list(
            WebhookEvent.objects.filter(mobile_number=obj.mobile)
            .only("id", "lead_source", "external_event_id", "status", "received_at", "processed_at", "payload")
            .order_by("-received_at")
        )
        if not events:
            return "No webhook events found for this lead mobile."

        rows = []
        for event in events:
            event_url = reverse("admin:integrations_webhookevent_change", args=[event.id])
            payload_text = json.dumps(event.payload or {}, ensure_ascii=False, indent=2, sort_keys=True)
            payload_preview = format_html(
                '<details class="group">'
                '<summary class="cursor-pointer font-medium text-primary-600 dark:text-primary-500">View payload</summary>'
                '<pre class="bg-base-50 border border-base-200 mt-2 max-h-80 overflow-auto p-3 rounded-default text-xs '
                'dark:bg-white/[.02] dark:border-base-800">{}</pre>'
                "</details>",
                payload_text,
            )
            status_chip = format_html(
                '<span class="inline-block font-semibold rounded-default text-[11px] uppercase whitespace-nowrap '
                'bg-base-100 text-base-700 dark:bg-base-500/20 dark:text-base-200 px-2 py-1">{}</span>',
                event.status,
            )
            rows.append(
                (
                    event_url,
                    event.id,
                    event.lead_source or "-",
                    event.external_event_id or "-",
                    status_chip,
                    timezone.localtime(event.received_at).strftime("%Y-%m-%d %H:%M:%S"),
                    timezone.localtime(event.processed_at).strftime("%Y-%m-%d %H:%M:%S") if event.processed_at else "-",
                    payload_preview,
                )
            )

        body = format_html_join(
            "",
            '<tr class="block border border-base-200 mb-3 rounded-default shadow-xs lg:table-row lg:border-none '
            'lg:mb-0 lg:shadow-none dark:border-base-800">'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">'
            '<a href="{}">{}</a></td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            "</tr>",
            rows,
        )
        return format_html(
            '<div class="overflow-x-auto border border-base-200 rounded-default shadow-xs dark:border-base-800">'
            '<table class="w-full border-spacing-none border-separate">'
            '<thead class="hidden lg:table-header-group text-base-900 dark:text-base-100">'
            '<tr class="bg-base-50 dark:bg-white/[.02]">'
            '<th class="px-3 py-2 text-left">ID</th>'
            '<th class="px-3 py-2 text-left">Lead Source</th>'
            '<th class="px-3 py-2 text-left">External Event ID</th>'
            '<th class="px-3 py-2 text-left">Status</th>'
            '<th class="px-3 py-2 text-left">Received</th>'
            '<th class="px-3 py-2 text-left">Processed</th>'
            '<th class="px-3 py-2 text-left">Payload</th>'
            "</tr></thead>"
            "<tbody>{}</tbody>"
            "</table></div>",
            body,
        )


@admin.register(AssignmentRule)
class AssignmentRuleAdmin(ModelAdmin):
    form = AssignmentRuleAdminForm
    list_display = (
        "name",
        "source_display",
        "grade",
        "fallback_grade",
        "use_for_new_leads",
        "rollover_after_days",
        "rollover_grade",
        "rollover_make_unassignable",
        "is_active",
        "updated_at",
    )
    list_filter = ("grade", "is_active", "sources")
    search_fields = ("name", "sources__name")
    autocomplete_fields = ("sources",)
    fieldsets = (
        (
            None,
            {
                "fields": (
                    "name",
                    "sources",
                    "grade",
                    "fallback_grade",
                    "use_for_new_leads",
                    "rollover_after_days",
                    "rollover_grade",
                    "rollover_make_unassignable",
                    "dynamic_filters",
                    "is_active",
                )
            },
        ),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("sources")

    @admin.display(description="Sources")
    def source_display(self, obj: AssignmentRule) -> str:
        names = list(obj.sources.values_list("name", flat=True).order_by("name"))
        if names:
            return ", ".join(names)
        return "-"

@admin.register(LeadAssignment)
class LeadAssignmentAdmin(ModelAdmin):
    form = LeadAssignmentAdminForm
    list_display = ("lead", "agent", "is_active", "assigned_at", "unassigned_at", "visible_from")
    list_filter_submit = True
    list_filter = (
        "is_active",
        ("lead", AutocompleteSelectFilter),
        ("agent", AutocompleteSelectFilter),
        ("rule", AutocompleteSelectFilter),
        AssignedAtPeriodFilter,
        ("assigned_at", RangeDateTimeFilter),
    )
    search_fields = ("=lead__id", "agent__email", "agent__name")
    autocomplete_fields = ("lead", "agent")

    def get_search_results(self, request, queryset, search_term):
        queryset, use_distinct = super().get_search_results(request, queryset, search_term)
        lead_id = _extract_lead_id(search_term)
        if lead_id is not None:
            queryset = (queryset | self.get_queryset(request).filter(lead_id=lead_id)).distinct()
            use_distinct = True
        return queryset, use_distinct

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "agents-by-lead/",
                self.admin_site.admin_view(self.agents_by_lead_view),
                name="leads_leadassignment_agents_by_lead",
            )
        ]
        return custom_urls + urls

    def agents_by_lead_view(self, request):
        raw_lead = request.GET.get("lead_id")
        try:
            lead_id = int(raw_lead)
        except (TypeError, ValueError):
            lead_id = None
        lead = Lead.objects.select_related("assigned_team").filter(id=lead_id).first() if lead_id else None
        team_id = lead.assigned_team_id if lead else None
        agents = _agents_for_team_queryset(team_id)
        return JsonResponse({"results": _agent_option_payload(agents)})

    @transaction.atomic
    def save_model(self, request, obj, form, change):
        previous = None
        previous_agent_id = None
        previous_lead_id = None
        if change and obj.pk:
            previous = LeadAssignment.objects.filter(pk=obj.pk).select_related("lead", "agent").first()
            if previous:
                previous_agent_id = previous.agent_id
                previous_lead_id = previous.lead_id

        # Preserve assignment history: when editing an existing assignment and changing
        # lead/agent, close current row and create a new active assignment row.
        if previous and (previous.lead_id != obj.lead_id or previous.agent_id != obj.agent_id):
            now = timezone.now()
            if previous.is_active:
                previous.is_active = False
                previous.unassigned_at = now
                previous.save(update_fields=["is_active", "unassigned_at"])

            obj.pk = None
            obj.id = None
            obj.is_active = True
            obj.unassigned_at = None
            if not obj.visible_from:
                obj.visible_from = now

        if obj.is_active and obj.unassigned_at is not None:
            obj.unassigned_at = None

        super().save_model(request, obj, form, change)

        if previous_agent_id and previous_lead_id and (
            previous_agent_id != obj.agent_id or previous_lead_id != obj.lead_id
        ):
            transaction.on_commit(
                lambda lead_id=previous_lead_id, user_id=previous_agent_id: clear_agent_lead_workload(
                    lead_id=lead_id,
                    agent_id=user_id,
                )
            )

        if obj.is_active:
            if not obj.rule_id:
                matched_rule = _resolve_rule_for_lead_and_agent(lead=obj.lead, agent_user_id=obj.agent_id)
                if matched_rule:
                    obj.rule = matched_rule
                    obj.save(update_fields=["rule"])
            LeadAssignment.objects.filter(lead=obj.lead, is_active=True).exclude(pk=obj.pk).update(
                is_active=False,
                unassigned_at=timezone.now(),
            )
            try:
                assigned_team = obj.agent.agent_profile.team
            except ObjectDoesNotExist:
                assigned_team = None
            obj.lead.assigned_to = obj.agent
            obj.lead.assigned_team = assigned_team
            obj.lead.save(update_fields=["assigned_to", "assigned_team", "updated_at"])
            transaction.on_commit(lambda lead_id=obj.lead_id, user_id=obj.agent_id: create_lead_call_notification(user_id=user_id, lead_id=lead_id))
            return

        replacement = (
            LeadAssignment.objects.filter(lead=obj.lead, is_active=True)
            .exclude(pk=obj.pk)
            .select_related("agent", "agent__agent_profile")
            .order_by("-assigned_at")
            .first()
        )
        if replacement:
            try:
                replacement_team = replacement.agent.agent_profile.team
            except ObjectDoesNotExist:
                replacement_team = None
            obj.lead.assigned_to = replacement.agent
            obj.lead.assigned_team = replacement_team
        else:
            obj.lead.assigned_to = None
            obj.lead.assigned_team = None
        obj.lead.save(update_fields=["assigned_to", "assigned_team", "updated_at"])
        if previous_agent_id and previous_lead_id:
            transaction.on_commit(
                lambda lead_id=previous_lead_id, user_id=previous_agent_id: clear_agent_lead_workload(
                    lead_id=lead_id,
                    agent_id=user_id,
                )
            )


@admin.register(LeadActivity)
class LeadActivityAdmin(ModelAdmin):
    list_display = ("lead", "type", "created_by", "created_at")
    list_filter = ("type",)
    search_fields = ("=lead__id",)
    autocomplete_fields = ("lead", "created_by")
    readonly_fields = ("lead", "type", "metadata", "created_by", "created_at")

    def get_search_results(self, request, queryset, search_term):
        queryset, use_distinct = super().get_search_results(request, queryset, search_term)
        lead_id = _extract_lead_id(search_term)
        if lead_id is not None:
            queryset = (queryset | self.get_queryset(request).filter(lead_id=lead_id)).distinct()
            use_distinct = True
        return queryset, use_distinct

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


# -----------------------------------------------------------------------------
# Role-scoped queryset mixin for LeadCall and LeadReminder admins
# -----------------------------------------------------------------------------


class _RoleScopedQuerysetMixin:
    """Mixin providing role-based queryset filtering for lead-related admins."""

    MANAGER_GROUP_NAMES = ("Manager", "Manager Group")
    TEAM_LEADER_GROUP_NAMES = ("Team Leader", "Team Leader Group")
    AGENT_GROUP_NAMES = ("Agent", "Agent Group")

    def _is_group_member(self, request, group_names: list[str] | tuple[str, ...]) -> bool:
        return request.user.groups.filter(name__in=group_names).exists()

    def _is_other_role(self, request) -> bool:
        user = getattr(request, "user", None)
        return is_other_role(user)

    def _is_agent(self, request) -> bool:
        return self._is_group_member(request, self.AGENT_GROUP_NAMES)

    def _is_manager_or_team_leader(self, request) -> bool:
        return self._is_group_member(
            request,
            (*self.MANAGER_GROUP_NAMES, *self.TEAM_LEADER_GROUP_NAMES),
        )

    def _is_manager(self, request) -> bool:
        return self._is_group_member(request, self.MANAGER_GROUP_NAMES)

    def _is_team_leader(self, request) -> bool:
        return self._is_group_member(request, self.TEAM_LEADER_GROUP_NAMES)

    def _is_backend_read(self, request) -> bool:
        return self._is_other_role(request)

    def _is_backend_write(self, request) -> bool:
        return self._is_other_role(request) and request.user.has_perm("leads.change_lead")

    def _team_scope_q(self, request) -> models.Q:
        return models.Q(lead__assigned_team__managers__id=request.user.id) | models.Q(
            lead__assigned_team__team_leaders__id=request.user.id
        )

    def _get_role_scoped_queryset(self, request, queryset):
        """Apply role-based filtering to queryset. Subclasses override lead_filter."""
        if request.user.is_superuser or self._is_other_role(request):
            return queryset

        is_manager_or_tl = self._is_manager(request) or self._is_team_leader(request)
        is_agent = self._is_agent(request)

        # Build base conditions: team scope + own records
        conditions = []

        if is_manager_or_tl:
            conditions.append(self._team_scope_q(request))

        # Always include own records (calls placed, reminders created)
        own_q = self._get_own_records_q(request)
        if own_q:
            conditions.append(own_q)

        if not conditions:
            return queryset.none()

        combined = conditions[0]
        for condition in conditions[1:]:
            combined |= condition
        return queryset.filter(combined).distinct()

    def _get_own_records_q(self, request) -> models.Q | None:
        """Override in subclass to filter records the user owns directly."""
        raise NotImplementedError


@admin.register(LeadReminder)
class LeadReminderAdmin(_RoleScopedQuerysetMixin, ModelAdmin):
    list_display = (
        "id",
        "lead",
        "created_by",
        "remind_at",
        "is_triggered",
        "triggered_at",
        "is_completed",
        "completed_at",
        "created_at",
    )
    list_filter_submit = True
    list_filter = (
        "is_triggered",
        "is_completed",
        ("created_by", AutocompleteSelectFilter),
        ("lead", AutocompleteSelectFilter),
        RemindAtPeriodFilter,
        ("remind_at", RangeDateTimeFilter),
    )
    search_fields = ("=lead__id", "created_by__email", "created_by__name", "note")
    autocomplete_fields = ("lead", "created_by")
    readonly_fields = ("created_at", "updated_at")

    def has_view_permission(self, request, obj=None):
        if request.user.is_superuser:
            return True
        if request.user.has_perm("leads.view_leadreminder"):
            return True
        return self._is_group_member(
            request,
            (*self.MANAGER_GROUP_NAMES, *self.TEAM_LEADER_GROUP_NAMES, *self.AGENT_GROUP_NAMES),
        )

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        if request.user.is_superuser:
            return True
        return False

    def get_queryset(self, request):
        queryset = super().get_queryset(request).select_related("lead", "created_by")
        return self._get_role_scoped_queryset(request, queryset)

    def _get_own_records_q(self, request):
        return models.Q(created_by=request.user)

    def get_search_results(self, request, queryset, search_term):
        queryset, use_distinct = super().get_search_results(request, queryset, search_term)
        lead_id = _extract_lead_id(search_term)
        if lead_id is not None:
            queryset = (queryset | self.get_queryset(request).filter(lead_id=lead_id)).distinct()
            use_distinct = True
        return queryset, use_distinct


@admin.register(LeadCall)
class LeadCallAdmin(UserColumnPreferenceMixin, _RoleScopedQuerysetMixin, ModelAdmin):
    preference_scope = "leads.leadcall"
    list_before_template = None
    form = LeadCallAdminForm
    list_display = (
        "id",
        "lead",
        "agent",
        "vendor",
        "status",
        "is_outgoing",
        "outbound_sec",
        "inbound_sec",
        "is_read_by_auditor",
        "is_auditor_commented",
        "is_team_leader_commented",
        "is_manager_commented",
        "is_superadmin_commented",
        "call_remark",
        "ref_id",
        "call_id",
        "recording_action",
        "placed_at",
        "ended_at",
    )
    actions = ["export_to_csv"]
    list_filter_submit = True
    list_filter = (
        "vendor",
        "status",
        "is_outgoing",
        "call_connected",
        "remark_pending",
        "is_read_by_auditor",
        "is_auditor_commented",
        "is_team_leader_commented",
        "is_manager_commented",
        "is_superadmin_commented",
        ("lead", AutocompleteSelectFilter),
        ("agent", AutocompleteSelectFilter),
        "call_source",
        "ended_at",
        "fetch_retry_count",
        "last_fetched_at",
        PlacedAtPeriodFilter,
        ("placed_at", RangeDateTimeFilter),
    )
    search_fields = ("=lead__id", "agent__email", "agent__name", "ref_id", "call_id")
    autocomplete_fields = ("lead", "agent")
    readonly_fields = ("placed_at", "recording_preview")
    exclude = ("agent_number", "caller_id", "destination_number", "recording_url")

    def _reverse_url(self, name: str, *args, **kwargs):
        info = self.model._meta.app_label, self.model._meta.model_name
        return reverse(f"admin:{info[0]}_{info[1]}_{name}", *args, **kwargs)

    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context["lead_call_export_url"] = (
            self._reverse_url("export")
            if request.user.has_perm("leads.view_leadcall")
            else None
        )
        extra_context["lead_call_changelist_base_url"] = self._reverse_url("changelist")
        return super().changelist_view(request, extra_context=extra_context)

    def has_view_permission(self, request, obj=None):
        return request.user.has_perm("leads.view_leadcall")

    def has_module_permission(self, request):
        return request.user.has_perm("leads.view_leadcall")

    def get_model_perms(self, request):
        can_view = request.user.has_perm("leads.view_leadcall")
        if not can_view:
            return {"add": False, "change": False, "delete": False, "view": False}
        return super().get_model_perms(request)

    def get_queryset(self, request):
        queryset = super().get_queryset(request).select_related("lead", "agent")
        return self._get_role_scoped_queryset(request, queryset)

    def _get_own_records_q(self, request):
        return models.Q(agent=request.user)

    def _is_limited_editor(self, request) -> bool:
        if request.user.is_superuser or self._is_other_role(request) or request.user.has_perm("leads.change_lead"):
            return False
        return request.user.groups.filter(name__in=["Agent", "Team Leader", "Manager"]).exists()

    def get_readonly_fields(self, request, obj=None):
        base = list(super().get_readonly_fields(request, obj))
        if not self._is_limited_editor(request):
            return tuple(base)

        editable = {"call_remark"}
        for field in self.model._meta.fields:
            if field.name not in editable and field.name not in base:
                base.append(field.name)
        if "recording_preview" not in base:
            base.append("recording_preview")
        return tuple(base)

    def get_fields(self, request, obj=None):
        fields = list(super().get_fields(request, obj))
        return [
            field
            for field in fields
            if field not in {"agent_number", "caller_id", "destination_number", "recording_url"}
        ]

    def get_search_results(self, request, queryset, search_term):
        queryset, use_distinct = super().get_search_results(request, queryset, search_term)
        lead_id = _extract_lead_id(search_term)
        if lead_id is not None:
            queryset = (queryset | self.model.objects.filter(lead_id=lead_id)).distinct()
            use_distinct = True
        return queryset, use_distinct

    @admin.display(description="Recording")
    def recording_action(self, obj: LeadCall) -> str:
        if not obj.recording_url:
            return "-"
        proxy_url = reverse("audio-proxy") + "?url=" + obj.recording_url
        return format_html(
            '<div class="flex flex-col gap-1.5 lead-call-audit-wrap" data-call-id="{}">'
            '<details class="group">'
            '<summary class="cursor-pointer text-primary-600 dark:text-primary-500 font-medium text-xs">Play Recording</summary>'
            '<audio class="mt-2 w-56 lead-call-audio-player" controls preload="none" src="{}" data-call-id="{}"></audio>'
            '</details>'
            '<button type="button" class="lead-call-comment-btn inline-flex items-center gap-1 text-xs text-primary-600 hover:text-primary-700 font-medium" data-call-id="{}">'
            '<svg class="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M7 8h10M7 12h4m1 8l-4-4H5a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v8a2 2 0 01-2 2h-3l-4 4z"></path></svg>'
            'Comments'
            '</button>'
            '</div>',
            obj.id,
            proxy_url,
            obj.id,
            obj.id,
        )

    @admin.display(description="Recording")
    def recording_preview(self, obj: LeadCall) -> str:
        return self.recording_action(obj)

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "export/",
                self.admin_site.admin_view(self.export_calls_view),
                name="leads_leadcall_export",
            ),
            path(
                "<path:object_id>/mark-read/",
                self.admin_site.admin_view(self.mark_read_view),
                name="leads_leadcall_mark_read",
            ),
            path(
                "<path:object_id>/audit-comment/",
                self.admin_site.admin_view(self.audit_comment_view),
                name="leads_leadcall_audit_comment",
            ),
            path(
                "<path:object_id>/audit-comments-list/",
                self.admin_site.admin_view(self.audit_comments_list_view),
                name="leads_leadcall_audit_comments_list",
            ),
        ]
        return custom_urls + urls

    def export_calls_view(self, request):
        """Stream lead calls as CSV respecting current filters and role permissions."""
        if not (
            request.user.is_superuser
            or self._is_other_role(request)
            or request.user.has_perm("leads.view_leadcall")
        ):
            return JsonResponse({"ok": False, "error": "Permission denied"}, status=403)

        selected_ids = [int(v) for v in request.GET.getlist("e") if v.isdigit()]

        headers = [
            "Call ID", "Lead Code", "Lead Name", "Account ID", "Agent", "Vendor",
            "Status", "Direction", "Outbound Sec", "Inbound Sec",
            "Call Connected", "Call Remark", "Call Source", "Ref ID", "Unique Call ID",
            "Placed At", "Ended At", "Read By Auditor", "Auditor Commented",
            "Team Leader Commented", "Manager Commented", "Superadmin Commented"
        ]

        chunk_size = 1000
        flush_every = 500

        if selected_ids:
            queryset = self.get_queryset(request).filter(id__in=selected_ids)
        else:
            cl = self.get_changelist_instance(request)
            queryset = cl.get_queryset(request)

        def row_iter():
            yield "\ufeff"
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(headers)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)

            rows_in_buffer = 0
            for call in queryset.iterator(chunk_size=chunk_size):
                lead_code = call.lead.lead_code if call.lead else "-"
                lead_name = call.lead.name if (call.lead and call.lead.name) else "-"
                account_id = call.lead.ark_account_id if (call.lead and call.lead.ark_account_id) else "-"
                agent_name = (call.agent.name or call.agent.email) if call.agent else "-"
                placed_str = timezone.localtime(call.placed_at).strftime("%Y-%m-%d %H:%M:%S") if call.placed_at else "-"
                ended_str = timezone.localtime(call.ended_at).strftime("%Y-%m-%d %H:%M:%S") if call.ended_at else "-"

                writer.writerow([
                    call.id,
                    lead_code,
                    lead_name,
                    account_id,
                    agent_name,
                    call.vendor or "-",
                    call.status or "-",
                    "Outbound" if call.is_outgoing else "Inbound",
                    call.outbound_sec if call.outbound_sec is not None else 0,
                    call.inbound_sec if call.inbound_sec is not None else 0,
                    "Yes" if call.call_connected else "No",
                    call.call_remark or "-",
                    call.call_source or "-",
                    call.ref_id or "-",
                    call.call_id or "-",
                    placed_str,
                    ended_str,
                    "Yes" if call.is_read_by_auditor else "No",
                    "Yes" if call.is_auditor_commented else "No",
                    "Yes" if call.is_team_leader_commented else "No",
                    "Yes" if call.is_manager_commented else "No",
                    "Yes" if call.is_superadmin_commented else "No",
                ])
                rows_in_buffer += 1
                if rows_in_buffer >= flush_every:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate(0)
                    rows_in_buffer = 0

            remaining = buffer.getvalue()
            if remaining:
                yield remaining

        filename = f"lead_calls_export_{timezone.now():%Y%m%d_%H%M%S}.csv"
        response = StreamingHttpResponse(row_iter(), content_type="text/csv; charset=utf-8")
        response["X-Accel-Buffering"] = "no"
        response["Cache-Control"] = "no-cache, no-store, must-revalidate, no-transform"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        response["Content-Encoding"] = "identity"
        response["X-Export-Mode"] = "streaming-csv"
        response["X-Export-Chunk-Rows"] = str(flush_every)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    def export_to_csv(self, request, queryset):
        """Action to export selected lead calls as CSV."""
        if not (
            request.user.is_superuser
            or self._is_other_role(request)
            or request.user.has_perm("leads.view_leadcall")
        ):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied("Permission denied for exporting calls.")

        headers = [
            "Call ID", "Lead Code", "Lead Name", "Account ID", "Agent", "Vendor",
            "Status", "Direction", "Outbound Sec", "Inbound Sec",
            "Call Connected", "Call Remark", "Call Source", "Ref ID", "Unique Call ID",
            "Placed At", "Ended At", "Read By Auditor", "Auditor Commented",
            "Team Leader Commented", "Manager Commented", "Superadmin Commented"
        ]

        response = HttpResponse(content_type="text/csv; charset=utf-8")
        filename = f"lead_calls_export_{timezone.now():%Y%m%d_%H%M%S}.csv"
        response["Content-Disposition"] = f'attachment; filename="{filename}"'

        writer = csv.writer(response)
        response.write("\ufeff")
        writer.writerow(headers)

        for call in queryset.select_related("lead", "agent").iterator():
            lead_code = call.lead.lead_code if call.lead else "-"
            lead_name = call.lead.name if (call.lead and call.lead.name) else "-"
            account_id = call.lead.ark_account_id if (call.lead and call.lead.ark_account_id) else "-"
            agent_name = (call.agent.name or call.agent.email) if call.agent else "-"
            placed_str = timezone.localtime(call.placed_at).strftime("%Y-%m-%d %H:%M:%S") if call.placed_at else "-"
            ended_str = timezone.localtime(call.ended_at).strftime("%Y-%m-%d %H:%M:%S") if call.ended_at else "-"

            writer.writerow([
                call.id,
                lead_code,
                lead_name,
                account_id,
                agent_name,
                call.vendor or "-",
                call.status or "-",
                "Outbound" if call.is_outgoing else "Inbound",
                call.outbound_sec if call.outbound_sec is not None else 0,
                call.inbound_sec if call.inbound_sec is not None else 0,
                "Yes" if call.call_connected else "No",
                call.call_remark or "-",
                call.call_source or "-",
                call.ref_id or "-",
                call.call_id or "-",
                placed_str,
                ended_str,
                "Yes" if call.is_read_by_auditor else "No",
                "Yes" if call.is_auditor_commented else "No",
                "Yes" if call.is_team_leader_commented else "No",
                "Yes" if call.is_manager_commented else "No",
                "Yes" if call.is_superadmin_commented else "No",
            ])

        return response

    export_to_csv.short_description = "Export selected to CSV"

    def mark_read_view(self, request, object_id):
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        call = self.get_object(request, object_id)
        if not call:
            return JsonResponse({"ok": False, "error": "Call record not found"}, status=404)

        LeadCallAuditRead.objects.get_or_create(lead_call=call, user=request.user)
        if not call.is_read_by_auditor:
            call.is_read_by_auditor = True
            call.save(update_fields=["is_read_by_auditor"])

        return JsonResponse({"ok": True, "is_read_by_auditor": True})

    def audit_comment_view(self, request, object_id):
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)

        try:
            body = json.loads(request.body.decode("utf-8"))
        except Exception:
            body = request.POST

        comment_text = str(body.get("comment") or "").strip()
        if not comment_text:
            return JsonResponse({"ok": False, "error": "Comment text is required"}, status=400)

        with transaction.atomic():
            call = self.model.objects.select_for_update().filter(pk=object_id).first()
            if not call:
                return JsonResponse({"ok": False, "error": "Call record not found"}, status=404)

            # Role detection in strict order:
            # 1. request.user.is_superuser -> SUPER_ADMIN
            # 2. Auditors group -> AUDITOR
            # 3. Team Leader group -> TEAM_LEADER
            # 4. Manager group -> MANAGER
            if request.user.is_superuser:
                role = CommentRole.SUPER_ADMIN
            elif request.user.groups.filter(name__in=["Auditors", "QA Auditor"]).exists():
                role = CommentRole.AUDITOR
            elif request.user.groups.filter(name__in=["Team Leader", "Team Leader Group"]).exists():
                role = CommentRole.TEAM_LEADER
            elif request.user.groups.filter(name__in=["Manager", "Manager Group"]).exists():
                role = CommentRole.MANAGER
            else:
                role = CommentRole.AUDITOR

            comment_obj = LeadCallComment.objects.create(
                lead_call=call,
                user=request.user,
                role=role,
                comment=comment_text,
            )

            was_auditor_commented = call.is_auditor_commented
            updates = []

            if role == CommentRole.SUPER_ADMIN:
                if not call.is_superadmin_commented:
                    call.is_superadmin_commented = True
                    updates.append("is_superadmin_commented")
            elif role == CommentRole.AUDITOR:
                if not call.is_auditor_commented:
                    call.is_auditor_commented = True
                    updates.append("is_auditor_commented")
            elif role == CommentRole.TEAM_LEADER:
                if not call.is_team_leader_commented:
                    call.is_team_leader_commented = True
                    updates.append("is_team_leader_commented")
            elif role == CommentRole.MANAGER:
                if not call.is_manager_commented:
                    call.is_manager_commented = True
                    updates.append("is_manager_commented")

            if updates:
                call.save(update_fields=updates)

            if role == CommentRole.AUDITOR and not was_auditor_commented:
                from apps.notifications.services.notification_service import create_call_audit_review_notification

                transaction.on_commit(
                    lambda: create_call_audit_review_notification(
                        lead_call=call,
                        auditor_user=request.user,
                        comment_text=comment_text,
                    )
                )

        return JsonResponse(
            {
                "ok": True,
                "message": "Comment submitted successfully",
                "comment": {
                    "id": comment_obj.id,
                    "role": comment_obj.role,
                    "user_name": request.user.name or request.user.email,
                    "comment": comment_obj.comment,
                    "created_at": comment_obj.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                },
                "flags": {
                    "is_read_by_auditor": call.is_read_by_auditor,
                    "is_auditor_commented": call.is_auditor_commented,
                    "is_team_leader_commented": call.is_team_leader_commented,
                    "is_manager_commented": call.is_manager_commented,
                    "is_superadmin_commented": call.is_superadmin_commented,
                },
            }
        )

    def audit_comments_list_view(self, request, object_id):
        call = self.get_object(request, object_id)
        if not call:
            return JsonResponse({"ok": False, "error": "Call record not found"}, status=404)

        comments = list(
            call.audit_comments.select_related("user").values(
                "id", "role", "user__name", "user__email", "comment", "created_at"
            )
        )
        data = [
            {
                "id": c["id"],
                "role": c["role"],
                "user_name": c["user__name"] or c["user__email"],
                "comment": c["comment"],
                "created_at": c["created_at"].strftime("%Y-%m-%d %H:%M:%S"),
            }
            for c in comments
        ]
        return JsonResponse({"ok": True, "comments": data})



@admin.register(LeadCallWebhook)
class LeadCallWebhookAdmin(ModelAdmin):
    list_display = ("id", "lead_call", "vendor", "call_status", "ref_id", "call_id", "uuid", "received_at")
    list_filter = ("vendor", "call_status")
    search_fields = ("ref_id", "call_id", "uuid", "=lead_call__lead__id")
    autocomplete_fields = ("lead_call",)
    readonly_fields = ("received_at", "call_flow_view")

    def get_search_results(self, request, queryset, search_term):
        queryset, use_distinct = super().get_search_results(request, queryset, search_term)
        lead_id = _extract_lead_id(search_term)
        if lead_id is not None:
            queryset = (queryset | self.get_queryset(request).filter(lead_call__lead_id=lead_id)).distinct()
            use_distinct = True
        return queryset, use_distinct

    @admin.display(description="Call Flow")
    def call_flow_view(self, obj: LeadCallWebhook) -> str:
        flow = (obj.payload or {}).get("call_flow")
        if not isinstance(flow, list) or not flow:
            return "No call flow data."

        blocks: list[str] = []
        for idx, step in enumerate(flow):
            if not isinstance(step, dict):
                continue
            step_type = str(step.get("type") or "Unknown")
            step_name = str(step.get("name") or step.get("value") or step.get("num") or step.get("number") or "").strip()
            step_time = _safe_unix_timestamp(step.get("time"))
            at_label = (
                timezone.localtime(timezone.datetime.fromtimestamp(step_time, tz=timezone.get_current_timezone())).strftime(
                    "%H:%M:%S"
                )
                if step_time
                else "-"
            )
            title = format_html(
                '<div class="font-semibold text-base-900 dark:text-base-100">{}</div>'
                '<div class="text-xs text-base-500 dark:text-base-400">{}</div>'
                '<div class="text-xs text-base-500 dark:text-base-400">At: {}</div>',
                step_type,
                step_name or "-",
                at_label,
            )
            blocks.append(
                format_html(
                    '<div class="min-w-44 rounded-default border border-base-200 bg-base-50 px-3 py-2 '
                    'dark:border-base-800 dark:bg-white/[.02]">{}</div>',
                    title,
                )
            )
            if idx < len(flow) - 1:
                next_step = flow[idx + 1] if isinstance(flow[idx + 1], dict) else {}
                next_time = _safe_unix_timestamp(next_step.get("time"))
                if step_time is not None and next_time is not None and next_time >= step_time:
                    delta = next_time - step_time
                    gap = f"+{delta}s"
                else:
                    gap = "->"
                blocks.append(
                    format_html(
                        '<div class="self-center px-2 text-xs font-semibold text-base-500 dark:text-base-400">'
                        '{}'
                        "</div>",
                        gap,
                    )
                )

        if not blocks:
            return "No call flow data."
        return format_html('<div class="flex flex-wrap items-stretch gap-2">{}</div>', format_html_join("", "{}", ((b,) for b in blocks)))


@admin.register(BulkLeadAction)
class BulkLeadActionAdmin(ModelAdmin):
    list_display = ("id", "action_type", "performed_by_display", "target_agent_display", "lead_count", "results_summary_display", "executed_at")
    list_filter = ("action_type", "executed_at")
    search_fields = ("performed_by__username", "target_agent__username")
    readonly_fields = ("action_type", "performed_by", "target_agent", "lead_count", "results_summary", "executed_at")
    ordering = ("-executed_at",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Performed By")
    def performed_by_display(self, obj):
        return obj.performed_by.name if obj.performed_by else "—"

    @admin.display(description="Target Agent")
    def target_agent_display(self, obj):
        return obj.target_agent.name if obj.target_agent else "—"

    @admin.display(description="Results")
    def results_summary_display(self, obj):
        summary = obj.results_summary or {}
        succeeded = summary.get("succeeded", 0)
        failed = summary.get("failed", 0)
        return format_html('<span class="text-green-600">{}</span> / <span class="text-red-600">{}</span>', succeeded, failed)


@admin.register(BulkLeadActionItem)
class BulkLeadActionItemAdmin(ModelAdmin):
    list_display = ("id", "bulk_action", "lead", "success", "error_message", "stage_before", "stage_after")
    list_filter = ("success", "bulk_action__action_type")
    search_fields = ("lead__name", "lead__mobile")
    readonly_fields = (
        "bulk_action", "lead", "success", "error_message",
        "stage_before", "stage_after", "status_before", "status_after",
        "assigned_to_before", "assigned_to_after",
    )
    autocomplete_fields = ("bulk_action", "lead", "assigned_to_before", "assigned_to_after")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class FailedFTDDateFilter(RangeDateTimeFilter):
    title = "Failed FTD's Date"

    def queryset(self, request, queryset):
        from django.core.validators import EMPTY_VALUES
        from unfold.utils import parse_datetime_str
        from django.core.exceptions import ValidationError

        filters = {}
        date_value_from = self.used_parameters.get(f"{self.parameter_name}_from_0")
        time_value_from = self.used_parameters.get(f"{self.parameter_name}_from_1")
        date_value_to = self.used_parameters.get(f"{self.parameter_name}_to_0")
        time_value_to = self.used_parameters.get(f"{self.parameter_name}_to_1")

        if date_value_from not in EMPTY_VALUES and time_value_from not in EMPTY_VALUES:
            filters.update(
                {
                    "_latest_failed_date__gte": parse_datetime_str(
                        f"{date_value_from} {time_value_from}"
                    ),
                }
            )

        if date_value_to not in EMPTY_VALUES and time_value_to not in EMPTY_VALUES:
            filters.update(
                {
                    "_latest_failed_date__lte": parse_datetime_str(
                        f"{date_value_to} {time_value_to}"
                    ),
                }
            )

        try:
            return queryset.filter(**filters)
        except (ValueError, ValidationError):
            return None


class FailedFTDAmountFilter(RangeNumericFilter):
    title = "Failed FTD's Amount"

    def queryset(self, request, queryset):
        from django.core.exceptions import ValidationError

        filters = {}
        value_from = self.used_parameters.get(f"{self.parameter_name}_from", None)
        if value_from is not None and value_from != "":
            filters.update({"_latest_failed_amount__gte": value_from})

        value_to = self.used_parameters.get(f"{self.parameter_name}_to", None)
        if value_to is not None and value_to != "":
            filters.update({"_latest_failed_amount__lte": value_to})

        try:
            return queryset.filter(**filters)
        except (ValueError, ValidationError):
            return None


class FailedFTDCounterFilter(admin.SimpleListFilter):
    title = "Failed FTD's Counter"
    parameter_name = "failed_ftd_counter"

    def lookups(self, request, model_admin):
        return (
            ("1", "1 Failure"),
            ("2", "2 Failures"),
            ("3+", "3+ Failures"),
        )

    def queryset(self, request, queryset):
        if self.value() == "1":
            return queryset.filter(_failed_count=1)
        if self.value() == "2":
            return queryset.filter(_failed_count=2)
        if self.value() == "3+":
            return queryset.filter(_failed_count__gte=3)
        return queryset


@admin.register(FailedFTDLead)
class FailedFTDLeadAdmin(LeadAdmin):
    list_before_template = None
    change_list_template = None
    list_filter_submit = True
    list_filter = (
        ("assigned_to", AutocompleteSelectFilter),
        ("failed_ftds__failed_ftd_date", FailedFTDDateFilter),
        ("failed_ftds__failed_ftd_amount", FailedFTDAmountFilter),
        FailedFTDCounterFilter,
        ("name", FieldTextFilter),
        ("ftd_date", RangeDateTimeFilter),
        ("ftd_amount", RangeNumericFilter),
    )

    actions = ["export_to_csv"]

    def export_to_csv(self, request, queryset):
        if not (
            request.user.is_superuser
            or self._is_other_role(request)
            or request.user.has_perm("leads.view_failedftd")
            or request.user.has_perm("leads.change_lead")
        ):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied

        import csv
        import io
        from django.http import StreamingHttpResponse
        from django.utils import timezone

        headers = [
            "Lead ID", "Name", "Account ID", "Lead Assigned To",
            "FTD Date", "FTD Amount", "Failed FTD Date", "Failed FTD Amount",
            "Failed FTD Counter", "Call Attempts", "Remark (Latest)",
        ]

        chunk_size = 1000
        flush_every = 500

        queryset = queryset.select_related(
            "source", "language", "assigned_to", "assigned_team"
        ).prefetch_related(
            "assigned_to__agent_profile__team__team_leaders"
        )

        def row_iter():
            yield "\ufeff"
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(headers)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)

            rows_in_buffer = 0
            for lead in queryset.iterator(chunk_size=chunk_size):
                remark = str(getattr(lead, "_latest_ftd_call_remark", "") or "").strip()
                if not remark:
                    remark = str(getattr(lead, "_ftd_notification_message", "") or "").strip()

                writer.writerow(
                    [
                        lead.lead_code,
                        lead.name or "-",
                        lead.ark_account_id or "-",
                        str(lead.assigned_to) if lead.assigned_to_id else "-",
                        timezone.localtime(lead.ftd_date).strftime("%Y-%m-%d %I:%M %p") if lead.ftd_date else "-",
                        f"{lead.ftd_amount:.2f}" if lead.ftd_amount else "-",
                        timezone.localtime(getattr(lead, "_latest_failed_date", None)).strftime("%Y-%m-%d %I:%M %p") if getattr(lead, "_latest_failed_date", None) else "-",
                        f"{getattr(lead, '_latest_failed_amount', None):.2f}" if getattr(lead, "_latest_failed_amount", None) is not None else "-",
                        str(getattr(lead, "_failed_count", 0) or 0),
                        str(int(getattr(lead, "_ftd_call_count", 0) or 0)),
                        remark or "-",
                    ]
                )
                rows_in_buffer += 1
                if rows_in_buffer >= flush_every:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate(0)
                    rows_in_buffer = 0

            remaining = buffer.getvalue()
            if remaining:
                yield remaining

        filename = f"failed_ftd_export_{timezone.now():%Y%m%d_%H%M%S}.csv"
        response = StreamingHttpResponse(row_iter(), content_type="text/csv; charset=utf-8")
        response["X-Accel-Buffering"] = "no"
        response["Cache-Control"] = "no-cache, no-store, must-revalidate, no-transform"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        response["Content-Encoding"] = "identity"
        response["X-Export-Mode"] = "streaming-csv"
        response["X-Export-Chunk-Rows"] = str(flush_every)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    export_to_csv.short_description = "Export selected to CSV"

    def get_actions(self, request):
        actions = super().get_actions(request)
        if not (
            request.user.is_superuser
            or self._is_other_role(request)
            or request.user.has_perm("leads.view_failedftd")
            or request.user.has_perm("leads.change_lead")
        ):
            if "export_to_csv" in actions:
                del actions["export_to_csv"]
        return actions

    search_fields = (
        "=id",
        "ark_account_id",
        "assigned_to__name",
        "assigned_to__email",
    )

    list_display = (
        "lead_id_display",
        "name",
        "account_id_display",
        "lead_assigned_to_display",
        "ftd_date_display",
        "ftd_amount_display",
        "failed_ftd_date_display",
        "failed_ftd_amount_display",
        "failed_ftd_counter_display",
        "call_attempts_display",
        "last_called_at_display",
        "latest_remark_display",
        "call_action",
        "msg_action",
    )


    def has_view_permission(self, request, obj=None):
        if request.user.is_superuser:
            return True
        return request.user.has_perm("leads.view_failedftd")

    def has_change_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_list_display(self, request):
        return self.list_display

    def get_search_fields(self, request):
        return self.search_fields

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        from django.db.models import Count, OuterRef, Subquery, DecimalField, DateTimeField, F, Q
        from django.db.models.functions import Coalesce
        from apps.leads.models import FailedFTD, LeadCall
        from apps.notifications.models import Notification

        # Role-scoped visibility — agent sees only assigned leads, TL/Manager sees team, superuser sees all
        qs = self._apply_role_scoped_visibility(request, qs)

        latest_failed_date = Subquery(
            FailedFTD.objects.filter(
                lead=OuterRef('pk'),
                agent=OuterRef('assigned_to')
            ).order_by('-failed_ftd_date').values('failed_ftd_date')[:1],
            output_field=DateTimeField()
        )

        latest_failed_amount = Subquery(
            FailedFTD.objects.filter(
                lead=OuterRef('pk'),
                agent=OuterRef('assigned_to')
            ).order_by('-failed_ftd_date').values('failed_ftd_amount')[:1],
            output_field=DecimalField()
        )

        failed_count = Subquery(
            FailedFTD.objects.filter(
                lead=OuterRef('pk'),
                agent=OuterRef('assigned_to')
            ).values('lead').annotate(c=Count('id')).values('c')[:1],
            output_field=models.IntegerField()
        )

        # Role-aware call count: pure agents see only their own FTD calls; everyone else sees all
        if self._is_pure_agent(request):
            ftd_call_count_filter = Q(
                calls__agent=request.user,
                calls__call_connected=True,
                calls__call_source='failed_ftd',
            )
            latest_ftd_call_subquery = LeadCall.objects.filter(
                lead_id=OuterRef('pk'),
                agent=request.user,
                call_connected=True,
                call_source='failed_ftd',
            ).order_by('-placed_at', '-id')
            notification_filter = Q(
                user=request.user,
                reference_id=OuterRef('pk'),
                type='lead',
                action='call',
            )
        else:
            ftd_call_count_filter = Q(
                calls__call_connected=True,
                calls__call_source='failed_ftd',
            )
            latest_ftd_call_subquery = LeadCall.objects.filter(
                lead_id=OuterRef('pk'),
                call_connected=True,
                call_source='failed_ftd',
            ).order_by('-placed_at', '-id')
            notification_filter = Q(
                reference_id=OuterRef('pk'),
                type='lead',
                action='call',
            )

        _ftd_call_count = Count('calls', filter=ftd_call_count_filter, distinct=True)

        _latest_ftd_call_remark = Subquery(latest_ftd_call_subquery.values('call_remark')[:1])

        _ftd_notification_message = Subquery(
            Notification.objects.filter(notification_filter).order_by('-created_at').values('message')[:1]
        )

        qs = qs.annotate(
            _latest_failed_date=latest_failed_date,
            _latest_failed_amount=latest_failed_amount,
            _failed_count=Coalesce(failed_count, 0),
            _ftd_call_count=_ftd_call_count,
            _latest_ftd_call_remark=_latest_ftd_call_remark,
            _ftd_notification_message=_ftd_notification_message,
        )

        return qs

    def _get_export_queryset(self, request, params=None, limit=None, offset=None):
        """Optimized queryset for FailedFTDLead export - annotates first so filters can resolve annotated fields."""
        from django.db.models import Count, OuterRef, Subquery, DecimalField, DateTimeField, Q
        from django.db.models.functions import Coalesce
        from apps.leads.models import FailedFTD, LeadCall, LeadAssignment
        from apps.notifications.models import Notification

        queryset = FailedFTDLead.objects.select_related(
            "source", "language", "assigned_to", "assigned_team"
        ).prefetch_related(
            "assigned_to__agent_profile__team__team_leaders"
        )
        queryset = self._apply_role_scoped_visibility(request, queryset)

        # Base annotations from LeadAdmin (required for dynamic filters)
        latest_call_subquery = LeadCall.objects.filter(lead_id=models.OuterRef("pk")).order_by("-placed_at", "-id")
        active_assignment_subquery = (
            LeadAssignment.objects.filter(lead_id=models.OuterRef("pk"), is_active=True).order_by("-assigned_at", "-id")
        )
        previous_assignment_subquery = (
            LeadAssignment.objects.filter(lead_id=models.OuterRef("pk"), is_active=False).order_by("-assigned_at", "-id")
        )

        # FailedFTDLead specific subqueries
        latest_failed_date = Subquery(
            FailedFTD.objects.filter(
                lead=OuterRef('pk'),
                agent=OuterRef('assigned_to')
            ).order_by('-failed_ftd_date').values('failed_ftd_date')[:1],
            output_field=DateTimeField()
        )

        latest_failed_amount = Subquery(
            FailedFTD.objects.filter(
                lead=OuterRef('pk'),
                agent=OuterRef('assigned_to')
            ).order_by('-failed_ftd_date').values('failed_ftd_amount')[:1],
            output_field=DecimalField()
        )

        failed_count = Subquery(
            FailedFTD.objects.filter(
                lead=OuterRef('pk'),
                agent=OuterRef('assigned_to')
            ).values('lead').annotate(c=Count('id')).values('c')[:1],
            output_field=models.IntegerField()
        )

        if self._is_pure_agent(request):
            ftd_call_count_filter = Q(
                calls__agent=request.user,
                calls__call_connected=True,
                calls__call_source='failed_ftd',
            )
            latest_ftd_call_subquery = LeadCall.objects.filter(
                lead_id=OuterRef('pk'),
                agent=request.user,
                call_connected=True,
                call_source='failed_ftd',
            ).order_by('-placed_at', '-id')
            notification_filter = Q(
                user=request.user,
                reference_id=OuterRef('pk'),
                type='lead',
                action='call',
            )
        else:
            ftd_call_count_filter = Q(
                calls__call_connected=True,
                calls__call_source='failed_ftd',
            )
            latest_ftd_call_subquery = LeadCall.objects.filter(
                lead_id=OuterRef('pk'),
                call_connected=True,
                call_source='failed_ftd',
            ).order_by('-placed_at', '-id')
            notification_filter = Q(
                reference_id=OuterRef('pk'),
                type='lead',
                action='call',
            )

        _ftd_call_count = Count('calls', filter=ftd_call_count_filter, distinct=True)
        _latest_ftd_call_remark = Subquery(latest_ftd_call_subquery.values('call_remark')[:1])
        _ftd_notification_message = Subquery(
            Notification.objects.filter(notification_filter).order_by('-created_at').values('message')[:1]
        )

        # Apply all annotations before filtering
        queryset = queryset.annotate(
            _call_attempts=models.Count(
                "calls",
                filter=models.Q(calls__call_connected=True),
                distinct=True,
            ),
            _latest_call_remark=models.Subquery(latest_call_subquery.values("call_remark")[:1]),
            _active_rule_id=models.Subquery(active_assignment_subquery.values("rule_id")[:1]),
            _active_rule_name=models.Subquery(active_assignment_subquery.values("rule__name")[:1]),
            _active_assignment_assigned_at=models.Subquery(active_assignment_subquery.values("assigned_at")[:1]),
            _previous_agent_id=models.Subquery(previous_assignment_subquery.values("agent_id")[:1]),
            _latest_failed_date=latest_failed_date,
            _latest_failed_amount=latest_failed_amount,
            _failed_count=Coalesce(failed_count, 0),
            _ftd_call_count=_ftd_call_count,
            _latest_ftd_call_remark=_latest_ftd_call_remark,
            _ftd_notification_message=_ftd_notification_message,
        )

        # Apply dynamic filters (can now resolve annotated fields safely)
        queryset = apply_dynamic_filters(queryset, params if params is not None else request.GET)

        if offset:
            queryset = queryset[offset:]
        if limit:
            queryset = queryset[:limit]

        return queryset

    def export_leads_view(self, request):
        """Stream FailedFTD leads as CSV — bulk selection via 'e' params, or all filtered via export_all=1."""
        if not (
            request.user.is_superuser
            or self._is_other_role(request)
            or request.user.has_perm("leads.view_failedftd")
            or request.user.has_perm("leads.change_lead")
        ):
            return JsonResponse({"ok": False, "error": "Permission denied"}, status=403)

        selected_ids = [int(v) for v in request.GET.getlist("e") if v.isdigit()]

        headers = [
            "Lead ID", "Name", "Account ID", "Lead Assigned To",
            "FTD Date", "FTD Amount", "Failed FTD Date", "Failed FTD Amount",
            "Failed FTD Counter", "Call Attempts", "Remark (Latest)",
        ]

        chunk_size = 1000
        flush_every = 500
        export_params = self._export_request_params(request)

        if selected_ids:
            params = {"id__in": selected_ids}
        else:
            params = export_params

        queryset = self._get_export_queryset(request, params=params)

        def row_iter():
            yield "﻿"
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(headers)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)

            rows_in_buffer = 0
            for lead in queryset.iterator(chunk_size=chunk_size):
                remark = str(getattr(lead, "_latest_ftd_call_remark", "") or "").strip()
                if not remark:
                    remark = str(getattr(lead, "_ftd_notification_message", "") or "").strip()

                writer.writerow(
                    [
                        lead.lead_code,
                        lead.name or "-",
                        lead.ark_account_id or "-",
                        str(lead.assigned_to) if lead.assigned_to_id else "-",
                        timezone.localtime(lead.ftd_date).strftime("%Y-%m-%d %I:%M %p") if lead.ftd_date else "-",
                        f"{lead.ftd_amount:.2f}" if lead.ftd_amount else "-",
                        timezone.localtime(getattr(lead, "_latest_failed_date", None)).strftime("%Y-%m-%d %I:%M %p") if getattr(lead, "_latest_failed_date", None) else "-",
                        f"{getattr(lead, '_latest_failed_amount', None):.2f}" if getattr(lead, "_latest_failed_amount", None) is not None else "-",
                        str(getattr(lead, "_failed_count", 0) or 0),
                        str(int(getattr(lead, "_ftd_call_count", 0) or 0)),
                        remark or "-",
                    ]
                )
                rows_in_buffer += 1
                if rows_in_buffer >= flush_every:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate(0)
                    rows_in_buffer = 0

            remaining = buffer.getvalue()
            if remaining:
                yield remaining

        filename = f"failed_ftd_export_{timezone.now():%Y%m%d_%H%M%S}.csv"
        response = StreamingHttpResponse(row_iter(), content_type="text/csv; charset=utf-8")
        response["X-Accel-Buffering"] = "no"
        response["Cache-Control"] = "no-cache, no-store, must-revalidate, no-transform"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        response["Content-Encoding"] = "identity"
        response["X-Export-Mode"] = "streaming-csv"
        response["X-Export-Chunk-Rows"] = str(flush_every)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    @admin.display(description="Failed FTD's Date", ordering="_latest_failed_date")
    def failed_ftd_date_display(self, obj: Lead) -> str:
        val = getattr(obj, "_latest_failed_date", None)
        if not val:
            return "-"
        return timezone.localtime(val).strftime("%Y-%m-%d %I:%M %p")

    @admin.display(description="Failed FTD's Amount", ordering="_latest_failed_amount")
    def failed_ftd_amount_display(self, obj: Lead) -> str:
        val = getattr(obj, "_latest_failed_amount", None)
        if val is None:
            return "-"
        return f"{val:.2f}"

    @admin.display(description="Failed FTD's Counter", ordering="_failed_count")
    def failed_ftd_counter_display(self, obj: Lead) -> str:
        return str(getattr(obj, "_failed_count", 0))

    @admin.display(description="No of Call Attempts", ordering="_ftd_call_count")
    def call_attempts_display(self, obj: Lead) -> str:
        attempts = int(getattr(obj, "_ftd_call_count", 0) or 0)
        history_url = self._reverse_url("call_followup_data", args=[obj.id])
        return format_html(
            '<button type="button" class="smartflo-call-attempts-btn js-smartflo-call-history-btn" '
            'data-history-url="{}" title="View call history">{}</button>',
            history_url,
            attempts,
        )

    @admin.display(description="Remark (Latest)", ordering="_latest_ftd_call_remark")
    def latest_remark_display(self, obj: Lead) -> str:
        remark = str(getattr(obj, "_latest_ftd_call_remark", "") or "").strip()
        if not remark:
            remark = str(getattr(obj, "_ftd_notification_message", "") or "").strip()
        return remark or "-"

    # ── Call follow-up dialog — FTD-scoped ─────────────────────────────────

    def _visible_lead_for_followup(self, request, lead_id: int) -> Lead | None:
        lead = self._visible_lead_for_request(request, lead_id)
        if lead:
            return lead
        lead = Lead.objects.filter(id=lead_id).first()
        if lead:
            if LeadCall.objects.filter(lead_id=lead_id, agent=request.user).exists():
                return lead
        return None

    def call_followup_data_view(self, request, lead_id: int):
        if request.method != "GET":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        lead = self._visible_lead_for_followup(request, lead_id)
        if not lead:
            return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)
        return JsonResponse(
            {
                "ok": True,
                "lead_id": lead.id,
                "lead_status": lead.status,
                "status_options": [{"value": value, "label": label} for value, label in LeadStatus.choices],
                "call_history": self._serialize_call_history(lead, request),
                "lead_meta": self._serialize_lead_meta(lead),
                "view_only": True,
            },
            status=200,
        )

    def call_followup_modal_view(self, request, lead_id: int):
        if request.method != "GET":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        lead = self._visible_lead_for_followup(request, lead_id)
        if not lead:
            return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)
        pending_notification = Notification.objects.filter(
            user=request.user,
            type="lead",
            action="remark_pending",
            reference_id=lead_id,
            is_cleared=False,
        ).first()
        call_id = None
        view_only = False
        if pending_notification:
            call = LeadCall.objects.filter(
                lead_id=lead_id, agent=request.user, remark_pending=True
            ).order_by("-id").first()
            if call:
                call_id = call.id
                if not call.is_outgoing and lead.assigned_to_id != request.user.id:
                    view_only = True
        return JsonResponse(
            {
                "ok": True,
                "lead_id": lead.id,
                "call_id": call_id,
                "lead_status": lead.status,
                "status_options": [{"value": value, "label": label} for value, label in LeadStatus.choices],
                "call_history": self._serialize_call_history(lead, request),
                "lead_meta": self._serialize_lead_meta(lead),
                "followup_url": self._reverse_url("call_followup", args=[lead.id]),
                "max_reminder_dt": self._get_max_reminder_dt(lead, request.user),
                "view_only": view_only,
            },
            status=200,
        )

    def call_followup_view(self, request, lead_id: int):
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        lead = self._visible_lead_for_followup(request, lead_id)
        if not lead:
            return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)
        can_call, reason = can_user_place_call_for_lead(lead=lead, actor=request.user)
        if not can_call:
            return JsonResponse({"ok": False, "error": reason}, status=403)
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({"ok": False, "error": "Invalid JSON payload"}, status=400)
        raw_call_id = payload.get("call_id")
        raw_status = str(payload.get("status") or "").strip()
        raw_remark = str(payload.get("remark") or "").strip()
        raw_reminder_at = payload.get("reminder_at")
        raw_reminder_note = str(payload.get("reminder_note") or "").strip()
        if not str(raw_call_id or "").isdigit():
            return JsonResponse({"ok": False, "error": "Invalid call id"}, status=400)
        call_id = int(raw_call_id)
        if not raw_remark:
            return JsonResponse({"ok": False, "error": "Call remark is required"}, status=400)
        valid_status_values = {value for value, _ in LeadStatus.choices}
        if raw_status not in valid_status_values:
            return JsonResponse({"ok": False, "error": "Invalid lead status"}, status=400)
        reminder_dt = None
        if raw_status == LeadStatus.FOLLOW_UP:
            if not raw_reminder_at:
                return JsonResponse({"ok": False, "error": "Reminder date and time is required for Follow Up status"}, status=400)
            reminder_dt = parse_datetime(str(raw_reminder_at))
            if not reminder_dt:
                return JsonResponse({"ok": False, "error": "Invalid reminder datetime"}, status=400)
            if timezone.is_naive(reminder_dt):
                reminder_dt = timezone.make_aware(reminder_dt, timezone.get_current_timezone())
            if reminder_dt <= timezone.now():
                return JsonResponse({"ok": False, "error": "Reminder time must be in the future."}, status=400)
        call = LeadCall.objects.filter(id=call_id, lead_id=lead.id).first()
        if not call:
            return JsonResponse({"ok": False, "error": "Call record not found"}, status=404)
        try:
            with transaction.atomic():
                old_status = lead.status
                if lead.status != raw_status:
                    lead.status = raw_status
                    lead.save(update_fields=["status", "updated_at"])
                    LeadActivity.objects.create(
                        lead=lead,
                        type=LeadActivityType.STATUS_CHANGE,
                        metadata={
                            "from_status": old_status,
                            "to_status": raw_status,
                            "source": "lead_call_followup_modal",
                        },
                        created_by=request.user,
                    )
                call.call_remark = raw_remark
                call.remark_pending = False
                call.save(update_fields=["call_remark", "remark_pending"])
                LeadActivity.objects.create(
                    lead=lead,
                    type=LeadActivityType.CALL,
                    metadata={
                        "event": "call_remark_added",
                        "call_id": call.id,
                        "source": "lead_call_followup_modal",
                    },
                    created_by=request.user,
                )
                from apps.notifications.services.notification_service import clear_remark_pending_notification
                clear_remark_pending_notification(user_id=request.user.id, lead_id=lead.id)
                notify_group(
                    group_name=f"agent_{request.user.id}",
                    payload={
                        "type": "remark_cleared",
                        "call_id": call.id,
                    },
                )
                if reminder_dt:
                    complete_active_reminders_for_user(lead=lead, actor=request.user)
                    create_lead_reminder(
                        lead=lead,
                        actor=request.user,
                        remind_at=reminder_dt,
                        note=raw_reminder_note,
                    )
        except ValueError as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)
        return JsonResponse(
            {
                "ok": True,
                "lead_status": lead.status,
                "call_history": self._serialize_call_history(lead, request),
            },
            status=200,
        )

    def _serialize_call_history(self, lead: Lead, request=None, *, limit: int = 20, viewer=None) -> list[dict]:
        calls = (
            LeadCall.objects.filter(lead_id=lead.id, call_source="failed_ftd")
            .select_related("agent")
            .order_by("-placed_at", "-id")
        )
        calls = self._scope_history_for_viewer(
            calls, request, agent_field="agent", creator_field="agent", viewer=viewer
        )
        calls = calls[:limit]
        rows: list[dict] = []
        for call in calls:
            rows.append(
                {
                    "placed_at": timezone.localtime(call.placed_at).strftime("%Y-%m-%d %H:%M:%S"),
                    "agent_name": str(call.agent) if call.agent else "-",
                    "status": call.status or "-",
                    "outbound_sec": call.outbound_sec if call.outbound_sec is not None else "-",
                    "is_outgoing": call.is_outgoing,
                    "inbound_sec": call.inbound_sec if call.inbound_sec is not None else "-",
                    "call_remark": call.call_remark or "-",
                    "recording_url": call.recording_url or "",
                }
            )
        return rows

    def _serialize_lead_meta(self, lead: Lead) -> dict:
        from apps.leads.models import FailedFTD
        latest = (
            FailedFTD.objects.filter(lead=lead, agent=lead.assigned_to)
            .order_by("-failed_ftd_date")
            .first()
        )
        return {
            "id": lead.lead_code,
            "name": lead.name or "-",
            "account_id": lead.ark_account_id or "-",
            "source": lead.source.name if lead.source_id and lead.source else "-",
            "language": lead.language.name if lead.language_id and lead.language else "-",
            "failed_ftd_date": (
                timezone.localtime(latest.failed_ftd_date).strftime("%Y-%m-%d %I:%M %p") if latest else "-"
            ),
            "failed_ftd_amount": f"{latest.failed_ftd_amount:.2f}" if latest and latest.failed_ftd_amount else "-",
        }

    @admin.display(description="Webhook Events (By Mobile)")
    def webhook_events_table(self, obj: Lead) -> str:
        if not obj or not obj.pk:
            return "-"
        from apps.integrations.constants import WebhookSource
        events = list(
            WebhookEvent.objects.filter(mobile_number=obj.mobile, source=WebhookSource.FAILED_FTD)
            .only("id", "lead_source", "external_event_id", "status", "received_at", "processed_at", "payload")
            .order_by("-received_at")
        )
        if not events:
            return "No webhook events found for this lead."
        rows = []
        for event in events:
            event_url = reverse("admin:integrations_webhookevent_change", args=[event.id])
            payload_text = json.dumps(event.payload or {}, ensure_ascii=False, indent=2, sort_keys=True)
            payload_preview = format_html(
                '<details class="group">'
                '<summary class="cursor-pointer font-medium text-primary-600 dark:text-primary-500">View payload</summary>'
                '<pre class="bg-base-50 border border-base-200 mt-2 max-h-80 overflow-auto p-3 rounded-default text-xs '
                'dark:bg-white/[.02] dark:border-base-800">{}</pre>'
                "</details>",
                payload_text,
            )
            status_chip = format_html(
                '<span class="inline-block font-semibold rounded-default text-[11px] uppercase whitespace-nowrap '
                'bg-base-100 text-base-700 dark:bg-base-500/20 dark:text-base-200 px-2 py-1">{}</span>',
                event.status,
            )
            rows.append(
                (
                    event_url,
                    event.id,
                    event.lead_source or "-",
                    event.external_event_id or "-",
                    status_chip,
                    timezone.localtime(event.received_at).strftime("%Y-%m-%d %H:%M:%S"),
                    timezone.localtime(event.processed_at).strftime("%Y-%m-%d %H:%M:%S") if event.processed_at else "-",
                    payload_preview,
                )
            )
        body = format_html_join(
            "",
            '<tr class="block border border-base-200 mb-3 rounded-default shadow-xs lg:table-row lg:border-none '
            'lg:mb-0 lg:shadow-none dark:border-base-800">'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">'
            '<a href="{}">{}</a></td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            "</tr>",
            rows,
        )
        return format_html(
            '<div class="overflow-x-auto border border-base-200 rounded-default shadow-xs dark:border-base-800">'
            '<table class="w-full border-spacing-none border-separate">'
            '<thead class="hidden lg:table-header-group text-base-900 dark:text-base-100">'
            '<tr class="bg-base-50 dark:bg-white/[.02]">'
            '<th class="px-3 py-2 text-left">ID</th>'
            '<th class="px-3 py-2 text-left">Lead Source</th>'
            '<th class="px-3 py-2 text-left">External Event ID</th>'
            '<th class="px-3 py-2 text-left">Status</th>'
            '<th class="px-3 py-2 text-left">Received</th>'
            '<th class="px-3 py-2 text-left">Processed</th>'
            '<th class="px-3 py-2 text-left">Payload</th>'
            "</tr></thead>"
            "<tbody>{}</tbody>"
            "</table></div>",
            body,
        )

    def get_readonly_fields(self, request, obj=None):
        base = list(super().get_readonly_fields(request, obj))
        # Only superusers see webhook events in the Failed FTD detail view
        if request.user.is_superuser and "webhook_events_table" not in base:
            base.append("webhook_events_table")
        return base


class CustomerLoginDateFilter(RangeDateTimeFilter):
    title = "Latest Login Time"

    def queryset(self, request, queryset):
        from django.core.validators import EMPTY_VALUES
        from unfold.utils import parse_datetime_str
        from django.core.exceptions import ValidationError

        filters = {}
        date_value_from = self.used_parameters.get(f"{self.parameter_name}_from_0")
        time_value_from = self.used_parameters.get(f"{self.parameter_name}_from_1")
        date_value_to = self.used_parameters.get(f"{self.parameter_name}_to_0")
        time_value_to = self.used_parameters.get(f"{self.parameter_name}_to_1")

        if date_value_from not in EMPTY_VALUES and time_value_from not in EMPTY_VALUES:
            filters.update(
                {
                    "_latest_login_time__gte": parse_datetime_str(
                        f"{date_value_from} {time_value_from}"
                    ),
                }
            )

        if date_value_to not in EMPTY_VALUES and time_value_to not in EMPTY_VALUES:
            filters.update(
                {
                    "_latest_login_time__lte": parse_datetime_str(
                        f"{date_value_to} {time_value_to}"
                    ),
                }
            )

        try:
            return queryset.filter(**filters)
        except (ValueError, ValidationError):
            return None


class CustomerLoginCounterFilter(admin.SimpleListFilter):
    title = "Login Counter"
    parameter_name = "login_counter"

    def lookups(self, request, model_admin):
        return (
            ("1", "1 Login"),
            ("2", "2 Logins"),
            ("3+", "3+ Logins"),
        )

    def queryset(self, request, queryset):
        if self.value() == "1":
            return queryset.filter(_login_count=1)
        if self.value() == "2":
            return queryset.filter(_login_count=2)
        if self.value() == "3+":
            return queryset.filter(_login_count__gte=3)
        return queryset


@admin.register(CustomerLoginLead)
class CustomerLoginLeadAdmin(LeadAdmin):
    list_before_template = None
    change_list_template = None
    list_filter_submit = True
    list_filter = (
        ("assigned_to", AutocompleteSelectFilter),
        ("customer_logins__login_date", CustomerLoginDateFilter),
        CustomerLoginCounterFilter,
        ("name", FieldTextFilter),
        ("language", AutocompleteSelectFilter),
        ("ftd_date", RangeDateTimeFilter),
        ("ftd_amount", RangeNumericFilter),
    )

    actions = ["export_to_csv"]

    def export_to_csv(self, request, queryset):
        if not (
            request.user.is_superuser
            or self._is_other_role(request)
            or request.user.has_perm("leads.view_customerlogin")
            or request.user.has_perm("leads.view_lead")
            or request.user.has_perm("leads.change_lead")
        ):
            from django.core.exceptions import PermissionDenied
            raise PermissionDenied

        import csv
        import io
        from django.http import StreamingHttpResponse
        from django.utils import timezone

        headers = [
            "Lead ID", "Name", "Account ID", "Lead Assigned To", "Language",
            "FTD Date", "FTD Amount", "Login Counter", "Latest Login Time",
            "Call Attempts", "Last Called At", "Remark (Latest)",
        ]

        chunk_size = 1000
        flush_every = 500

        queryset = queryset.select_related(
            "source", "language", "assigned_to", "assigned_team"
        ).prefetch_related(
            "assigned_to__agent_profile__team__team_leaders"
        )

        def row_iter():
            yield "\ufeff"
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(headers)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)

            rows_in_buffer = 0
            for lead in queryset.iterator(chunk_size=chunk_size):
                remark = str(getattr(lead, "_latest_login_call_remark", "") or "").strip()
                if not remark:
                    remark = str(getattr(lead, "_login_notification_message", "") or "").strip()

                writer.writerow(
                    [
                        lead.lead_code,
                        lead.name or "-",
                        lead.ark_account_id or "-",
                        str(lead.assigned_to) if lead.assigned_to_id else "-",
                        lead.language.name if lead.language_id and lead.language else "-",
                        timezone.localtime(lead.ftd_date).strftime("%Y-%m-%d %I:%M %p") if lead.ftd_date else "-",
                        f"{lead.ftd_amount:.2f}" if lead.ftd_amount else "-",
                        str(getattr(lead, "_login_count", 0) or 0),
                        timezone.localtime(getattr(lead, "_latest_login_time", None)).strftime("%Y-%m-%d %I:%M %p") if getattr(lead, "_latest_login_time", None) else "-",
                        str(int(getattr(lead, "_login_call_count", 0) or 0)),
                        timezone.localtime(getattr(lead, "_last_called_at", None)).strftime("%Y-%m-%d %H:%M:%S") if getattr(lead, "_last_called_at", None) else "-",
                        remark or "-",
                    ]
                )
                rows_in_buffer += 1
                if rows_in_buffer >= flush_every:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate(0)
                    rows_in_buffer = 0

            remaining = buffer.getvalue()
            if remaining:
                yield remaining

        filename = f"customer_login_export_{timezone.now():%Y%m%d_%H%M%S}.csv"
        response = StreamingHttpResponse(row_iter(), content_type="text/csv; charset=utf-8")
        response["X-Accel-Buffering"] = "no"
        response["Cache-Control"] = "no-cache, no-store, must-revalidate, no-transform"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        response["Content-Encoding"] = "identity"
        response["X-Export-Mode"] = "streaming-csv"
        response["X-Export-Chunk-Rows"] = str(flush_every)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    export_to_csv.short_description = "Export selected to CSV"

    def get_actions(self, request):
        actions = super().get_actions(request)
        if not (
            request.user.is_superuser
            or self._is_other_role(request)
            or request.user.has_perm("leads.view_customerlogin")
            or request.user.has_perm("leads.view_lead")
            or request.user.has_perm("leads.change_lead")
        ):
            if "export_to_csv" in actions:
                del actions["export_to_csv"]
        return actions

    search_fields = (
        "=id",
        "ark_account_id",
        "name",
        "assigned_to__name",
        "assigned_to__email",
    )

    list_display = (
        "lead_id_display",
        "name",
        "account_id_display",
        "lead_assigned_to_display",
        "language_display",
        "ftd_date_display",
        "ftd_amount_display",
        "login_counter_display",
        "latest_login_time_display",
        "call_attempts_display",
        "last_called_at_display",
        "latest_remark_display",
        "call_action",
        "msg_action",
    )

    def has_view_permission(self, request, obj=None):
        if request.user.is_superuser:
            return True
        return (
            request.user.has_perm("leads.view_customerlogin")
            or request.user.has_perm("leads.view_lead")
            or request.user.has_perm("leads.view_failedftd")
        )

    def has_change_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_list_display(self, request):
        return self.list_display

    def get_search_fields(self, request):
        return self.search_fields

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        from django.db.models import Count, OuterRef, Subquery, DateTimeField, Q
        from django.db.models.functions import Coalesce
        from apps.leads.models import CustomerLogin, LeadCall
        from apps.notifications.models import Notification

        qs = self._apply_role_scoped_visibility(request, qs)

        latest_login_time = Subquery(
            CustomerLogin.objects.filter(
                lead=OuterRef('pk'),
                agent=OuterRef('assigned_to')
            ).order_by('-login_date').values('login_date')[:1],
            output_field=DateTimeField()
        )

        login_count = Subquery(
            CustomerLogin.objects.filter(
                lead=OuterRef('pk'),
                agent=OuterRef('assigned_to')
            ).values('lead').annotate(c=Count('id')).values('c')[:1],
            output_field=models.IntegerField()
        )

        if self._is_pure_agent(request):
            login_call_count_filter = Q(
                calls__agent=request.user,
                calls__call_connected=True,
                calls__call_source='customer_login',
            )
            latest_login_call_subquery = LeadCall.objects.filter(
                lead_id=OuterRef('pk'),
                agent=request.user,
                call_connected=True,
                call_source='customer_login',
            ).order_by('-placed_at', '-id')
            last_called_at_subquery = LeadCall.objects.filter(
                lead_id=OuterRef('pk'),
                agent=request.user,
                call_source='customer_login',
            ).order_by('-placed_at', '-id')
            notification_filter = Q(
                user=request.user,
                reference_id=OuterRef('pk'),
                type='lead',
                action='call',
                extra_data__call_source='customer_login',
            )
        else:
            login_call_count_filter = Q(
                calls__call_connected=True,
                calls__call_source='customer_login',
            )
            latest_login_call_subquery = LeadCall.objects.filter(
                lead_id=OuterRef('pk'),
                call_connected=True,
                call_source='customer_login',
            ).order_by('-placed_at', '-id')
            last_called_at_subquery = LeadCall.objects.filter(
                lead_id=OuterRef('pk'),
                call_source='customer_login',
            ).order_by('-placed_at', '-id')
            notification_filter = Q(
                reference_id=OuterRef('pk'),
                type='lead',
                action='call',
                extra_data__call_source='customer_login',
            )

        _login_call_count = Count('calls', filter=login_call_count_filter, distinct=True)
        _latest_login_call_remark = Subquery(latest_login_call_subquery.values('call_remark')[:1])
        _last_called_at = Subquery(last_called_at_subquery.values('placed_at')[:1], output_field=DateTimeField())
        _login_notification_message = Subquery(
            Notification.objects.filter(notification_filter).order_by('-created_at').values('message')[:1]
        )

        qs = qs.annotate(
            _latest_login_time=latest_login_time,
            _login_count=Coalesce(login_count, 0),
            _login_call_count=_login_call_count,
            _latest_login_call_remark=_latest_login_call_remark,
            _last_called_at=_last_called_at,
            _login_notification_message=_login_notification_message,
        )

        return qs

    def _get_export_queryset(self, request, params=None, limit=None, offset=None):
        from django.db.models import Count, OuterRef, Subquery, DateTimeField, Q
        from django.db.models.functions import Coalesce
        from apps.leads.models import CustomerLogin, LeadCall, LeadAssignment
        from apps.notifications.models import Notification

        queryset = CustomerLoginLead.objects.select_related(
            "source", "language", "assigned_to", "assigned_team"
        ).prefetch_related(
            "assigned_to__agent_profile__team__team_leaders"
        )
        queryset = self._apply_role_scoped_visibility(request, queryset)

        latest_call_subquery = LeadCall.objects.filter(lead_id=models.OuterRef("pk")).order_by("-placed_at", "-id")
        active_assignment_subquery = (
            LeadAssignment.objects.filter(lead_id=models.OuterRef("pk"), is_active=True).order_by("-assigned_at", "-id")
        )
        previous_assignment_subquery = (
            LeadAssignment.objects.filter(lead_id=models.OuterRef("pk"), is_active=False).order_by("-assigned_at", "-id")
        )

        latest_login_time = Subquery(
            CustomerLogin.objects.filter(
                lead=OuterRef('pk'),
                agent=OuterRef('assigned_to')
            ).order_by('-login_date').values('login_date')[:1],
            output_field=DateTimeField()
        )

        login_count = Subquery(
            CustomerLogin.objects.filter(
                lead=OuterRef('pk'),
                agent=OuterRef('assigned_to')
            ).values('lead').annotate(c=Count('id')).values('c')[:1],
            output_field=models.IntegerField()
        )

        if self._is_pure_agent(request):
            login_call_count_filter = Q(
                calls__agent=request.user,
                calls__call_connected=True,
                calls__call_source='customer_login',
            )
            latest_login_call_subquery = LeadCall.objects.filter(
                lead_id=OuterRef('pk'),
                agent=request.user,
                call_connected=True,
                call_source='customer_login',
            ).order_by('-placed_at', '-id')
            last_called_at_subquery = LeadCall.objects.filter(
                lead_id=OuterRef('pk'),
                agent=request.user,
                call_source='customer_login',
            ).order_by('-placed_at', '-id')
            notification_filter = Q(
                user=request.user,
                reference_id=OuterRef('pk'),
                type='lead',
                action='call',
                extra_data__call_source='customer_login',
            )
        else:
            login_call_count_filter = Q(
                calls__call_connected=True,
                calls__call_source='customer_login',
            )
            latest_login_call_subquery = LeadCall.objects.filter(
                lead_id=OuterRef('pk'),
                call_connected=True,
                call_source='customer_login',
            ).order_by('-placed_at', '-id')
            last_called_at_subquery = LeadCall.objects.filter(
                lead_id=OuterRef('pk'),
                call_source='customer_login',
            ).order_by('-placed_at', '-id')
            notification_filter = Q(
                reference_id=OuterRef('pk'),
                type='lead',
                action='call',
                extra_data__call_source='customer_login',
            )

        _login_call_count = Count('calls', filter=login_call_count_filter, distinct=True)
        _latest_login_call_remark = Subquery(latest_login_call_subquery.values('call_remark')[:1])
        _last_called_at = Subquery(last_called_at_subquery.values('placed_at')[:1], output_field=DateTimeField())
        _login_notification_message = Subquery(
            Notification.objects.filter(notification_filter).order_by('-created_at').values('message')[:1]
        )

        queryset = queryset.annotate(
            _call_attempts=models.Count(
                "calls",
                filter=models.Q(calls__call_connected=True),
                distinct=True,
            ),
            _latest_call_remark=models.Subquery(latest_call_subquery.values("call_remark")[:1]),
            _active_rule_id=models.Subquery(active_assignment_subquery.values("rule_id")[:1]),
            _active_rule_name=models.Subquery(active_assignment_subquery.values("rule__name")[:1]),
            _active_assignment_assigned_at=models.Subquery(active_assignment_subquery.values("assigned_at")[:1]),
            _previous_agent_id=models.Subquery(previous_assignment_subquery.values("agent_id")[:1]),
            _latest_login_time=latest_login_time,
            _login_count=Coalesce(login_count, 0),
            _login_call_count=_login_call_count,
            _latest_login_call_remark=_latest_login_call_remark,
            _last_called_at=_last_called_at,
            _login_notification_message=_login_notification_message,
        )

        queryset = apply_dynamic_filters(queryset, params if params is not None else request.GET)

        if offset:
            queryset = queryset[offset:]
        if limit:
            queryset = queryset[:limit]

        return queryset

    def export_leads_view(self, request):
        if not (
            request.user.is_superuser
            or self._is_other_role(request)
            or request.user.has_perm("leads.view_customerlogin")
            or request.user.has_perm("leads.view_lead")
            or request.user.has_perm("leads.change_lead")
        ):
            return JsonResponse({"ok": False, "error": "Permission denied"}, status=403)

        selected_ids = [int(v) for v in request.GET.getlist("e") if v.isdigit()]

        headers = [
            "Lead ID", "Name", "Account ID", "Lead Assigned To", "Language",
            "FTD Date", "FTD Amount", "Login Counter", "Latest Login Time",
            "Call Attempts", "Last Called At", "Remark (Latest)",
        ]

        chunk_size = 1000
        flush_every = 500
        export_params = self._export_request_params(request)

        if selected_ids:
            params = {"id__in": selected_ids}
        else:
            params = export_params

        queryset = self._get_export_queryset(request, params=params)

        def row_iter():
            yield "\ufeff"
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            writer.writerow(headers)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)

            rows_in_buffer = 0
            for lead in queryset.iterator(chunk_size=chunk_size):
                remark = str(getattr(lead, "_latest_login_call_remark", "") or "").strip()
                if not remark:
                    remark = str(getattr(lead, "_login_notification_message", "") or "").strip()

                writer.writerow(
                    [
                        lead.lead_code,
                        lead.name or "-",
                        lead.ark_account_id or "-",
                        str(lead.assigned_to) if lead.assigned_to_id else "-",
                        lead.language.name if lead.language_id and lead.language else "-",
                        timezone.localtime(lead.ftd_date).strftime("%Y-%m-%d %I:%M %p") if lead.ftd_date else "-",
                        f"{lead.ftd_amount:.2f}" if lead.ftd_amount else "-",
                        str(getattr(lead, "_login_count", 0) or 0),
                        timezone.localtime(getattr(lead, "_latest_login_time", None)).strftime("%Y-%m-%d %I:%M %p") if getattr(lead, "_latest_login_time", None) else "-",
                        str(int(getattr(lead, "_login_call_count", 0) or 0)),
                        timezone.localtime(getattr(lead, "_last_called_at", None)).strftime("%Y-%m-%d %H:%M:%S") if getattr(lead, "_last_called_at", None) else "-",
                        remark or "-",
                    ]
                )
                rows_in_buffer += 1
                if rows_in_buffer >= flush_every:
                    yield buffer.getvalue()
                    buffer.seek(0)
                    buffer.truncate(0)
                    rows_in_buffer = 0

            remaining = buffer.getvalue()
            if remaining:
                yield remaining

        filename = f"customer_login_export_{timezone.now():%Y%m%d_%H%M%S}.csv"
        response = StreamingHttpResponse(row_iter(), content_type="text/csv; charset=utf-8")
        response["X-Accel-Buffering"] = "no"
        response["Cache-Control"] = "no-cache, no-store, must-revalidate, no-transform"
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        response["Content-Encoding"] = "identity"
        response["X-Export-Mode"] = "streaming-csv"
        response["X-Export-Chunk-Rows"] = str(flush_every)
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response

    @admin.display(description="Language", ordering="language__name")
    def language_display(self, obj: Lead) -> str:
        if obj.language_id and obj.language:
            return obj.language.name
        return "-"

    @admin.display(description="Login Counter", ordering="_login_count")
    def login_counter_display(self, obj: Lead) -> str:
        return str(getattr(obj, "_login_count", 0))

    @admin.display(description="Latest Login Time", ordering="_latest_login_time")
    def latest_login_time_display(self, obj: Lead) -> str:
        val = getattr(obj, "_latest_login_time", None)
        if not val:
            return "-"
        return timezone.localtime(val).strftime("%Y-%m-%d %I:%M %p")

    @admin.display(description="No of Call Attempts", ordering="_login_call_count")
    def call_attempts_display(self, obj: Lead) -> str:
        attempts = int(getattr(obj, "_login_call_count", 0) or 0)
        history_url = self._reverse_url("call_followup_data", args=[obj.id])
        return format_html(
            '<button type="button" class="smartflo-call-attempts-btn js-smartflo-call-history-btn" '
            'data-history-url="{}" title="View call history">{}</button>',
            history_url,
            attempts,
        )

    @admin.display(description="Last Called At", ordering="_last_called_at")
    def last_called_at_display(self, obj: Lead) -> str:
        last_call = getattr(obj, "_last_called_at", None)
        if not last_call:
            return "-"
        return timezone.localtime(last_call).strftime("%Y-%m-%d %H:%M:%S")

    @admin.display(description="Remark (Latest)", ordering="_latest_login_call_remark")
    def latest_remark_display(self, obj: Lead) -> str:
        remark = str(getattr(obj, "_latest_login_call_remark", "") or "").strip()
        if not remark:
            remark = str(getattr(obj, "_login_notification_message", "") or "").strip()
        return remark or "-"

    def _visible_lead_for_followup(self, request, lead_id: int) -> Lead | None:
        lead = self._visible_lead_for_request(request, lead_id)
        if lead:
            return lead
        lead = Lead.objects.filter(id=lead_id).first()
        if lead:
            if LeadCall.objects.filter(lead_id=lead_id, agent=request.user).exists():
                return lead
        return None

    def call_followup_data_view(self, request, lead_id: int):
        if request.method != "GET":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        lead = self._visible_lead_for_followup(request, lead_id)
        if not lead:
            return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)
        return JsonResponse(
            {
                "ok": True,
                "lead_id": lead.id,
                "lead_status": lead.status,
                "status_options": [{"value": value, "label": label} for value, label in LeadStatus.choices],
                "call_history": self._serialize_call_history(lead, request),
                "lead_meta": self._serialize_lead_meta(lead),
                "view_only": True,
            },
            status=200,
        )

    def call_followup_modal_view(self, request, lead_id: int):
        if request.method != "GET":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        lead = self._visible_lead_for_followup(request, lead_id)
        if not lead:
            return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)
        pending_notification = Notification.objects.filter(
            user=request.user,
            type="lead",
            action="remark_pending",
            reference_id=lead_id,
            is_cleared=False,
        ).first()
        call_id = None
        view_only = False
        if pending_notification:
            call = LeadCall.objects.filter(
                lead_id=lead_id, agent=request.user, remark_pending=True
            ).order_by("-id").first()
            if call:
                call_id = call.id
                if not call.is_outgoing and lead.assigned_to_id != request.user.id:
                    view_only = True
        return JsonResponse(
            {
                "ok": True,
                "lead_id": lead.id,
                "call_id": call_id,
                "lead_status": lead.status,
                "status_options": [{"value": value, "label": label} for value, label in LeadStatus.choices],
                "call_history": self._serialize_call_history(lead, request),
                "lead_meta": self._serialize_lead_meta(lead),
                "followup_url": self._reverse_url("call_followup", args=[lead.id]),
                "max_reminder_dt": self._get_max_reminder_dt(lead, request.user),
                "view_only": view_only,
            },
            status=200,
        )

    def call_followup_view(self, request, lead_id: int):
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        lead = self._visible_lead_for_followup(request, lead_id)
        if not lead:
            return JsonResponse({"ok": False, "error": "Lead not found"}, status=404)
        can_call, reason = can_user_place_call_for_lead(lead=lead, actor=request.user)
        if not can_call:
            return JsonResponse({"ok": False, "error": reason}, status=403)
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            return JsonResponse({"ok": False, "error": "Invalid JSON payload"}, status=400)
        raw_call_id = payload.get("call_id")
        raw_status = str(payload.get("status") or "").strip()
        raw_remark = str(payload.get("remark") or "").strip()
        raw_reminder_at = payload.get("reminder_at")
        raw_reminder_note = str(payload.get("reminder_note") or "").strip()
        if not str(raw_call_id or "").isdigit():
            return JsonResponse({"ok": False, "error": "Invalid call id"}, status=400)
        call_id = int(raw_call_id)
        if not raw_remark:
            return JsonResponse({"ok": False, "error": "Call remark is required"}, status=400)
        valid_status_values = {value for value, _ in LeadStatus.choices}
        if raw_status not in valid_status_values:
            return JsonResponse({"ok": False, "error": "Invalid lead status"}, status=400)
        reminder_dt = None
        if raw_status == LeadStatus.FOLLOW_UP:
            if not raw_reminder_at:
                return JsonResponse({"ok": False, "error": "Reminder date and time is required for Follow Up status"}, status=400)
            reminder_dt = parse_datetime(str(raw_reminder_at))
            if not reminder_dt:
                return JsonResponse({"ok": False, "error": "Invalid reminder datetime"}, status=400)
            if timezone.is_naive(reminder_dt):
                reminder_dt = timezone.make_aware(reminder_dt, timezone.get_current_timezone())
            if reminder_dt <= timezone.now():
                return JsonResponse({"ok": False, "error": "Reminder time must be in the future."}, status=400)
        call = LeadCall.objects.filter(id=call_id, lead_id=lead.id).first()
        if not call:
            return JsonResponse({"ok": False, "error": "Call record not found"}, status=404)
        try:
            with transaction.atomic():
                old_status = lead.status
                if lead.status != raw_status:
                    lead.status = raw_status
                    lead.save(update_fields=["status", "updated_at"])
                    LeadActivity.objects.create(
                        lead=lead,
                        type=LeadActivityType.STATUS_CHANGE,
                        metadata={
                            "from_status": old_status,
                            "to_status": raw_status,
                            "source": "lead_call_followup_modal",
                        },
                        created_by=request.user,
                    )
                call.call_remark = raw_remark
                call.remark_pending = False
                call.save(update_fields=["call_remark", "remark_pending"])
                LeadActivity.objects.create(
                    lead=lead,
                    type=LeadActivityType.CALL,
                    metadata={
                        "event": "call_remark_added",
                        "call_id": call.id,
                        "source": "lead_call_followup_modal",
                    },
                    created_by=request.user,
                )
                from apps.notifications.services.notification_service import clear_remark_pending_notification
                clear_remark_pending_notification(user_id=request.user.id, lead_id=lead.id)
                notify_group(
                    group_name=f"agent_{request.user.id}",
                    payload={
                        "type": "remark_cleared",
                        "call_id": call.id,
                    },
                )
                if reminder_dt:
                    complete_active_reminders_for_user(lead=lead, actor=request.user)
                    create_lead_reminder(
                        lead=lead,
                        actor=request.user,
                        remind_at=reminder_dt,
                        note=raw_reminder_note,
                    )
        except ValueError as exc:
            return JsonResponse({"ok": False, "error": str(exc)}, status=400)
        return JsonResponse(
            {
                "ok": True,
                "lead_status": lead.status,
                "call_history": self._serialize_call_history(lead, request),
            },
            status=200,
        )

    def _serialize_call_history(self, lead: Lead, request=None, *, limit: int = 20, viewer=None) -> list[dict]:
        calls = (
            LeadCall.objects.filter(lead_id=lead.id, call_source="customer_login")
            .select_related("agent")
            .order_by("-placed_at", "-id")
        )
        calls = self._scope_history_for_viewer(
            calls, request, agent_field="agent", creator_field="agent", viewer=viewer
        )
        calls = calls[:limit]
        rows: list[dict] = []
        for call in calls:
            rows.append(
                {
                    "placed_at": timezone.localtime(call.placed_at).strftime("%Y-%m-%d %H:%M:%S"),
                    "agent_name": str(call.agent) if call.agent else "-",
                    "status": call.status or "-",
                    "outbound_sec": call.outbound_sec if call.outbound_sec is not None else "-",
                    "is_outgoing": call.is_outgoing,
                    "inbound_sec": call.inbound_sec if call.inbound_sec is not None else "-",
                    "call_remark": call.call_remark or "-",
                    "recording_url": call.recording_url or "",
                }
            )
        return rows

    def _serialize_lead_meta(self, lead: Lead) -> dict:
        latest = (
            CustomerLogin.objects.filter(lead=lead, agent=lead.assigned_to)
            .order_by("-login_date")
            .first()
        )
        return {
            "id": lead.lead_code,
            "name": lead.name or "-",
            "account_id": lead.ark_account_id or "-",
            "source": lead.source.name if lead.source_id and lead.source else "-",
            "language": lead.language.name if lead.language_id and lead.language else "-",
            "login_date": (
                timezone.localtime(latest.login_date).strftime("%Y-%m-%d %I:%M %p") if latest else "-"
            ),
            "ftd_date": (
                timezone.localtime(lead.ftd_date).strftime("%Y-%m-%d %I:%M %p") if lead.ftd_date else "-"
            ),
            "ftd_amount": f"{lead.ftd_amount:.2f}" if lead.ftd_amount else "-",
        }

    @admin.display(description="Webhook Events (By Mobile)")
    def webhook_events_table(self, obj: Lead) -> str:
        if not obj or not obj.pk:
            return "-"
        from apps.integrations.constants import WebhookSource
        events = list(
            WebhookEvent.objects.filter(mobile_number=obj.mobile, source=WebhookSource.CUSTOMER_LOGIN)
            .only("id", "lead_source", "external_event_id", "status", "received_at", "processed_at", "payload")
            .order_by("-received_at")
        )
        if not events:
            return "No webhook events found for this lead."
        rows = []
        for event in events:
            event_url = reverse("admin:integrations_webhookevent_change", args=[event.id])
            payload_text = json.dumps(event.payload or {}, ensure_ascii=False, indent=2, sort_keys=True)
            payload_preview = format_html(
                '<details class="group">'
                '<summary class="cursor-pointer font-medium text-primary-600 dark:text-primary-500">View payload</summary>'
                '<pre class="bg-base-50 border border-base-200 mt-2 max-h-80 overflow-auto p-3 rounded-default text-xs '
                'dark:bg-white/[.02] dark:border-base-800">{}</pre>'
                "</details>",
                payload_text,
            )
            status_chip = format_html(
                '<span class="inline-block font-semibold rounded-default text-[11px] uppercase whitespace-nowrap '
                'bg-base-100 text-base-700 dark:bg-base-500/20 dark:text-base-200 px-2 py-1">{}</span>',
                event.status,
            )
            rows.append(
                (
                    event_url,
                    event.id,
                    event.lead_source or "-",
                    event.external_event_id or "-",
                    status_chip,
                    timezone.localtime(event.received_at).strftime("%Y-%m-%d %H:%M:%S"),
                    timezone.localtime(event.processed_at).strftime("%Y-%m-%d %H:%M:%S") if event.processed_at else "-",
                    payload_preview,
                )
            )
        body = format_html_join(
            "",
            '<tr class="block border border-base-200 mb-3 rounded-default shadow-xs lg:table-row lg:border-none '
            'lg:mb-0 lg:shadow-none dark:border-base-800">'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">'
            '<a href="{}">{}</a></td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            '<td class="align-middle flex border-t border-base-200 px-3 py-2 lg:table-cell lg:border-t dark:border-base-800">{}</td>'
            "</tr>",
            rows,
        )
        return format_html(
            '<div class="overflow-x-auto border border-base-200 rounded-default shadow-xs dark:border-base-800">'
            '<table class="w-full border-spacing-none border-separate">'
            '<thead class="hidden lg:table-header-group text-base-900 dark:text-base-100">'
            '<tr class="bg-base-50 dark:bg-white/[.02]">'
            '<th class="px-3 py-2 text-left">ID</th>'
            '<th class="px-3 py-2 text-left">Lead Source</th>'
            '<th class="px-3 py-2 text-left">External Event ID</th>'
            '<th class="px-3 py-2 text-left">Status</th>'
            '<th class="px-3 py-2 text-left">Received</th>'
            '<th class="px-3 py-2 text-left">Processed</th>'
            '<th class="px-3 py-2 text-left">Payload</th>'
            "</tr></thead>"
            "<tbody>{}</tbody>"
            "</table></div>",
            body,
        )

    def get_readonly_fields(self, request, obj=None):
        base = list(super().get_readonly_fields(request, obj))
        if request.user.is_superuser and "webhook_events_table" not in base:
            base.append("webhook_events_table")
        return base


class LeadColumnPermissionForm(forms.ModelForm):
    allowed_columns_select = forms.MultipleChoiceField(
        choices=[],
        widget=forms.CheckboxSelectMultiple,
        required=False,
        label="Allowed Columns"
    )

    class Meta:
        model = LeadColumnPermission
        fields = ("group", "is_active", "allowed_columns_select")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        choices = []
        for key in LeadAdmin.DEFAULT_LIST_DISPLAY:
            label = key.replace("_", " ").title()
            if key == "lead_id_display":
                label = "Lead ID"
            elif key == "account_id_display":
                label = "Account ID"
            elif key == "account_open_date_display":
                label = "Account Open Date"
            elif key == "lead_assigned_to_display":
                label = "Assigned To"
            elif key == "team_display":
                label = "Team"
            elif key == "assignment_date_display":
                label = "Assignment Date"
            elif key == "first_call_time_diff_display":
                label = "1st Call Time Diff"
            elif key == "team_leader_display":
                label = "Team Leader"
            elif key == "active_assignment_rule_display":
                label = "Active Assignment Rule"
            elif key == "is_assignable_display":
                label = "Is Assignable"
            elif key == "creation_date_display":
                label = "Creation Date"
            elif key == "ftd_amount_display":
                label = "FTD Amount"
            elif key == "ftd_date_display":
                label = "FTD Date"
            elif key == "call_attempts_display":
                label = "Call Attempts"
            elif key == "last_called_at_display":
                label = "Last Called At"
            elif key == "latest_remark_display":
                label = "Latest Remark"
            choices.append((key, label))
        self.fields["allowed_columns_select"].choices = choices

        if self.instance and self.instance.pk:
            self.fields["allowed_columns_select"].initial = self.instance.allowed_columns
        else:
            self.fields["allowed_columns_select"].initial = list(LeadAdmin.DEFAULT_LIST_DISPLAY)

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.allowed_columns = self.cleaned_data.get("allowed_columns_select") or []
        if commit:
            instance.save()
        return instance


@admin.register(LeadColumnPermission)
class LeadColumnPermissionAdmin(ModelAdmin):
    form = LeadColumnPermissionForm
    list_display = ("group", "is_active", "allowed_columns_summary")

    def allowed_columns_summary(self, obj):
        if not obj.allowed_columns:
            return "Everything Visible (Default)"
        return ", ".join(obj.allowed_columns)
    allowed_columns_summary.short_description = "Allowed Columns"
