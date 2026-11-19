from datetime import timedelta
import json

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import RequestFactory, TestCase

from apps.leads.models import Lead, LeadAssignment, LeadCall, LeadReminder
from apps.main.models import AgentProfile, Team
from apps.reports.admin import reports_view
from apps.reports.services.agent_summary import report_queryset, utc_today_bounds, visible_agents_queryset
from apps.reports.services.historical_summary import report_queryset as historical_report_queryset

User = get_user_model()


class ReportsVisibilityTests(TestCase):
    def setUp(self):
        for name in ["Agent", "Manager", "Team Leader"]:
            Group.objects.get_or_create(name=name)

        self.manager = User.objects.create_user(email="m@test.com", name="M", password="x")
        self.manager.groups.add(Group.objects.get(name="Manager"))

        self.tl = User.objects.create_user(email="tl@test.com", name="TL", password="x")
        self.tl.groups.add(Group.objects.get(name="Team Leader"))

        self.team = Team.objects.create(name="T1", manager=self.manager)
        self.team.team_leaders.add(self.tl)

        self.agent = User.objects.create_user(email="a@test.com", name="A", password="x")
        self.agent.groups.add(Group.objects.get(name="Agent"))
        AgentProfile.objects.create(user=self.agent, agent_id="A1", mobile="9999999999", grade_id="G1_WFO", team=self.team)

    def test_team_leader_scope(self):
        qs = visible_agents_queryset(self.tl)
        self.assertEqual(list(qs.values_list("id", flat=True)), [self.agent.id])

    def test_agent_scope(self):
        qs = visible_agents_queryset(self.agent)
        self.assertEqual(list(qs.values_list("id", flat=True)), [self.agent.id])

    def test_combined_tl_agent_scope(self):
        # TL who is also Agent should see team agents AND self
        self.tl.groups.add(Group.objects.get(name="Agent"))
        AgentProfile.objects.create(user=self.tl, agent_id="TL-AGENT", mobile="9999999998", grade_id="G1_WFO", team=self.team)
        qs = visible_agents_queryset(self.tl)
        self.assertEqual(set(qs.values_list("id", flat=True)), {self.agent.id, self.tl.id})


