from __future__ import annotations

import csv
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import admin
from django.contrib.admin.views.decorators import staff_member_required
import json
from django.db import models
from django.db.models import F, Value
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.main.models import AgentLanguage, Grade, Team
from apps.utils.filters import parse_multi_values
from .models import LiveReport
from .models import HistoricalReport
from .models import ReportListPreference
from .registry import AGENT_SUMMARY, ATTEMPT_DISTRIBUTION, COLUMN_LABELS, HISTORICAL_SUMMARY, REPORTS
from .services.agent_summary import report_queryset as agent_summary_qs
from .services.historical_summary import report_queryset as historical_summary_qs
from .services.historical_summary import resolve_date_window
from .services.attempt_distribution import report_queryset as attempt_distribution_qs

REPORTS_MAINTENANCE_MODE = False
REPORTS_MAINTENANCE_MESSAGE = "Live reports are temporarily under maintenance."



def can_access_reports(user) -> bool:
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser or is_other_role(user):
        return True
    if user.has_perm('reports.view_livereport') or user.has_perm('reports.view_historicalreport'):
        return True
    return bool(user.is_staff and _is_non_agent_user(user))


class ReportsAdminView:
    per_page_options = (10, 20, 50, 100)

    TEXT_OPS = {"exact", "ne", "icontains", "not_icontains", "is_empty", "is_not_empty"}
    NUMBER_OPS = {"exact", "ne", "lt", "lte", "gt", "gte", "between", "not_between", "is_empty", "is_not_empty"}

    IGNORE_COLS = {'sno', 'agent_name', 'team_leader', 'agent_grade', 'call_status', 'language', 'source', 'remark'}
    DURATION_COLS = {
        'logged_in_time': {'parse_fmt': '%I:%M:%S %p'},
        'last_call_time': {'parse_fmt': '%I:%M:%S %p'},
        'talktime': {'parse_fmt': None},
        'outbound_talktime': {'parse_fmt': None},
        'inbound_talktime': {'parse_fmt': None},
        'average_talktime': {'raw_sec': True},
        'average_outbound_talktime': {'raw_sec': True},
        'average_inbound_talktime': {'raw_sec': True},
    }
    AVG_COLS = {
        # Live Report
        "total_calls",
        "answered_calls",
        "missed_calls",
        "outbound_total_calls",
        "outbound_answered_calls",
        "outbound_missed_calls",
        "inbound_total_calls",
        "inbound_answered_calls",
        "inbound_missed_calls",
        # Historical Report
        "average_calls",
        "average_answered_calls",
        "average_missed_calls",
        "average_outbound_calls",
        "average_outbound_answered_calls",
        "average_outbound_missed_calls",
        "average_inbound_calls",
        "average_inbound_answered_calls",
        "average_inbound_missed_calls",
    }

    FIELD_DEFS = {
        "agent_name": {"type": "select", "lookup": "id"},
        "team_name": {"type": "select", "lookup": "agent_profile__team_id"},
        "team": {"type": "select", "lookup": "agent_profile__team_id"},
        "team_leader": {"type": "select", "lookup": "team_leader"},
        "agent_grade": {"type": "select", "lookup": "agent_grade"},
        "call_status": {"type": "select", "lookup": "call_status"},
        "language": {"type": "select", "lookup": "language"},
        "logged_in_time": {"type": "datetime", "lookup": "logged_in_time"},
        "last_call_time": {"type": "datetime", "lookup": "last_call_time"},
        "total_active_assignments": {"type": "number", "lookup": "total_active_assignments"},
        "todays_lead_assigned": {"type": "number", "lookup": "todays_lead_assigned"},
        "todays_lead_claimed": {"type": "number", "lookup": "todays_lead_claimed"},
        "todays_created_leads": {"type": "number", "lookup": "todays_created_leads"},
        "todays_follow_up": {"type": "number", "lookup": "todays_follow_up"},
        "total_calls": {"type": "number", "lookup": "total_calls"},
        "answered_calls": {"type": "number", "lookup": "answered_calls"},
        "missed_calls": {"type": "number", "lookup": "missed_calls"},
        "talktime": {"type": "number", "lookup": "talktime_sec"},
        "outbound_total_calls": {"type": "number", "lookup": "outbound_total_calls"},
        "outbound_answered_calls": {"type": "number", "lookup": "outbound_answered_calls"},
        "outbound_missed_calls": {"type": "number", "lookup": "outbound_missed_calls"},
        "outbound_talktime": {"type": "number", "lookup": "outbound_talktime_sec"},
        "inbound_total_calls": {"type": "number", "lookup": "inbound_total_calls"},
        "inbound_answered_calls": {"type": "number", "lookup": "inbound_answered_calls"},
        "inbound_missed_calls": {"type": "number", "lookup": "inbound_missed_calls"},
        "inbound_talktime": {"type": "number", "lookup": "inbound_talktime_sec"},
        "todays_total_ftd": {"type": "number", "lookup": "todays_total_ftd"},
        "todays_total_ftd_amount": {"type": "number", "lookup": "todays_total_ftd_amount"},
        "ftd_from_todays_assigned": {"type": "number", "lookup": "ftd_from_todays_assigned"},
        "ftd_amount_from_todays_assigned": {"type": "number", "lookup": "ftd_amount_from_todays_assigned"},
        "lead_claimed": {"type": "number", "lookup": "lead_claimed"},
        "historical_lead_assigned": {"type": "number", "lookup": "historical_lead_assigned"},
        "historical_claimed_leads": {"type": "number", "lookup": "historical_claimed_leads"},
        "historical_created_leads": {"type": "number", "lookup": "historical_created_leads"},
        "zero_attempt": {"type": "number", "lookup": "zero_attempt"},
        "one_attempt": {"type": "number", "lookup": "one_attempt"},
        "two_attempt": {"type": "number", "lookup": "two_attempt"},
        "three_attempt": {"type": "number", "lookup": "three_attempt"},
        "four_attempt": {"type": "number", "lookup": "four_attempt"},
        "five_plus_attempt": {"type": "number", "lookup": "five_plus_attempt"},
        "follow_up_count": {"type": "number", "lookup": "follow_up_count"},
        "average_calls": {"type": "number", "lookup": "average_calls"},
        "average_answered_calls": {"type": "number", "lookup": "average_answered_calls"},
        "average_missed_calls": {"type": "number", "lookup": "average_missed_calls"},
        "average_talktime": {"type": "number", "lookup": "average_talktime_sec"},
        "average_outbound_calls": {"type": "number", "lookup": "average_outbound_calls"},
        "average_outbound_answered_calls": {"type": "number", "lookup": "average_outbound_answered_calls"},
        "average_outbound_missed_calls": {"type": "number", "lookup": "average_outbound_missed_calls"},
        "average_outbound_talktime": {"type": "number", "lookup": "average_outbound_talktime_sec"},
        "average_inbound_calls": {"type": "number", "lookup": "average_inbound_calls"},
        "average_inbound_answered_calls": {"type": "number", "lookup": "average_inbound_answered_calls"},
        "average_inbound_missed_calls": {"type": "number", "lookup": "average_inbound_missed_calls"},
        "average_inbound_talktime": {"type": "number", "lookup": "average_inbound_talktime_sec"},
        "total_ftd": {"type": "number", "lookup": "total_ftd"},
        "total_ftd_amount": {"type": "number", "lookup": "total_ftd_amount"},
        "ftd_from_lead_assigned": {"type": "number", "lookup": "ftd_from_lead_assigned"},
        "ftd_amount_from_lead_assigned": {"type": "number", "lookup": "ftd_amount_from_lead_assigned"},
    }

    def _getlist(self, request, key):
        return [str(v or "") for v in request.GET.getlist(key)]

    def _parse_number(self, value):
        raw = str(value or "").strip()
        if not raw:
            return None
        try:
            if "." in raw:
                return Decimal(raw)
            return int(raw)
        except (ValueError, InvalidOperation):
            return None

    def _get_dynamic_filter_rows(self, request):
        indexed_rows: dict[int, dict[str, str | list[str]]] = {}
        for key, values in request.GET.lists():
            cleaned = str(key or "").strip()
            if "_" not in cleaned:
                continue
            base_key, index_str = cleaned.rsplit("_", 1)
            if base_key not in {"df_field", "df_op", "df_value", "df_value2"} or not index_str.isdigit():
                continue
            index = int(index_str)
            row = indexed_rows.setdefault(index, {})
            if base_key == "df_value":
                row[base_key] = [str(v or "").strip() for v in values]
            else:
                row[base_key] = str(values[-1] if values else "").strip()

        if indexed_rows:
            rows: list[dict[str, str | list[str]]] = []
            for index in sorted(indexed_rows):
                row_data = indexed_rows[index]
                field = str(row_data.get("df_field") or "").strip()
                op = str(row_data.get("df_op") or "").strip()
                value2 = str(row_data.get("df_value2") or "").strip()
                raw_values = row_data.get("df_value")
                values = raw_values if isinstance(raw_values, list) else [str(raw_values or "").strip()]
                rows.append(
                    {
                        "field": field,
                        "op": op,
                        "value": [v for v in values if v] if field and op == "exact" else (next((v for v in values if v), "") if values else ""),
                        "value2": value2,
                    }
                )
            return rows

        fields = self._getlist(request, "df_field")
        ops = self._getlist(request, "df_op")
        values = self._getlist(request, "df_value")
        values2 = self._getlist(request, "df_value2")
        size = max(len(fields), len(ops), len(values), len(values2))
        rows = []
        for i in range(size):
            rows.append(
                {
                    "field": fields[i] if i < len(fields) else "",
                    "op": ops[i] if i < len(ops) else "",
                    "value": values[i] if i < len(values) else "",
                    "value2": values2[i] if i < len(values2) else "",
                }
            )
        return rows

    def _apply_dynamic_filters(self, qs, request):
        grouped_select_exact: dict[str, list[str]] = {}
        passthrough_rows: list[tuple[str, str, str | list[str], str]] = []
        for row in self._get_dynamic_filter_rows(request):
            field = row.get("field", "")
            op = row.get("op", "")
            value = row.get("value", "")
            value2 = row.get("value2", "")
            conf = self.FIELD_DEFS.get(field)
            if conf and conf.get("type") == "select" and op == "exact" and value and not value2:
                values = value if isinstance(value, list) else [str(value)]
                grouped_select_exact.setdefault(field, []).extend([str(v) for v in values if str(v)])
                continue
            passthrough_rows.append((field, op, value, value2))

        for field, selected_values in grouped_select_exact.items():
            conf = self.FIELD_DEFS.get(field)
            if not conf:
                continue
            lookup = conf["lookup"]
            if not selected_values:
                continue
            # Special case: language filters on AgentProfile.languages M2M, not on the aggregated annotation
            if field == "language":
                qs = qs.filter(agent_profile__languages__name__in=selected_values)
                continue
            if field in {"team", "team_name"}:
                valid_ids = [int(v) for v in selected_values if str(v).isdigit()]
                if valid_ids:
                    qs = qs.filter(agent_profile__team_id__in=valid_ids)
                continue
            has_annotation = lookup in qs.query.annotations
            has_field = lookup in [f.name for f in qs.model._meta.get_fields()]
            if has_annotation or has_field:
                qs = qs.filter(**{f"{lookup}__in": selected_values})

        for field, op, value, value2 in passthrough_rows:
            conf = self.FIELD_DEFS.get(field)
            if not conf:
                continue
            lookup = conf["lookup"]
            ftype = conf["type"]
            has_annotation = lookup in qs.query.annotations
            has_field = lookup in [f.name for f in qs.model._meta.get_fields()]
            if ftype in {"text", "select"} and op in self.TEXT_OPS:
                if op == "exact" and value:
                    if has_annotation or has_field:
                        qs = qs.filter(**{lookup: value})
                elif op == "ne" and value:
                    if has_annotation or has_field:
                        qs = qs.exclude(**{lookup: value})
                elif op == "icontains" and value:
                    if has_annotation or has_field:
                        qs = qs.filter(**{f"{lookup}__icontains": value})
                elif op == "not_icontains" and value:
                    if has_annotation or has_field:
                        qs = qs.exclude(**{f"{lookup}__icontains": value})
                elif op == "is_empty":
                    if has_annotation or has_field:
                        qs = qs.filter(models.Q(**{f"{lookup}__isnull": True}) | models.Q(**{lookup: ""}))
                elif op == "is_not_empty":
                    if has_annotation or has_field:
                        qs = qs.filter(**{f"{lookup}__isnull": False}).exclude(**{lookup: ""})
            elif ftype == "number" and op in self.NUMBER_OPS:
                n1 = self._parse_number(value)
                n2 = self._parse_number(value2)
                if op == "exact" and n1 is not None:
                    if has_annotation or has_field:
                        qs = qs.filter(**{lookup: n1})
                elif op == "ne" and n1 is not None:
                    if has_annotation or has_field:
                        qs = qs.exclude(**{lookup: n1})
                elif op in {"lt", "lte", "gt", "gte"} and n1 is not None:
                    if has_annotation or has_field:
                        qs = qs.filter(**{f"{lookup}__{op}": n1})
                elif op == "between" and n1 is not None and n2 is not None:
                    if has_annotation or has_field:
                        low, high = min(n1, n2), max(n1, n2)
                        qs = qs.filter(**{f"{lookup}__gte": low, f"{lookup}__lte": high})
                elif op == "not_between" and n1 is not None and n2 is not None:
                    if has_annotation or has_field:
                        low, high = min(n1, n2), max(n1, n2)
                        qs = qs.exclude(**{f"{lookup}__gte": low, f"{lookup}__lte": high})
                elif op == "is_empty":
                    if has_annotation or has_field:
                        qs = qs.filter(**{f"{lookup}__isnull": True})
                elif op == "is_not_empty":
                    if has_annotation or has_field:
                        qs = qs.filter(**{f"{lookup}__isnull": False})
            elif ftype == "datetime":
                d1 = parse_datetime(value)
                d2 = parse_datetime(value2)
                if op == "exact" and d1:
                    if has_annotation or has_field:
                        qs = qs.filter(**{lookup: d1})
                elif op == "ne" and d1:
                    if has_annotation or has_field:
                        qs = qs.exclude(**{lookup: d1})
                elif op in {"lt", "lte", "gt", "gte"} and d1:
                    if has_annotation or has_field:
                        qs = qs.filter(**{f"{lookup}__{op}": d1})
                elif op == "between" and d1 and d2:
                    if has_annotation or has_field:
                        low, high = min(d1, d2), max(d1, d2)
                        qs = qs.filter(**{f"{lookup}__gte": low, f"{lookup}__lte": high})
                elif op == "not_between" and d1 and d2:
                    if has_annotation or has_field:
                        low, high = min(d1, d2), max(d1, d2)
                        qs = qs.exclude(**{f"{lookup}__gte": low, f"{lookup}__lte": high})
        return qs

    MIN_COLUMN_WIDTH_PX = 60
    MAX_COLUMN_WIDTH_PX = 1000

    def _sanitize_column_widths(self, values, report_key: str) -> dict[str, int]:
        if not isinstance(values, dict) or report_key not in REPORTS:
            return {}
        allowed = set(REPORTS[report_key]["columns"])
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

    def _user_selected_columns(self, request, report_key: str) -> list[str]:
        from apps.reports.registry import REPORTS
        if not request.user.is_authenticated or report_key not in REPORTS:
            return list(REPORTS.get(report_key, {}).get("columns", []))
        raw = ReportListPreference.objects.filter(user_id=request.user.id, report_key=report_key).values_list("columns", flat=True).first()
        default = list(REPORTS[report_key]["columns"])
        if not raw:
            return default
        valid = set(REPORTS[report_key]["columns"])
        columns = [c for c in raw if c in valid]
        if "sno" not in columns:
            columns.insert(0, "sno")
        else:
            columns.remove("sno")
            columns.insert(0, "sno")
        return columns if columns else default

    def _user_column_widths(self, request, report_key: str) -> dict[str, int]:
        if not request.user.is_authenticated or report_key not in REPORTS:
            return {}
        try:
            raw = (
                ReportListPreference.objects.filter(user_id=request.user.id, report_key=report_key)
                .values_list("column_widths", flat=True)
                .first()
            )
        except Exception:
            return {}
        return self._sanitize_column_widths(raw, report_key)

    def _column_preferences_view(self, request):
        if request.method != "POST":
            return JsonResponse({"ok": False, "error": "Method not allowed"}, status=405)
        import json
        from apps.reports.registry import REPORTS
        try:
            payload = json.loads(request.body.decode("utf-8") or "{}")
        except Exception:
            return JsonResponse({"ok": False, "error": "Invalid JSON"}, status=400)

        report_key = payload.get("report_key", "")
        if report_key not in REPORTS:
            return JsonResponse({"ok": False, "error": "Invalid report_key"}, status=400)

        if bool(payload.get("reset")):
            ReportListPreference.objects.filter(user_id=request.user.id, report_key=report_key).delete()
            default = list(REPORTS[report_key]["columns"])
            return JsonResponse({"ok": True, "report_key": report_key, "columns": default, "column_widths": {}, "is_default": True})

        has_columns_payload = "columns" in payload
        has_widths_payload = "column_widths" in payload

        if not has_columns_payload and not has_widths_payload:
            return JsonResponse({"ok": False, "error": "Nothing to update."}, status=400)

        existing = ReportListPreference.objects.filter(user_id=request.user.id, report_key=report_key).first()
        default_cols = [c for c in list(REPORTS[report_key]["columns"]) if c != "sno"]

        if has_columns_payload:
            raw_columns = payload.get("columns", [])
            valid = list(REPORTS[report_key]["columns"])
            columns = [c for c in raw_columns if c in valid]
            columns = list(dict.fromkeys(columns))
            columns = [c for c in columns if c != "sno"]
        else:
            columns = existing.columns if (existing and existing.columns) else default_cols

        if has_widths_payload:
            widths = self._sanitize_column_widths(payload.get("column_widths"), report_key)
        else:
            widths = existing.column_widths if (existing and existing.column_widths) else {}

        is_default = (columns == default_cols) and not widths

        if is_default:
            ReportListPreference.objects.filter(user_id=request.user.id, report_key=report_key).delete()
            return JsonResponse({"ok": True, "report_key": report_key, "columns": [c for c in REPORTS[report_key]["columns"]], "column_widths": {}, "is_default": True})

        ReportListPreference.objects.update_or_create(
            user_id=request.user.id, report_key=report_key,
            defaults={"columns": columns, "column_widths": widths}
        )
        return JsonResponse({"ok": True, "report_key": report_key, "columns": columns, "column_widths": widths, "is_default": False})

    def _service_qs(self, key, request_user, date_window=None, include_inactive=False):
        if key == ATTEMPT_DISTRIBUTION:
            if date_window is None:
                return attempt_distribution_qs(request_user, include_inactive=include_inactive)
            return attempt_distribution_qs(request_user, date_window.get("start_dt"), date_window.get("end_dt"), include_inactive=include_inactive)
        if key == HISTORICAL_SUMMARY:
            if date_window is None:
                date_window = resolve_date_window(request_user)
            return historical_summary_qs(request_user, date_window.get("start_dt"), date_window.get("end_dt"), include_inactive=include_inactive)
        return agent_summary_qs(request_user, include_inactive=include_inactive)

    def _service_qs_from_request(self, key, request):
        if key in (HISTORICAL_SUMMARY, ATTEMPT_DISTRIBUTION):
            window = resolve_date_window(request)
            return self._service_qs(key, request.user, window, include_inactive=True)
        return self._service_qs(key, request.user, include_inactive=False)

    def _format_talktime(self, sec):
        total = int(sec or 0)
        return str(timedelta(seconds=total))

    def _serialize_rows(self, key, qs, columns):
        db_columns = []
        for c in columns:
            if c == "sno":
                continue
            if c == "talktime":
                db_columns.append("talktime_sec")
            elif c == "outbound_talktime":
                db_columns.append("outbound_talktime_sec")
            elif c == "inbound_talktime":
                db_columns.append("inbound_talktime_sec")
            elif c == "average_talktime":
                db_columns.append("average_talktime_sec")
            elif c == "average_outbound_talktime":
                db_columns.append("average_outbound_talktime_sec")
            elif c == "average_inbound_talktime":
                db_columns.append("average_inbound_talktime_sec")
            elif c == "remark":
                db_columns.append("latest_remark")
            else:
                db_columns.append(c)
        rows = []
        for idx, row in enumerate(qs.values(*db_columns), start=1):
            row = dict(row)
            row["sno"] = idx
            if key == HISTORICAL_SUMMARY:
                for tf in ("average_talktime", "average_outbound_talktime", "average_inbound_talktime"):
                    db_sec = f"{tf}_sec"
                    if tf in columns and db_sec in row:
                        row[tf] = self._format_talktime(row.get(db_sec))
                        row.pop(db_sec, None)
            for tf in ("talktime", "outbound_talktime", "inbound_talktime"):
                db_sec = f"{tf}_sec"
                if tf in columns and db_sec in row:
                    row[tf] = self._format_talktime(row.get(db_sec))
                    row.pop(db_sec, None)
            if "latest_remark" in row:
                remarks = row.pop("latest_remark") or []
                if isinstance(remarks, list):
                    formatted_remarks = []
                    for r in remarks:
                        author = r.get("author_name") or "Unknown"
                        msg = r.get("message") or ""
                        if msg:
                            formatted_remarks.append(f"{author}: {msg}")
                    row["remark"] = " | ".join(formatted_remarks) if formatted_remarks else "-"
                else:
                    row["remark"] = str(remarks) if remarks else "-"
            for time_key in ("logged_in_time", "last_call_time"):
                if time_key in row and row[time_key]:
                    row[time_key] = timezone.localtime(row[time_key]).strftime("%I:%M:%S %p")
            rows.append(row)
        return rows

    def _compute_totals(self, key, rows, columns):
        if not rows:
            return {}
        result = {}
        for col in columns:
            if col in self.IGNORE_COLS or col not in self.FIELD_DEFS:
                continue
            field_type = self.FIELD_DEFS[col].get("type", "number")
            if col in self.DURATION_COLS:
                dur_conf = self.DURATION_COLS[col]
                
                # For Live Report, if no login time available, ignore the record from calculation of avg
                active_rows = rows
                if key == AGENT_SUMMARY:
                    active_rows = [r for r in rows if r.get("logged_in_time") not in (None, "")]

                if dur_conf.get("raw_sec"):
                    vals = []
                    for row in active_rows:
                        v = row.get(col)
                        if v is not None and v != "":
                            try:
                                vals.append(int(v))
                            except (ValueError, TypeError):
                                pass
                    if vals:
                        avg = sum(vals) / len(vals)
                        result[col] = self._format_talktime(int(avg))
                    else:
                        result[col] = ""
                else:
                    parse_fmt = dur_conf.get("parse_fmt", "%I:%M:%S %p")
                    secs = []
                    for row in active_rows:
                        v = row.get(col)
                        if v is not None and v != "":
                            try:
                                if parse_fmt == "%I:%M:%S %p":
                                    t = datetime.strptime(str(v), parse_fmt)
                                    secs.append(t.hour * 3600 + t.minute * 60 + t.second)
                                else:
                                    parts = str(v).split(":")
                                    if len(parts) == 3:
                                        secs.append(int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2]))
                            except (ValueError, IndexError, TypeError):
                                pass
                    if secs:
                        avg = sum(secs) / len(secs)
                        if parse_fmt == "%I:%M:%S %p":
                            total_secs = int(avg)
                            hours = (total_secs // 3600) % 24
                            minutes = (total_secs % 3600) // 60
                            seconds = total_secs % 60
                            from datetime import time as dt_time
                            result[col] = dt_time(hours, minutes, seconds).strftime("%I:%M:%S %p")
                        else:
                            result[col] = self._format_talktime(int(avg))
                    else:
                        result[col] = ""
            elif field_type == "number":
                if col in self.AVG_COLS:
                    # For Live Report, if no login time available, ignore the record from calculation of avg
                    active_rows = rows
                    if key == AGENT_SUMMARY:
                        active_rows = [r for r in rows if r.get("logged_in_time") not in (None, "")]

                    vals = []
                    for row in active_rows:
                        v = row.get(col)
                        if v is not None and v != "":
                            try:
                                vals.append(Decimal(str(v)))
                            except (ValueError, InvalidOperation):
                                pass
                    if vals:
                        avg_val = sum(vals) / len(vals)
                        if avg_val % 1 == 0:
                            result[col] = str(int(avg_val))
                        else:
                            result[col] = str(round(avg_val, 2))
                    else:
                        result[col] = "0"
                else:
                    total = Decimal("0")
                    for row in rows:
                        v = row.get(col)
                        if v is not None and v != "":
                            try:
                                total += Decimal(str(v))
                            except (ValueError, InvalidOperation):
                                pass
                    result[col] = str(total)
        return result

    def _apply_filters(self, key, qs, request):
        # Multi-value filters support
        agent_ids = parse_multi_values(request.GET, "agent")
        team_ids = parse_multi_values(request.GET, "team")
        grades = parse_multi_values(request.GET, "grade")
        call_statuses = parse_multi_values(request.GET, "call_status")

        ftd_present = request.GET.get("ftd_present")
        calls_gt = request.GET.get("calls_gt")

        if len(agent_ids) > 1:
            qs = qs.filter(id__in=[int(a) for a in agent_ids])
        elif agent_ids:
            qs = qs.filter(id=int(agent_ids[0]))
        if len(team_ids) > 1:
            qs = qs.filter(agent_profile__team_id__in=[int(t) for t in team_ids])
        elif team_ids:
            qs = qs.filter(agent_profile__team_id=int(team_ids[0]))
        if len(grades) > 1:
            qs = qs.filter(agent_profile__grade__code__in=grades)
        elif grades:
            qs = qs.filter(agent_profile__grade__code=grades[0])
        if len(call_statuses) > 1:
            qs = qs.filter(call_status__in=call_statuses)
        elif call_statuses:
            qs = qs.filter(call_status=call_statuses[0])
        if key == AGENT_SUMMARY and ftd_present in {"0", "1"}:
            if ftd_present == "1":
                qs = qs.filter(todays_total_ftd__gt=0)
            else:
                qs = qs.filter(todays_total_ftd=0)
        if key == AGENT_SUMMARY and calls_gt and calls_gt.isdigit():
            qs = qs.filter(total_calls__gt=int(calls_gt))
        return self._apply_dynamic_filters(qs, request)

    def _get_filter_agent_name_options(self, request, key):
        qs = self._service_qs_from_request(key, request)
        rows = (
            qs.exclude(name__isnull=True)
            .exclude(name="")
            .values("id", "name", "agent_profile__team__name", "agent_profile__team_id")
            .distinct()
            .order_by("name")
        )
        options = []
        for r in rows:
            tname = r.get("agent_profile__team__name")
            label = f"{r['name']} ({tname})" if tname else r["name"]
            opt = {"value": str(r["id"]), "label": label}
            if r.get("agent_profile__team_id"):
                opt["team_id"] = str(r["agent_profile__team_id"])
            options.append(opt)
        return options

    def _get_filter_team_options(self, request, key):
        qs = self._service_qs_from_request(key, request)
        team_ids = (
            qs.exclude(agent_profile__team_id__isnull=True)
            .values_list("agent_profile__team_id", flat=True)
            .distinct()
        )
        teams = Team.objects.filter(id__in=team_ids).order_by("name", "id")
        return [{"value": str(t.id), "label": t.name} for t in teams]

    def _get_filter_team_leader_options(self, request, key):
        qs = self._service_qs_from_request(key, request)
        if "team_leader" in qs.query.annotations:
            names = qs.exclude(team_leader__isnull=True).exclude(team_leader__exact="").exclude(team_leader__exact="-").values_list("team_leader", flat=True).distinct().order_by("team_leader")
        else:
            names = []
        return list(names)

    def _get_filter_source_options(self, request, key):
        qs = self._service_qs_from_request(key, request)
        if "source" in qs.query.annotations:
            sources = qs.exclude(source__isnull=True).exclude(source__exact="").exclude(source__exact="-").values_list("source", flat=True).distinct().order_by("source")
            return list(sources)
        return []

    def _get_filter_language_options(self, request, key):
        return list(AgentLanguage.objects.order_by("name").values_list("name", flat=True))

    def _dynamic_filter_options_payload(self, request, key, columns):
        payload = {}
        for col in columns:
            if col == "agent_name":
                payload[col] = self._get_filter_agent_name_options(request, key)
            elif col in {"team", "team_name"}:
                payload[col] = self._get_filter_team_options(request, key)
            elif col == "team_leader":
                payload[col] = [{"value": v, "label": v} for v in self._get_filter_team_leader_options(request, key)]
            elif col == "agent_grade":
                payload[col] = [{"value": g, "label": g} for g in Grade.objects.order_by("code").values_list("code", flat=True)]
            elif col == "call_status" and key == AGENT_SUMMARY:
                payload[col] = [
                    {"value": "On Call", "label": "On Call"},
                    {"value": "Not on Call", "label": "Not on Call"},
                ]
            elif col == "source":
                payload[col] = [{"value": v, "label": v} for v in self._get_filter_source_options(request, key)]
            elif col == "language":
                payload[col] = [{"value": v, "label": v} for v in self._get_filter_language_options(request, key)]
        return payload

    def _dynamic_filter_initial_rows(self, request):
        rows = []
        for row in self._get_dynamic_filter_rows(request):
            field = row.get("field", "")
            if not field:
                continue
            rows.append({
                "field": field,
                "op": row.get("op", ""),
                "value": row.get("value", ""),
                "value2": row.get("value2", ""),
            })
        return rows

    def view(self, request):
        if not can_access_reports(request.user):
            return JsonResponse({"ok": False, "error": "Forbidden"}, status=403)

        if REPORTS_MAINTENANCE_MODE:
            is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"
            if is_ajax:
                return JsonResponse({"ok": False, "error": REPORTS_MAINTENANCE_MESSAGE}, status=503)
            target = reverse("admin:leads_lead_changelist")
            return redirect(target)

        key = request.GET.get("report") or AGENT_SUMMARY
        if key not in REPORTS:
            key = AGENT_SUMMARY
        columns = self._user_selected_columns(request, key)

        is_ajax = request.headers.get("x-requested-with") == "XMLHttpRequest"
        export_fmt = request.GET.get("format")

        if is_ajax or export_fmt in {"csv", "xlsx"}:
            if key == HISTORICAL_SUMMARY:
                window = resolve_date_window(request)
                if not window["valid"]:
                    if is_ajax:
                        return JsonResponse({"rows": [], "error": "Date selection is required."}, status=400)
                    qs = HistoricalReport.objects.none()
                else:
                    qs = historical_summary_qs(request.user, window["start_dt"], window["end_dt"], include_inactive=True).annotate(
                        average_calls=models.ExpressionWrapper(F("total_calls") / window["days_count"], output_field=models.IntegerField()),
                        average_answered_calls=models.ExpressionWrapper(F("answered_calls") / window["days_count"], output_field=models.IntegerField()),
                        average_missed_calls=models.ExpressionWrapper(F("missed_calls") / window["days_count"], output_field=models.IntegerField()),
                        average_talktime_sec=models.ExpressionWrapper(F("talktime_sec") * 1.0 / window["days_count"], output_field=models.IntegerField()),
                        average_outbound_calls=models.ExpressionWrapper(F("outbound_total_calls") / window["days_count"], output_field=models.IntegerField()),
                        average_outbound_answered_calls=models.ExpressionWrapper(F("outbound_answered_calls") / window["days_count"], output_field=models.IntegerField()),
                        average_outbound_missed_calls=models.ExpressionWrapper(F("outbound_missed_calls") / window["days_count"], output_field=models.IntegerField()),
                        average_outbound_talktime_sec=models.ExpressionWrapper(F("outbound_talktime_sec") * 1.0 / window["days_count"], output_field=models.IntegerField()),
                        average_inbound_calls=models.ExpressionWrapper(F("inbound_total_calls") / window["days_count"], output_field=models.IntegerField()),
                        average_inbound_answered_calls=models.ExpressionWrapper(F("inbound_answered_calls") / window["days_count"], output_field=models.IntegerField()),
                        average_inbound_missed_calls=models.ExpressionWrapper(F("inbound_missed_calls") / window["days_count"], output_field=models.IntegerField()),
                        average_inbound_talktime_sec=models.ExpressionWrapper(F("inbound_talktime_sec") * 1.0 / window["days_count"], output_field=models.IntegerField()),
                    )
                    qs = self._apply_filters(key, qs, request).order_by("agent_name", "id")
            elif key == ATTEMPT_DISTRIBUTION:
                window = resolve_date_window(request)
                qs = self._apply_filters(key, self._service_qs(key, request.user, window, include_inactive=True), request).order_by("agent_name", "id")
            else:
                qs = self._apply_filters(key, self._service_qs(key, request.user, include_inactive=False), request).order_by("agent_name", "id")
        else:
            qs = None

        if export_fmt in {"csv", "xlsx"}:
            fmt = export_fmt
            export_rows = self._serialize_rows(key, qs, columns)
            if fmt == "csv":
                response = HttpResponse(content_type="text/csv")
                response["Content-Disposition"] = f'attachment; filename="{key}.csv"'
                writer = csv.writer(response)
                writer.writerow([COLUMN_LABELS[c] for c in columns])
                for r in export_rows:
                    writer.writerow([r.get(c, "") for c in columns])
                return response

            try:
                import tablib
            except Exception:
                return JsonResponse({"ok": False, "error": "XLSX export requires tablib/openpyxl dependency."}, status=400)
            data = tablib.Dataset(headers=[COLUMN_LABELS[c] for c in columns])
            for r in export_rows:
                data.append([r.get(c, "") for c in columns])
            try:
                xlsx_bytes = data.export("xlsx")
            except Exception:
                return JsonResponse(
                    {
                        "ok": False,
                        "error": "XLSX export is unavailable. Install openpyxl (or tablib[xlsx]) and restart the app.",
                    },
                    status=400,
                )
            response = HttpResponse(xlsx_bytes, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            response["Content-Disposition"] = f'attachment; filename="{key}.xlsx"'
            return response

        if is_ajax:
            rows = self._serialize_rows(key, qs, columns)
            totals = self._compute_totals(key, rows, columns)
            return JsonResponse({"rows": rows, "totals": totals})

        selected_column_widths = self._user_column_widths(request, key)
        default_columns = list(REPORTS[key]["columns"])
        has_custom_columns = (columns != default_columns or bool(selected_column_widths))

        context = {
            **admin.site.each_context(request),
            "title": "Reports",
            "reports": REPORTS,
            "selected_report": key,
            "columns": columns,
            "column_labels": COLUMN_LABELS,
            "rows": [],
            "teams": Team.objects.order_by("name", "id"),
            "grades": ["G1_WFO", "G1_WFH", "G2", "GR"],
            "report_filter_options": self._dynamic_filter_options_payload(request, key, columns),
            "report_filter_rows": self._dynamic_filter_initial_rows(request),
            "date_preset": request.GET.get("date_preset", "today" if key == ATTEMPT_DISTRIBUTION else "this_week"),
            "start_date": request.GET.get("start_date", ""),
            "end_date": request.GET.get("end_date", ""),
            "show_add_remark": _is_non_agent_user(request.user),
            "column_options_json": json.dumps(default_columns),
            "selected_columns_json": json.dumps(columns),
            "selected_column_widths_json": json.dumps(selected_column_widths),
            "has_custom_columns": has_custom_columns,
            "report_column_pref_save_url": reverse("admin:reports_report_column_preferences"),
        }
        return render(request, "admin/reports/index.html", context)


reports_view = ReportsAdminView()


@admin.register(LiveReport)
class LiveReportAdmin(admin.ModelAdmin):
    def has_module_permission(self, request):
        # Staff flag required
        user = request.user
        if not user or not user.is_authenticated or not user.is_staff:
            return False
        if user.is_superuser:
            return True
        return user.has_perm('reports.view_livereport')

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_view_permission(self, request, obj=None):
        return can_access_reports(request.user)

    def get_model_perms(self, request):
        if not can_access_reports(request.user):
            return {}
        # Explicit model perms mapping ensures sidebar visibility for allowed roles
        # without requiring manually assigned auth Permission rows.
        return {"add": False, "change": False, "delete": False, "view": True}

    def changelist_view(self, request, extra_context=None):
        query_string = request.META.get("QUERY_STRING", "").strip()
        target = reverse("admin:reports_index")
        if query_string:
            target = f"{target}?{query_string}"
        return redirect(target)


@admin.register(HistoricalReport)
class HistoricalReportAdmin(LiveReportAdmin):
    def has_module_permission(self, request):
        # Staff flag required; superusers always allowed
        user = request.user
        if not user or not user.is_authenticated or not user.is_staff:
            return False
        if user.is_superuser:
            return True
        return user.has_perm('reports.view_historicalreport')

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def get_model_perms(self, request):
        if not self.has_module_permission(request):
            return {}
        return {"add": False, "change": False, "delete": False, "view": True}

    def changelist_view(self, request, extra_context=None):
        query_string = request.META.get("QUERY_STRING", "").strip()
        base = f"report={HISTORICAL_SUMMARY}&date_preset=this_week"
        target = f"{reverse('admin:reports_index')}?{base}"
        if query_string:
            target = f"{target}&{query_string}"
        return redirect(target)




from apps.main.services.permissions import is_other_role


def _is_non_agent_user(user):
    if not user or not user.is_authenticated or not user.is_staff:
        return False
    if user.is_superuser or is_other_role(user):
        return True
    agent_groups = {'Agent', 'Agent Group'}
    return not user.groups.filter(name__in=agent_groups).exists()


@staff_member_required
def add_remark_view(request):
    if not _is_non_agent_user(request.user):
        return JsonResponse({'ok': False, 'error': 'Forbidden'}, status=403)

    if request.method != 'POST':
        return JsonResponse({'ok': False, 'error': 'Method not allowed'}, status=405)

    try:
        data = json.loads(request.body)
    except Exception:
        return JsonResponse({'ok': False, 'error': 'Invalid JSON'}, status=400)

    agent_id = data.get('agent_id')
    message = data.get('message', '').strip()

    if not agent_id:
        return JsonResponse({'ok': False, 'error': 'agent_id is required'}, status=400)
    if not message:
        return JsonResponse({'ok': False, 'error': 'Message cannot be empty'}, status=400)
    if len(message) > 100:
        return JsonResponse({'ok': False, 'error': 'Message exceeds 100 characters'}, status=400)

    try:
        from apps.main.models import AgentProfile
        from apps.main.services.agent_remarks import add_remark
        profile = AgentProfile.objects.select_related('user').get(user_id=agent_id)
        add_remark(profile, request.user, message)
        return JsonResponse({'ok': True})
    except AgentProfile.DoesNotExist:
        return JsonResponse({'ok': False, 'error': 'Agent not found'}, status=404)
    except Exception as e:
        return JsonResponse({'ok': False, 'error': str(e)}, status=500)


def _get_urls_with_reports(original_get_urls):
    def wrapped_get_urls():
        urls = original_get_urls()
        custom = [
            path("reports/", staff_member_required(reports_view.view), name="reports_index"),
            path("reports/add-remark/", add_remark_view, name="reports_add_remark"),
            path("reports/column-preferences/", staff_member_required(reports_view._column_preferences_view), name="reports_report_column_preferences"),
        ]
        return custom + urls

    return wrapped_get_urls


if not getattr(admin.site, "_reports_url_patched", False):
    admin.site.get_urls = _get_urls_with_reports(admin.site.get_urls)
    admin.site._reports_url_patched = True
