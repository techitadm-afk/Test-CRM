from unittest.mock import Mock

from django.contrib import admin
from django.http import QueryDict
from django.test import RequestFactory, TestCase

from apps.leads.admin import LeadAdmin, _get_dynamic_filter_rows, apply_dynamic_filters
from apps.leads.models import Lead
from apps.main.models import AgentLanguage, AgentSource
from apps.utils.filters import parse_multi_values, apply_multi_value_filter


class DynamicFilterRowsTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.source = AgentSource.objects.create(name="SRC-DF")
        self.language = AgentLanguage.objects.create(name="LANG-DF")
        self.alice = Lead.objects.create(name="Alice", mobile="9000000001", source=self.source, language=self.language)
        self.bob = Lead.objects.create(name="Bob", mobile="9000000002", source=self.source, language=self.language)

    def test_get_dynamic_filter_rows_supports_indexed_keys(self):
        params = QueryDict(
            f"df_field_2=id&df_op_2=exact&df_value_2={self.bob.id}&df_field_1=name&df_op_1=exact&df_value_1=Alice"
        )
        rows = _get_dynamic_filter_rows(params)
        self.assertEqual(
            rows,
            [
                {"field": "name", "op": "exact", "value": "Alice", "value2": ""},
                {"field": "id", "op": "exact", "value": str(self.bob.id), "value2": ""},
            ],
        )

    def test_apply_dynamic_filters_supports_indexed_rows(self):
        params = QueryDict(
            f"df_field_1=name&df_op_1=icontains&df_value_1=Ali&df_field_2=id&df_op_2=exact&df_value_2={self.alice.id}"
        )
        queryset = apply_dynamic_filters(Lead.objects.all().order_by("id"), params)
        self.assertEqual(list(queryset.values_list("name", flat=True)), ["Alice"])

    def test_apply_dynamic_filters_supports_legacy_rows(self):
        params = QueryDict("", mutable=True)
        params.setlist("df_field", ["name", "id"])
        params.setlist("df_op", ["icontains", "exact"])
        params.setlist("df_value", ["Bo", str(self.bob.id)])
        params.setlist("df_value2", ["", ""])
        queryset = apply_dynamic_filters(Lead.objects.all().order_by("id"), params)
        self.assertEqual(list(queryset.values_list("name", flat=True)), ["Bob"])

    def test_dynamic_filter_initial_rows_supports_indexed_keys(self):
        params = QueryDict(
            "df_field_1=name&df_op_1=exact&df_value_1=Alice&df_field_2=ftd_amount&df_op_2=between&df_value_2=1&df_value2_2=9"
        )
        request = self.factory.get("/admin/leads/lead/", data=params)
        request.user = Mock(id=1, is_active=True)
        admin_instance = LeadAdmin(Lead, admin.site)
        rows = admin_instance._dynamic_filter_initial_rows(request)
        self.assertEqual(
            rows,
            [
                {"field": "name", "op": "exact", "value": "Alice", "value2": ""},
                {"field": "ftd_amount", "op": "between", "value": "1", "value2": "9"},
            ],
        )


class MultiValueFilterUtilityTests(TestCase):
    """Tests for apps/utils/filters.py multi-value filter utilities."""

    def setUp(self):
        self.source = AgentSource.objects.create(name="SRC-MV")
        self.language = AgentLanguage.objects.create(name="LANG-MV")
        self.alice = Lead.objects.create(name="Alice", mobile="9000000001", source=self.source, language=self.language)
        self.bob = Lead.objects.create(name="Bob", mobile="9000000002", source=self.source, language=self.language)

    def test_parse_multi_values_single_value(self):
        """Single value returns list with one item."""
        params = QueryDict("source=1")
        result = parse_multi_values(params, "source")
        self.assertEqual(result, ["1"])

    def test_parse_multi_values_multiple_values(self):
        """Multiple values return list with all items."""
        params = QueryDict("", mutable=True)
        params.setlist("status", ["New", "Pending"])
        result = parse_multi_values(params, "status")
        self.assertEqual(result, ["New", "Pending"])

    def test_parse_multi_values_missing_field(self):
        """Missing field returns empty list."""
        params = QueryDict("other=1")
        result = parse_multi_values(params, "source")
        self.assertEqual(result, [])

    def test_parse_multi_values_with_plain_dict(self):
        """Plain dict with single value works."""
        result = parse_multi_values({"status": "New"}, "status")
        self.assertEqual(result, ["New"])

    def test_parse_multi_values_with_plain_dict_list(self):
        """Plain dict with list value works."""
        result = parse_multi_values({"status": ["New", "Pending"]}, "status")
        self.assertEqual(result, ["New", "Pending"])

    def test_apply_multi_value_filter_or(self):
        """OR filter returns union of matching records."""
        qs = Lead.objects.filter(pk__in=[self.alice.pk, self.bob.pk])
        result = apply_multi_value_filter(qs, "name", ["Alice"], "or")
        self.assertEqual(list(result.values_list("name", flat=True)), ["Alice"])

    def test_apply_multi_value_filter_and(self):
        """AND filter requires all conditions (unusual but supported)."""
        qs = Lead.objects.filter(pk__in=[self.alice.pk, self.bob.pk])
        result = apply_multi_value_filter(qs, "name", ["Alice", "Bob"], "and")
        self.assertEqual(list(result), [])

    def test_apply_multi_value_filter_empty_values(self):
        """Empty values returns original queryset."""
        qs = Lead.objects.all()
        result = apply_multi_value_filter(qs, "name", [], "or")
        self.assertEqual(list(result), list(qs))