class AgentSummaryReportTests(TestCase):
    def setUp(self):
        for name in ["Agent", "Manager", "Team Leader"]:
            Group.objects.get_or_create(name=name)
        self.manager = User.objects.create_user(email="mgr@test.com", name="Manager", password="x", is_staff=True)
        self.manager.groups.add(Group.objects.get(name="Manager"))
        self.team = Team.objects.create(name="Team R", manager=self.manager)
        self.agent = User.objects.create_user(email="agent@test.com", name="Agent", password="x", is_staff=True)
        self.agent.groups.add(Group.objects.get(name="Agent"))
        AgentProfile.objects.create(user=self.agent, agent_id="AGENT-RPT", mobile="9123456789", grade_id="G1_WFO", team=self.team)

    def _create_lead(self, suffix: str) -> Lead:
        return Lead.objects.create(
            name=f"Lead {suffix}",
            mobile=f"8{suffix.zfill(9)}"[-10:],
            assigned_to=self.agent,
            assigned_team=self.team,
        )

    def _set_call_placed_at(self, call: LeadCall, dt):
        LeadCall.objects.filter(id=call.id).update(placed_at=dt)

    def test_talktime_is_sum_of_todays_outbound_sec(self):
        start, _, _ = utc_today_bounds()
        lead_1 = self._create_lead("1")
        lead_2 = self._create_lead("2")

        call_1 = LeadCall.objects.create(lead=lead_1, agent=self.agent, ref_id="RPT-TT-1", call_connected=True, outbound_sec=40)
        call_2 = LeadCall.objects.create(lead=lead_2, agent=self.agent, ref_id="RPT-TT-2", call_connected=True, outbound_sec=20)
        self._set_call_placed_at(call_1, start + timedelta(hours=1))
        self._set_call_placed_at(call_2, start + timedelta(hours=2))

        row = report_queryset(self.manager).get(id=self.agent.id)
        self.assertEqual(row.talktime_sec, 60)
        self.assertEqual(row.total_calls, 2)
        self.assertEqual(row.answered_calls, 2)
        self.assertEqual(row.missed_calls, 0)

    def test_talktime_excludes_calls_outside_today_and_unconnected(self):
        start, end, _ = utc_today_bounds()
        lead = self._create_lead("3")

        in_window = LeadCall.objects.create(
            lead=lead, agent=self.agent, ref_id="RPT-TT-IN", call_connected=True, outbound_sec=30
        )
        outside_window = LeadCall.objects.create(
            lead=lead, agent=self.agent, ref_id="RPT-TT-OUT", call_connected=True, outbound_sec=70
        )
        not_connected = LeadCall.objects.create(
            lead=lead, agent=self.agent, ref_id="RPT-TT-NC", call_connected=False, outbound_sec=99
        )
        self._set_call_placed_at(in_window, start + timedelta(minutes=10))
        self._set_call_placed_at(outside_window, end - timedelta(days=1))
        self._set_call_placed_at(not_connected, start + timedelta(minutes=20))

        row = report_queryset(self.manager).get(id=self.agent.id)
        self.assertEqual(row.talktime_sec, 30)
        self.assertEqual(row.total_calls, 1)

    def test_talktime_is_not_multiplied_by_other_joins(self):
        start, _, _ = utc_today_bounds()
        lead_a = self._create_lead("4")
        lead_b = self._create_lead("5")

        assignment_1 = LeadAssignment.objects.create(lead=lead_a, agent=self.agent, is_active=True)
        assignment_2 = LeadAssignment.objects.create(lead=lead_b, agent=self.agent, is_active=True)
        LeadAssignment.objects.filter(id__in=[assignment_1.id, assignment_2.id]).update(
            assigned_at=start + timedelta(hours=1)
        )

        reminder_1 = LeadReminder.objects.create(lead=lead_a, created_by=self.agent, remind_at=start)
        reminder_2 = LeadReminder.objects.create(lead=lead_b, created_by=self.agent, remind_at=start)
        LeadReminder.objects.filter(id__in=[reminder_1.id, reminder_2.id]).update(
            is_completed=True,
            completed_at=start + timedelta(hours=2),
        )

        call = LeadCall.objects.create(lead=lead_a, agent=self.agent, ref_id="RPT-TT-NOMULT", call_connected=True, outbound_sec=25)
        self._set_call_placed_at(call, start + timedelta(hours=3))

        row = report_queryset(self.manager).get(id=self.agent.id)
        self.assertEqual(row.talktime_sec, 25)
        self.assertEqual(row.total_calls, 1)

    def test_call_status_uses_latest_todays_call_only(self):
        start, _, _ = utc_today_bounds()
        lead_1 = self._create_lead("6")
        lead_2 = self._create_lead("7")

        older_today_call = LeadCall.objects.create(
            lead=lead_1,
            agent=self.agent,
            ref_id="RPT-CS-OLD",
            call_connected=True,
            call_id="CLOSED-CALL",
        )
        latest_today_call = LeadCall.objects.create(
            lead=lead_2,
            agent=self.agent,
            ref_id="RPT-CS-NEW",
            call_connected=True,
            call_id="",
        )
        self._set_call_placed_at(older_today_call, start + timedelta(hours=1))
        self._set_call_placed_at(latest_today_call, start + timedelta(hours=2))

        row = report_queryset(self.manager).get(id=self.agent.id)
        self.assertEqual(row.call_status, "On Call")

    def test_call_status_is_not_on_call_when_latest_todays_call_has_call_id(self):
        start, _, _ = utc_today_bounds()
        lead_1 = self._create_lead("8")
        lead_2 = self._create_lead("9")

        older_today_call = LeadCall.objects.create(
            lead=lead_1,
            agent=self.agent,
            ref_id="RPT-CS-OLD2",
            call_connected=True,
            call_id="",
        )
        latest_today_call = LeadCall.objects.create(
            lead=lead_2,
            agent=self.agent,
            ref_id="RPT-CS-NEW2",
            call_connected=True,
            call_id="TERM-123",
            ended_at=start + timedelta(hours=2),
        )
        self._set_call_placed_at(older_today_call, start + timedelta(hours=1))
        self._set_call_placed_at(latest_today_call, start + timedelta(hours=2))

        row = report_queryset(self.manager).get(id=self.agent.id)
        self.assertEqual(row.call_status, "Not on Call")

    def test_call_status_ignores_historical_calls_outside_today_window(self):
        start, _, _ = utc_today_bounds()
        lead = self._create_lead("10")

        old_call = LeadCall.objects.create(
            lead=lead,
            agent=self.agent,
            ref_id="RPT-CS-HIST",
            call_connected=True,
            call_id="",
        )
        self._set_call_placed_at(old_call, start - timedelta(minutes=1))

        row = report_queryset(self.manager).get(id=self.agent.id)
        self.assertEqual(row.call_status, "Not on Call")


class HistoricalSummaryReportTests(TestCase):
    def setUp(self):
        for name in ["Agent", "Manager"]:
            Group.objects.get_or_create(name=name)
        self.manager = User.objects.create_user(email="hist_mgr@test.com", name="Hist Manager", password="x", is_staff=True)
        self.manager.groups.add(Group.objects.get(name="Manager"))
        self.team = Team.objects.create(name="Historical Team", manager=self.manager)
        self.agent = User.objects.create_user(email="hist_agent@test.com", name="Hist Agent", password="x", is_staff=True)
        self.agent.groups.add(Group.objects.get(name="Agent"))
        AgentProfile.objects.create(user=self.agent, agent_id="HIST-RPT", mobile="9345678901", grade_id="G1_WFO", team=self.team)

    def _create_lead(self, suffix: str, created_at):
        lead = Lead.objects.create(
            name=f"Historical Lead {suffix}",
            mobile=f"7{suffix.zfill(9)}"[-10:],
            assigned_to=self.agent,
            assigned_team=self.team,
        )
        Lead.objects.filter(id=lead.id).update(created_at=created_at)
        lead.refresh_from_db()
        return lead

    def _assign_and_call(self, lead, assigned_at, placed_at, *, is_active=True):
        assignment = LeadAssignment.objects.create(
            lead=lead,
            agent=self.agent,
            is_active=is_active,
            unassigned_at=None if is_active else assigned_at + timedelta(hours=1),
        )
        LeadAssignment.objects.filter(id=assignment.id).update(assigned_at=assigned_at)
        call = LeadCall.objects.create(
            lead=lead,
            agent=self.agent,
            ref_id=f"HIST-CALL-{lead.id}",
            call_connected=True,
            outbound_sec=10,
        )
        LeadCall.objects.filter(id=call.id).update(placed_at=placed_at)

    def test_historical_claimed_and_created_leads_use_same_day_connected_calls(self):
        start, _, _ = utc_today_bounds()
        day_one = start - timedelta(days=2)
        day_two = start - timedelta(days=1)
        end = day_two + timedelta(hours=23)

        same_day_created = self._create_lead("101", day_one + timedelta(minutes=5))
        old_created = self._create_lead("102", day_one - timedelta(days=3))
        cross_day_call = self._create_lead("103", day_one + timedelta(minutes=15))
        inactive_assignment = self._create_lead("104", day_one + timedelta(minutes=20))

        self._assign_and_call(same_day_created, day_one + timedelta(hours=1), day_one + timedelta(hours=2))
        self._assign_and_call(old_created, day_one + timedelta(hours=3), day_one + timedelta(hours=4))
        self._assign_and_call(cross_day_call, day_one + timedelta(hours=5), day_two + timedelta(hours=1))
        self._assign_and_call(
            inactive_assignment,
            day_one + timedelta(hours=6),
            day_one + timedelta(hours=7),
            is_active=False,
        )

        row = historical_report_queryset(self.manager, day_one, end).get(id=self.agent.id)
        self.assertEqual(row.historical_claimed_leads, 3)
        self.assertEqual(row.historical_created_leads, 2)

    def test_ajax_historical_numeric_dynamic_filter_applies_new_columns(self):
        start, _, _ = utc_today_bounds()
        day_one = start - timedelta(days=2)
        end = day_one + timedelta(hours=23)
        lead = self._create_lead("201", day_one + timedelta(minutes=5))
        self._assign_and_call(lead, day_one + timedelta(hours=1), day_one + timedelta(hours=2))

        rf = RequestFactory()
        request = rf.get(
            "/admin/reports/",
            {
                "report": "historical_summary",
                "date_preset": "custom",
                "start_date": day_one.date().isoformat(),
                "end_date": end.date().isoformat(),
                "df_field_1": "historical_claimed_leads",
                "df_op_1": "gt",
                "df_value_1": "0",
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        request.user = self.manager

        response = reports_view.view(request)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content.decode("utf-8"))
        self.assertEqual([row["agent_name"] for row in data["rows"]], [self.agent.name])

    def test_historical_summary_team_name_and_options(self):
        start, end, _ = utc_today_bounds()
        qs = historical_report_queryset(self.manager, start_dt=start, end_dt=end)
        row = qs.filter(id=self.agent.id).first()
        self.assertIsNotNone(row)
        self.assertEqual(row.team_name, self.team.name)

        from apps.reports.admin import reports_view
        rf = RequestFactory()
        request = rf.get("/admin/reports/", {"report": "historical_summary"})
        request.user = self.manager
        payload = reports_view._dynamic_filter_options_payload(request, "historical_summary", ["team_name", "team", "agent_name"])
        self.assertIn("team_name", payload)
        self.assertIn("team", payload)
        self.assertEqual(payload["team"][0]["label"], self.team.name)
        self.assertIn("team_id", payload["agent_name"][0])


from django.utils import timezone
from apps.reports.services.attempt_distribution import report_queryset as attempt_report_queryset
from apps.dashboard.widgets.leads_claimed import LeadsClaimedWidget

class LanguageMismatchExclusionTests(TestCase):
    def setUp(self):
        for name in ["Agent", "Manager"]:
            Group.objects.get_or_create(name=name)
        self.manager = User.objects.create_user(email="ex_mgr@test.com", name="Ex Manager", password="x", is_staff=True)
        self.manager.groups.add(Group.objects.get(name="Manager"))
        self.team = Team.objects.create(name="Ex Team", manager=self.manager)
        self.agent = User.objects.create_user(email="ex_agent@test.com", name="Ex Agent", password="x", is_staff=True)
        self.agent.groups.add(Group.objects.get(name="Agent"))
        AgentProfile.objects.create(user=self.agent, agent_id="EX-RPT", mobile="9345678902", grade_id="G1_WFO", team=self.team)

    def _create_lead(self, suffix: str):
        return Lead.objects.create(
            name=f"Ex Lead {suffix}",
            mobile=f"7{suffix.zfill(9)}"[-10:],
            assigned_to=self.agent,
            assigned_team=self.team,
        )

    def _assign_and_call(self, lead, is_active=True, deactivation_reason=None):
        assignment = LeadAssignment.objects.create(
            lead=lead,
            agent=self.agent,
            is_active=is_active,
            deactivation_reason=deactivation_reason,
            unassigned_at=None if is_active else timezone.now()
        )
        LeadCall.objects.create(
            lead=lead,
            agent=self.agent,
            ref_id=f"EX-CALL-{lead.id}",
            call_connected=True,
            outbound_sec=10,
        )
        return assignment

    def test_claimed_leads_exclude_language_mismatch(self):
        lead1 = self._create_lead("401")
        lead2 = self._create_lead("402")

        # lead1: normal assignment, claimed
        self._assign_and_call(lead1, is_active=True)

        # lead2: assignment deactivated with language mismatch
        self._assign_and_call(lead2, is_active=False, deactivation_reason="language_mismatch")

        # 1. Agent Summary Report today
        from apps.reports.services.agent_summary import report_queryset as agent_report_queryset
        row = agent_report_queryset(self.manager).get(id=self.agent.id)
        self.assertEqual(row.todays_lead_claimed, 1)

        # 2. Attempt Distribution Report
        row = attempt_report_queryset(self.manager).get(id=self.agent.id)
        self.assertEqual(row.lead_claimed, 1)

        # 3. Historical Summary Report
        start, end, _ = utc_today_bounds()
        row = historical_report_queryset(self.manager, start, end).get(id=self.agent.id)
        self.assertEqual(row.historical_claimed_leads, 1)

        # 4. Leads Claimed Dashboard Widget
        widget = LeadsClaimedWidget()
        data = widget.get_data(
            filters={"date_from": start.date(), "date_to": end.date()},
            user=self.manager
        )
        self.assertEqual(data["total"], 1)


class ReportsAjaxResponseTests(TestCase):
    def setUp(self):
        for name in ["Agent", "Manager"]:
            Group.objects.get_or_create(name=name)
        self.manager = User.objects.create_user(email="ajax_mgr@test.com", name="Ajax Mgr", password="x", is_staff=True)
        self.manager.groups.add(Group.objects.get(name="Manager"))
        self.team = Team.objects.create(name="Ajax Team", manager=self.manager)
        self.agent = User.objects.create_user(email="ajax_agent@test.com", name="Ajax Agent", password="x", is_staff=True)
        self.agent.groups.add(Group.objects.get(name="Agent"))
        AgentProfile.objects.create(user=self.agent, agent_id="AJAXAG", mobile="9234567890", grade_id="G1_WFO", team=self.team)

    def test_ajax_live_report_payload_contains_rows_without_total(self):
        rf = RequestFactory()
        request = rf.get("/admin/reports/?report=agent_summary", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        request.user = self.manager
        response = reports_view.view(request)
        data = json.loads(response.content.decode("utf-8"))
        self.assertIn("rows", data)
        self.assertNotIn("total", data)

    def test_ajax_agent_name_dynamic_filter_uses_dropdown_id_value(self):
        other = User.objects.create_user(email="other_ajax_agent@test.com", name="Other Ajax Agent", password="x", is_staff=True)
        other.groups.add(Group.objects.get(name="Agent"))
        AgentProfile.objects.create(user=other, agent_id="AJAXOTHER", mobile="9234567891", grade_id="G1_WFO", team=self.team)

        rf = RequestFactory()
        request = rf.get(
            "/admin/reports/",
            {
                "report": "agent_summary",
                "df_field_1": "agent_name",
                "df_op_1": "exact",
                "df_value_1": str(self.agent.id),
            },
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        request.user = self.manager

        response = reports_view.view(request)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content.decode("utf-8"))
        self.assertEqual([row["agent_name"] for row in data["rows"]], [self.agent.name])

    def test_agent_name_filter_option_values_are_string_ids(self):
        rf = RequestFactory()
        request = rf.get("/admin/reports/?report=agent_summary")
        request.user = self.manager

        payload = reports_view._dynamic_filter_options_payload(request, "agent_summary", ["agent_name"])

        self.assertIn({"value": str(self.agent.id), "label": f"{self.agent.name} ({self.team.name})", "team_id": str(self.team.id)}, payload["agent_name"])

    def test_dynamic_filter_parser_preserves_comma_inside_select_value(self):
        rf = RequestFactory()
        request = rf.get(
            "/admin/reports/",
            {
                "report": "agent_summary",
                "df_field_1": "language",
                "df_op_1": "exact",
                "df_value_1": "Hindi, English",
            },
        )

        rows = reports_view._get_dynamic_filter_rows(request)

        self.assertEqual(rows[0]["value"], ["Hindi, English"])

    def test_ajax_attempt_distribution_payload_loads(self):
        rf = RequestFactory()
        request = rf.get("/admin/reports/?report=attempt_distribution", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        request.user = self.manager
        response = reports_view.view(request)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content.decode("utf-8"))
        self.assertIn("rows", data)

    def test_ajax_historical_report_requires_date_selection(self):
        rf = RequestFactory()
        request = rf.get(
            "/admin/reports/?report=historical_summary&date_preset=custom&start_date=&end_date=",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        request.user = self.manager
        response = reports_view.view(request)
        self.assertEqual(response.status_code, 400)
        data = json.loads(response.content.decode("utf-8"))
        self.assertIn("error", data)

    def test_ajax_historical_report_this_week_default_loads(self):
        rf = RequestFactory()
        request = rf.get(
            "/admin/reports/?report=historical_summary&date_preset=this_week",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        request.user = self.manager
        response = reports_view.view(request)
        self.assertEqual(response.status_code, 200)
        data = json.loads(response.content.decode("utf-8"))
        self.assertIn("rows", data)


class ReportFooterTotalsTests(TestCase):
    def test_live_report_averages_and_logged_in_filtering(self):
        # Setup columns to compute totals for
        columns = [
            "sno", "logged_in_time", "todays_lead_assigned", "total_calls", 
            "answered_calls", "missed_calls", "talktime", "last_call_time"
        ]
        
        # Scenario: Three agents. 
        # Agent 1: Logged in, total_calls=10, answered=8, missed=2, talktime="0:05:00", last_call="09:00:00 AM", todays_lead_assigned=5
        # Agent 2: Logged in, total_calls=20, answered=12, missed=8, talktime="0:15:00", last_call="10:00:00 AM", todays_lead_assigned=10
        # Agent 3: NOT logged in (logged_in_time is empty), total_calls=100, answered=100, missed=0, talktime="1:00:00", last_call="11:00:00 AM", todays_lead_assigned=50
        rows = [
            {
                "sno": 1,
                "logged_in_time": "08:00:00 AM",
                "todays_lead_assigned": "5",
                "total_calls": "10",
                "answered_calls": "8",
                "missed_calls": "2",
                "talktime": "0:05:00",
                "last_call_time": "09:00:00 AM",
            },
            {
                "sno": 2,
                "logged_in_time": "09:00:00 AM",
                "todays_lead_assigned": "10",
                "total_calls": "20",
                "answered_calls": "12",
                "missed_calls": "8",
                "talktime": "0:15:00",
                "last_call_time": "10:00:00 AM",
            },
            {
                "sno": 3,
                "logged_in_time": "", # Not logged in! Should be ignored from averages
                "todays_lead_assigned": "50",
                "total_calls": "100",
                "answered_calls": "100",
                "missed_calls": "0",
                "talktime": "1:00:00",
                "last_call_time": "11:00:00 AM",
            }
        ]
        
        totals = reports_view._compute_totals("agent_summary", rows, columns)
        
        # Active rows for average: Agent 1 and Agent 2 (Agent 3 ignored)
        # 1. total_calls average: (10 + 20) / 2 = 15
        self.assertEqual(totals.get("total_calls"), "15")
        
        # 2. answered_calls average: (8 + 12) / 2 = 10
        self.assertEqual(totals.get("answered_calls"), "10")
        
        # 3. missed_calls average: (2 + 8) / 2 = 5
        self.assertEqual(totals.get("missed_calls"), "5")
        
        # 4. talktime average: (5 mins + 15 mins) / 2 = 10 mins = 0:10:00
        self.assertEqual(totals.get("talktime"), "0:10:00")
        
        # 5. last_call_time average: average of 09:00:00 AM and 10:00:00 AM is 09:30:00 AM
        self.assertEqual(totals.get("last_call_time"), "09:30:00 AM")
        
        # 6. logged_in_time average: average of 08:00:00 AM and 09:00:00 AM is 08:30:00 AM
        self.assertEqual(totals.get("logged_in_time"), "08:30:00 AM")
        
        # 7. todays_lead_assigned (non-average, number field): should be sum of ALL rows, i.e., 5 + 10 + 50 = 65
        # Wait, does the login time rule exclude records from SUM calculation?
        # Requirement: "if no login time available, ignore the record from calculation of avg"
        # So sum columns must still sum all records! Let's assert:
        self.assertEqual(totals.get("todays_lead_assigned"), "65")

    def test_historical_report_averages(self):
        # Setup columns to compute totals for
        columns = [
            "sno", "historical_lead_assigned", "average_calls", 
            "average_answered_calls", "average_missed_calls", "average_talktime"
        ]
        
        # Scenario: Two agents.
        # Agent 1: average_calls=10, average_answered_calls=5, average_missed_calls=5, average_talktime=600 (10 mins), historical_lead_assigned=20
        # Agent 2: average_calls=20, average_answered_calls=15, average_missed_calls=5, average_talktime=1200 (20 mins), historical_lead_assigned=30
        rows = [
            {
                "sno": 1,
                "historical_lead_assigned": "20",
                "average_calls": "10",
                "average_answered_calls": "5",
                "average_missed_calls": "5",
                "average_talktime": 600, # int raw seconds in serialized data
            },
            {
                "sno": 2,
                "historical_lead_assigned": "30",
                "average_calls": "20",
                "average_answered_calls": "15",
                "average_missed_calls": "5",
                "average_talktime": 1200, # int raw seconds in serialized data
            }
        ]
        
        totals = reports_view._compute_totals("historical_summary", rows, columns)
        
        # 1. average_calls: (10 + 20) / 2 = 15
        self.assertEqual(totals.get("average_calls"), "15")
        
        # 2. average_answered_calls: (5 + 15) / 2 = 10
        self.assertEqual(totals.get("average_answered_calls"), "10")
        
        # 3. average_missed_calls: (5 + 5) / 2 = 5
        self.assertEqual(totals.get("average_missed_calls"), "5")
        
        # 4. average_talktime: (10 mins + 20 mins) / 2 = 15 mins = 0:15:00
        self.assertEqual(totals.get("average_talktime"), "0:15:00")
        
        # 5. historical_lead_assigned (non-average, number field): sum = 20 + 30 = 50
        self.assertEqual(totals.get("historical_lead_assigned"), "50")