class MultiValueDynamicFilterTests(TestCase):
    """Tests for multi-value filter support in apply_dynamic_filters."""

    def setUp(self):
        self.factory = RequestFactory()
        # Create leads with different statuses
        self.status_new = Lead.objects.create(
            name="StatusNew", mobile="9000000003", status="New"
        )
        self.status_pending = Lead.objects.create(
            name="StatusPending", mobile="9000000004", status="Pending"
        )
        self.status_closed = Lead.objects.create(
            name="StatusClosed", mobile="9000000005", status="Closed"
        )

    def test_single_status_filter(self):
        """Single status filter works (backward compatibility)."""
        params = QueryDict("status=New")
        queryset = apply_dynamic_filters(Lead.objects.all(), params)
        names = set(queryset.values_list("name", flat=True))
        self.assertIn("StatusNew", names)
        self.assertNotIn("StatusPending", names)

    def test_multi_status_filter_or(self):
        """Multi-value status filter with OR returns union."""
        params = QueryDict("", mutable=True)
        params.setlist("status", ["New", "Pending"])
        queryset = apply_dynamic_filters(Lead.objects.all(), params)
        names = set(queryset.values_list("name", flat=True))
        self.assertIn("StatusNew", names)
        self.assertIn("StatusPending", names)
        self.assertNotIn("StatusClosed", names)

    def test_multi_source_filter(self):
        """Multi-value source filter works."""
        source_a = AgentSource.objects.create(name="SourceA")
        source_b = AgentSource.objects.create(name="SourceB")
        lead_a = Lead.objects.create(name="LeadA", mobile="9000000011", source=source_a)
        lead_b = Lead.objects.create(name="LeadB", mobile="9000000012", source=source_b)
        Lead.objects.create(name="LeadC", mobile="9000000013", source=source_a)

        params = QueryDict("", mutable=True)
        params.setlist("source", [str(source_a.pk), str(source_b.pk)])
        queryset = apply_dynamic_filters(Lead.objects.filter(pk__in=[lead_a.pk, lead_b.pk]), params)
        names = set(queryset.values_list("name", flat=True))
        self.assertEqual(names, {"LeadA", "LeadB"})


class AssignmentDateFilterTests(TestCase):
    """Tests for assignment_date dynamic filter field."""

    def test_assignment_date_in_dynamic_date_fields(self):
        """assignment_date is registered as a date filter field."""
        from apps.leads.admin import DYNAMIC_DATE_FIELDS
        self.assertIn("assignment_date", DYNAMIC_DATE_FIELDS)
        entry = DYNAMIC_DATE_FIELDS["assignment_date"]
        self.assertIn("lookup", entry)
        self.assertIn("null_lookup", entry)
        self.assertEqual(entry["lookup"], "_active_assignment_assigned_at__date")

    def test_assignment_date_in_dynamic_filter_fields(self):
        """assignment_date is in the combined DYNAMIC_FILTER_FIELDS set."""
        from apps.leads.admin import DYNAMIC_FILTER_FIELDS
        self.assertIn("assignment_date", DYNAMIC_FILTER_FIELDS)

    def test_assignment_date_in_agent_filter_fields(self):
        """assignment_date is available to agents in the filter dropdown."""
        from apps.leads.admin import AGENT_DYNAMIC_FILTER_FIELDS
        self.assertIn("assignment_date", AGENT_DYNAMIC_FILTER_FIELDS)
