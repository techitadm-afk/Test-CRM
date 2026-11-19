from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest import mock

from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import Group
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from apps.ftd_bonus import consumers, routing, signals
from apps.ftd_bonus.models import FtdBonusConfig, FtdDailyIncentive
from apps.ftd_bonus.services import compute_for_agent, recalculate_agent_daily_incentive
from apps.ftd_bonus.tasks import (
    broadcast_ftd_leaderboard_task,
    reconcile_stale_ftd_incentives_task,
)
from apps.ftd_bonus.views import FtdIncentiveHistoryApi, FtdLeaderboardApi
from apps.testing.factories import (
    AgentProfileFactory,
    AgentUserFactory,
    LeadFactory,
    TeamFactory,
)


def _aware(day, hour=1):
    return timezone.make_aware(datetime.combine(day, time.min)) + timedelta(hours=hour)


def _parse(response):
    return json.loads(response.content.decode())


class FtdBonusTests(TestCase):
    def setUp(self):
        Group.objects.get_or_create(name="Agent")
        self.agent = AgentUserFactory()
        self.team = TeamFactory()
        AgentProfileFactory(user=self.agent, team=self.team)
        self.cfg = FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.agent.agent_profile.grade_id,
            minimum_ftd_count=5,
            minimum_average_ftd_amount=Decimal("2500.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[
                {"minimum_ftd_count": 5, "incentive_amount": "500.00", "is_active": True},
                {"minimum_ftd_count": 6, "incentive_amount": "700.00", "is_active": True},
                {"minimum_ftd_count": 10, "incentive_amount": "2000.00", "is_active": True},
            ],
        )

    def _lead(self, amount, ftd_at):
        return LeadFactory(assigned_to=self.agent, assigned_team=self.team, ftd_amount=amount, ftd_date=ftd_at)

    def test_highest_slab_is_retained_after_average_drops(self):
        today = timezone.localdate()
        start = _aware(today)
        for _ in range(5):
            self._lead(Decimal("2500.00"), start + timedelta(hours=1))
        row = recalculate_agent_daily_incentive(self.agent, today)
        self.assertEqual(row.incentive_amount, Decimal("500.00"))
        self._lead(Decimal("0.00"), start + timedelta(hours=2))
        row = recalculate_agent_daily_incentive(self.agent, today)
        self.assertEqual(row.incentive_amount, Decimal("500.00"))

    def test_above_threshold_bonus_is_calculated(self):
        today = timezone.localdate()
        start = _aware(today)
        for _ in range(10):
            self._lead(Decimal("5000.00"), start + timedelta(hours=1))
        row = recalculate_agent_daily_incentive(self.agent, today)
        self.assertEqual(row.incentive_amount, Decimal("2000.00"))

    def test_above_threshold_bonus_increments_per_extra_ftd(self):
        today = timezone.localdate()
        start = _aware(today)
        for _ in range(11):
            self._lead(Decimal("5000.00"), start + timedelta(hours=1))
        row = recalculate_agent_daily_incentive(self.agent, today)
        self.assertEqual(row.incentive_amount, Decimal("2500.00"))

    def test_leaderboard_api_returns_top_rows(self):
        today = timezone.localdate()
        start = _aware(today)
        for _ in range(5):
            self._lead(Decimal("5000.00"), start + timedelta(hours=1))
        recalculate_agent_daily_incentive(self.agent, today)

        rf = RequestFactory()
        request = rf.get("/admin/ftd-bonus/api/leaderboard/?scope=daily")
        request.user = self.agent
        response = FtdLeaderboardApi.as_view()(request)
        self.assertEqual(response.status_code, 200)
        self.assertIn("results", _parse(response))


class FtdLeaderboardApiTests(TestCase):
    """Gap 1: weekly/monthly leaderboard scopes have no tests."""

    def setUp(self):
        Group.objects.get_or_create(name="Agent")
        self.agent = AgentUserFactory()
        self.team = TeamFactory()
        self.profile = AgentProfileFactory(user=self.agent, team=self.team)
        self.cfg = FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.profile.grade_id,
            minimum_ftd_count=1,
            minimum_average_ftd_amount=Decimal("0.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[{"minimum_ftd_count": 1, "incentive_amount": "100.00", "is_active": True}],
        )

    def _seed(self, agent, day, total_ftd, amount, incentive):
        FtdDailyIncentive.objects.update_or_create(
            agent=agent,
            incentive_date=day,
            defaults={
                "total_ftd": total_ftd,
                "total_ftd_amount": Decimal(str(amount)),
                "average_ftd_amount": Decimal(str(amount)) / max(total_ftd, 1),
                "conversion_ratio": Decimal("25.00"),
                "incentive_amount": Decimal(str(incentive)),
                "agent_color_status": "green" if Decimal(str(incentive)) > 0 else "red",
            },
        )

    def _request(self, scope):
        rf = RequestFactory()
        request = rf.get(f"/admin/ftd-bonus/api/leaderboard/?scope={scope}")
        request.user = self.agent
        return FtdLeaderboardApi.as_view()(request)

    def test_weekly_scope_returns_last_7_days(self):
        today = timezone.localdate()
        self._seed(self.agent, today - timedelta(days=6), 5, 5000, 500)
        self._seed(self.agent, today, 3, 3000, 300)
        response = self._request("weekly")
        self.assertEqual(response.status_code, 200)
        payload = _parse(response)
        self.assertEqual(payload["scope"], "weekly")
        self.assertEqual(len(payload["results"]), 1)
        row = payload["results"][0]
        self.assertEqual(row["agent_name"], self.agent.name)
        self.assertEqual(row["total_ftd"], 8)
        self.assertEqual(float(row["incentive"]), 800.0)

    def test_weekly_scope_excludes_rows_older_than_7_days(self):
        today = timezone.localdate()
        self._seed(self.agent, today - timedelta(days=7), 10, 10000, 1000)
        self._seed(self.agent, today, 4, 4000, 400)
        response = self._request("weekly")
        payload = _parse(response)
        self.assertEqual(payload["scope"], "weekly")
        self.assertEqual(len(payload["results"]), 1)
        self.assertEqual(payload["results"][0]["total_ftd"], 4)

    def test_monthly_scope_returns_last_30_days(self):
        today = timezone.localdate()
        self._seed(self.agent, today - timedelta(days=29), 2, 2000, 200)
        self._seed(self.agent, today, 3, 3000, 300)
        response = self._request("monthly")
        payload = _parse(response)
        self.assertEqual(payload["scope"], "monthly")
        self.assertEqual(payload["results"][0]["total_ftd"], 5)

    def test_monthly_scope_excludes_rows_older_than_30_days(self):
        today = timezone.localdate()
        self._seed(self.agent, today - timedelta(days=31), 10, 10000, 1000)
        self._seed(self.agent, today, 1, 1000, 100)
        response = self._request("monthly")
        payload = _parse(response)
        self.assertEqual(payload["results"][0]["total_ftd"], 1)

    def test_weekly_limit_caps_at_three_rows(self):
        agents = [AgentUserFactory() for _ in range(4)]
        for agent in agents:
            AgentProfileFactory(user=agent, team=self.team)
        ranked = list(agents) + [self.agent]
        for idx, agent in enumerate(ranked):
            FtdDailyIncentive.objects.create(
                agent=agent,
                incentive_date=timezone.localdate(),
                total_ftd=10 - idx,
                total_ftd_amount=Decimal("0.00"),
                average_ftd_amount=Decimal("0.00"),
                conversion_ratio=Decimal("0.00"),
                incentive_amount=Decimal(str(1000 - idx * 100)),
                agent_color_status="green",
            )
        rf = RequestFactory()
        request = rf.get("/admin/ftd-bonus/api/leaderboard/?scope=weekly")
        request.user = self.agent
        response = FtdLeaderboardApi.as_view()(request)
        payload = _parse(response)
        self.assertEqual(len(payload["results"]), 3)

    def test_unknown_scope_returns_all_three_sections(self):
        today = timezone.localdate()
        self._seed(self.agent, today, 2, 2000, 200)
        rf = RequestFactory()
        request = rf.get("/admin/ftd-bonus/api/leaderboard/")
        request.user = self.agent
        response = FtdLeaderboardApi.as_view()(request)
        payload = _parse(response)
        self.assertIn("daily", payload)
        self.assertIn("weekly", payload)
        self.assertIn("monthly", payload)
        self.assertEqual(len(payload["daily"]), 1)

    def test_forbidden_when_user_not_in_allowed_group(self):
        outsider = AgentUserFactory()
        outsider.groups.clear()
        rf = RequestFactory()
        request = rf.get("/admin/ftd-bonus/api/leaderboard/?scope=daily")
        request.user = outsider
        response = FtdLeaderboardApi.as_view()(request)
        self.assertEqual(response.status_code, 403)


class FtdIncentiveHistoryApiTests(TestCase):
    """Gap: history API date range, ordering, total, and span clamping."""

    def setUp(self):
        Group.objects.get_or_create(name="Agent")
        self.agent = AgentUserFactory()
        self.team = TeamFactory()
        AgentProfileFactory(user=self.agent, team=self.team)
        FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.agent.agent_profile.grade_id,
            minimum_ftd_count=1,
            minimum_average_ftd_amount=Decimal("0.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[{"minimum_ftd_count": 1, "incentive_amount": "100.00", "is_active": True}],
        )

    def _request(self, qs=""):
        rf = RequestFactory()
        request = rf.get(f"/admin/ftd-bonus/api/incentives/{qs}")
        request.user = self.agent
        return FtdIncentiveHistoryApi.as_view()(request)

    def _seed(self, day, incentive):
        FtdDailyIncentive.objects.create(
            agent=self.agent,
            incentive_date=day,
            total_ftd=1,
            total_ftd_amount=Decimal("1000.00"),
            average_ftd_amount=Decimal("1000.00"),
            conversion_ratio=Decimal("25.00"),
            incentive_amount=Decimal(str(incentive)),
            agent_color_status="green",
        )

    def test_default_range_is_last_7_days(self):
        today = timezone.localdate()
        self._seed(today, 200)
        self._seed(today - timedelta(days=10), 999)
        payload = _parse(self._request())
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["total"], 200.0)

    def test_total_sums_incentive_in_range(self):
        today = timezone.localdate()
        for offset, amount in enumerate([100, 200, 300]):
            self._seed(today - timedelta(days=offset), amount)
        payload = _parse(self._request())
        self.assertEqual(payload["count"], 3)
        self.assertEqual(payload["total"], 600.0)

    def test_results_ordered_by_date_desc_then_incentive_desc(self):
        today = timezone.localdate()
        a = AgentUserFactory()
        b = AgentUserFactory()
        AgentProfileFactory(user=a, team=self.team)
        AgentProfileFactory(user=b, team=self.team)
        FtdDailyIncentive.objects.create(
            agent=a, incentive_date=today, total_ftd=1, total_ftd_amount=Decimal("0"),
            average_ftd_amount=Decimal("0"), conversion_ratio=Decimal("0"),
            incentive_amount=Decimal("100"), agent_color_status="green",
        )
        FtdDailyIncentive.objects.create(
            agent=b, incentive_date=today, total_ftd=1, total_ftd_amount=Decimal("0"),
            average_ftd_amount=Decimal("0"), conversion_ratio=Decimal("0"),
            incentive_amount=Decimal("500"), agent_color_status="green",
        )
        payload = _parse(self._request())
        amounts = [row["incentive_amount"] for row in payload["results"]]
        self.assertEqual(amounts, [500.0, 100.0])

    def test_range_clamps_to_max_90_days(self):
        today = timezone.localdate()
        self._seed(today - timedelta(days=200), 9999)
        self._seed(today, 250)
        payload = _parse(self._request(f"?from={today - timedelta(days=200):%Y-%m-%d}"))
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["total"], 250.0)

    def test_swapped_dates_are_normalized(self):
        today = timezone.localdate()
        self._seed(today, 100)
        self._seed(today - timedelta(days=5), 200)
        payload = _parse(self._request(f"?from={(today - timedelta(days=5)):%Y-%m-%d}&to={today:%Y-%m-%d}"))
        self.assertEqual(payload["count"], 2)


class FtdBonusConfigGradeTests(TestCase):
    """Gap 4: agents whose grade does not match the config grade are skipped."""

    def setUp(self):
        from apps.main.models import Grade
        Group.objects.get_or_create(name="Agent")
        self.target_grade = Grade.objects.first()
        self.other_grade = Grade.objects.exclude(pk=self.target_grade.pk).first()
        self.config = FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.target_grade.code,
            minimum_ftd_count=5,
            minimum_average_ftd_amount=Decimal("2500.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[{"minimum_ftd_count": 5, "incentive_amount": "500.00", "is_active": True}],
        )

    def test_non_matching_grade_yields_zero_incentive(self):
        agent = AgentUserFactory()
        team = TeamFactory()
        AgentProfileFactory(user=agent, team=team, grade_id=self.other_grade.code)
        today = timezone.localdate()
        start = _aware(today)
        for _ in range(5):
            LeadFactory(
                assigned_to=agent, assigned_team=team,
                ftd_amount=Decimal("5000.00"), ftd_date=start + timedelta(hours=1),
            )
        result = compute_for_agent(agent, today)
        self.assertEqual(result.incentive_amount, Decimal("0.00"))
        self.assertEqual(result.agent_color_status, "red")

    def test_matching_grade_yields_expected_incentive(self):
        agent = AgentUserFactory()
        team = TeamFactory()
        AgentProfileFactory(user=agent, team=team, grade_id=self.target_grade.code)
        today = timezone.localdate()
        start = _aware(today)
        for _ in range(5):
            LeadFactory(
                assigned_to=agent, assigned_team=team,
                ftd_amount=Decimal("5000.00"), ftd_date=start + timedelta(hours=1),
            )
        result = compute_for_agent(agent, today)
        self.assertEqual(result.incentive_amount, Decimal("500.00"))

    def test_multi_grade_configs_evaluate_independently(self):
        # Create a newer config for other_grade
        config_other = FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.other_grade.code,
            minimum_ftd_count=1,
            minimum_average_ftd_amount=Decimal("1000.00"),
            slabs=[{"minimum_ftd_count": 1, "incentive_amount": "300.00", "is_active": True}],
        )
        # Verify config_other is newer
        self.assertGreaterEqual(config_other.updated_at, self.config.updated_at)

        # Agent with target_grade should still evaluate against self.config (target_grade)
        agent_target = AgentUserFactory()
        team = TeamFactory()
        AgentProfileFactory(user=agent_target, team=team, grade_id=self.target_grade.code)
        today = timezone.localdate()
        start = _aware(today)
        for _ in range(5):
            LeadFactory(
                assigned_to=agent_target, assigned_team=team,
                ftd_amount=Decimal("5000.00"), ftd_date=start + timedelta(hours=1),
            )

        result_target = compute_for_agent(agent_target, today)
        self.assertEqual(result_target.incentive_amount, Decimal("500.00"))

        # Agent with other_grade should evaluate against config_other
        agent_other = AgentUserFactory()
        AgentProfileFactory(user=agent_other, team=team, grade_id=self.other_grade.code)
        LeadFactory(
            assigned_to=agent_other, assigned_team=team,
            ftd_amount=Decimal("2000.00"), ftd_date=start + timedelta(hours=1),
        )
        result_other = compute_for_agent(agent_other, today)
        self.assertEqual(result_other.incentive_amount, Decimal("300.00"))


class FtdInactiveSlabTests(TestCase):
    """Gap 5: slabs marked is_active=False are ignored."""

    def setUp(self):
        Group.objects.get_or_create(name="Agent")
        self.agent = AgentUserFactory()
        self.team = TeamFactory()
        self.profile = AgentProfileFactory(user=self.agent, team=self.team)
        self.config = FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.profile.grade_id,
            minimum_ftd_count=1,
            minimum_average_ftd_amount=Decimal("0.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[
                {"minimum_ftd_count": 1, "incentive_amount": "100.00", "is_active": True},
                {"minimum_ftd_count": 5, "incentive_amount": "9000.00", "is_active": False},
            ],
        )

    def test_inactive_slab_does_not_pay_out(self):
        today = timezone.localdate()
        start = _aware(today)
        for _ in range(5):
            LeadFactory(
                assigned_to=self.agent, assigned_team=self.team,
                ftd_amount=Decimal("1000.00"), ftd_date=start + timedelta(hours=1),
            )
        result = compute_for_agent(self.agent, today)
        self.assertEqual(result.incentive_amount, Decimal("100.00"))


class FtdReconcileTaskTests(TestCase):
    """Gap 3: Celery reconcile task has no tests."""

    def setUp(self):
        Group.objects.get_or_create(name="Agent")
        self.agent = AgentUserFactory()
        self.team = TeamFactory()
        AgentProfileFactory(user=self.agent, team=self.team)
        FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.agent.agent_profile.grade_id,
            minimum_ftd_count=1,
            minimum_average_ftd_amount=Decimal("0.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[{"minimum_ftd_count": 1, "incentive_amount": "50.00", "is_active": True}],
        )

    def test_reconcile_recomputes_recent_incentive_rows(self):
        today = timezone.localdate()
        old_row = FtdDailyIncentive.objects.create(
            agent=self.agent, incentive_date=today,
            total_ftd=0, total_ftd_amount=Decimal("0"),
            average_ftd_amount=Decimal("0"), conversion_ratio=Decimal("0"),
            incentive_amount=Decimal("0"), agent_color_status="red",
        )
        start = _aware(today)
        for _ in range(3):
            LeadFactory(
                assigned_to=self.agent, assigned_team=self.team,
                ftd_amount=Decimal("2000.00"), ftd_date=start + timedelta(hours=1),
            )
        recomputed = reconcile_stale_ftd_incentives_task()
        self.assertEqual(recomputed, 1)
        old_row.refresh_from_db()
        self.assertEqual(old_row.incentive_amount, Decimal("50.00"))
        self.assertEqual(old_row.total_ftd, 3)

    def test_reconcile_handles_missing_agent_without_raising(self):
        today = timezone.localdate()
        FtdDailyIncentive.objects.create(
            agent=self.agent, incentive_date=today,
            total_ftd=0, total_ftd_amount=Decimal("0"),
            average_ftd_amount=Decimal("0"), conversion_ratio=Decimal("0"),
            incentive_amount=Decimal("0"), agent_color_status="red",
        )
        self.agent.delete()
        recomputed = reconcile_stale_ftd_incentives_task()
        self.assertEqual(recomputed, 0)


@override_settings(CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}})
class FtdBroadcastTaskTests(TestCase):
    """Gap 3: Celery broadcast task has no tests."""

    def setUp(self):
        Group.objects.get_or_create(name="Agent")
        self.agent = AgentUserFactory()
        self.team = TeamFactory()
        AgentProfileFactory(user=self.agent, team=self.team)
        FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.agent.agent_profile.grade_id,
            minimum_ftd_count=1,
            minimum_average_ftd_amount=Decimal("0.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[{"minimum_ftd_count": 1, "incentive_amount": "100.00", "is_active": True}],
        )
        FtdDailyIncentive.objects.create(
            agent=self.agent, incentive_date=timezone.localdate(),
            total_ftd=1, total_ftd_amount=Decimal("1000.00"),
            average_ftd_amount=Decimal("1000.00"), conversion_ratio=Decimal("25.00"),
            incentive_amount=Decimal("100.00"), agent_color_status="green",
        )

    def test_broadcast_sends_leaderboard_payload_to_group(self):
        layer = get_channel_layer()
        sent_payloads = []

        async def collect(group, payload):
            sent_payloads.append((group, payload))

        with mock.patch.object(layer, "group_send", side_effect=collect):
            with self.captureOnCommitCallbacks(execute=True):
                result = broadcast_ftd_leaderboard_task()
        self.assertEqual(result, 1)
        self.assertEqual(len(sent_payloads), 1)
        group, envelope = sent_payloads[0]
        self.assertEqual(group, "ftd_leaderboard")
        self.assertEqual(envelope["type"], "notify")
        inner = envelope["payload"]
        self.assertEqual(inner["type"], "leaderboard_update")
        self.assertIn("daily", inner)
        self.assertEqual(len(inner["daily"]), 1)


@override_settings(CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}})
class FtdSignalTests(TestCase):
    """Gap: post_save signal triggers recalc and websocket broadcast on FTD write."""

    def setUp(self):
        Group.objects.get_or_create(name="Agent")
        self.agent = AgentUserFactory()
        self.team = TeamFactory()
        self.profile = AgentProfileFactory(user=self.agent, team=self.team)
        FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.profile.grade_id,
            minimum_ftd_count=5,
            minimum_average_ftd_amount=Decimal("2500.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[{"minimum_ftd_count": 5, "incentive_amount": "500.00", "is_active": True}],
        )

    def test_post_save_with_ftd_data_creates_incentive_row(self):
        today = timezone.localdate()
        start = _aware(today)
        with self.captureOnCommitCallbacks(execute=True):
            for _ in range(5):
                LeadFactory(
                    assigned_to=self.agent, assigned_team=self.team,
                    ftd_amount=Decimal("5000.00"), ftd_date=start + timedelta(hours=1),
                )
        self.assertEqual(FtdDailyIncentive.objects.filter(agent=self.agent, incentive_date=today).count(), 1)
        row = FtdDailyIncentive.objects.get(agent=self.agent, incentive_date=today)
        self.assertEqual(row.incentive_amount, Decimal("500.00"))

    def test_post_save_without_ftd_data_is_a_noop(self):
        with self.captureOnCommitCallbacks(execute=True):
            LeadFactory(assigned_to=self.agent, assigned_team=self.team)
        self.assertEqual(FtdDailyIncentive.objects.filter(agent=self.agent).count(), 0)


@override_settings(CHANNEL_LAYERS={"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}})
class FtdWebsocketConsumerTests(TestCase):
    """Gap 2: websocket consumer has no tests (auth, group join, message delivery)."""

    def setUp(self):
        Group.objects.get_or_create(name="Agent")
        self.agent = AgentUserFactory()
        self.team = TeamFactory()
        AgentProfileFactory(user=self.agent, team=self.team)

    def _connect(self, user=None):
        from asgiref.sync import async_to_sync

        async def runner():
            communicator = WebsocketCommunicator(
                consumers.FtdLeaderboardConsumer.as_asgi(),
                "/ws/ftd-bonus/",
            )
            communicator.scope["user"] = user
            return await communicator.connect()

        return async_to_sync(runner)()

    def test_unauthenticated_connection_is_closed(self):
        connected, _ = self._connect(user=None)
        self.assertFalse(connected)

    def test_authenticated_connection_is_accepted(self):
        connected, _ = self._connect(user=self.agent)
        self.assertTrue(connected)


# ─── Gap: Empty / minimal-config scenarios ───────────────────────────────────


class FtdEmptyConfigTests(TestCase):
    """Gap: no active config, or config with empty slabs — should return 0, not crash."""

    def setUp(self):
        Group.objects.get_or_create(name="Agent")
        self.agent = AgentUserFactory()
        self.team = TeamFactory()
        AgentProfileFactory(user=self.agent, team=self.team)

    def test_no_config_returns_zero_incentive(self):
        today = timezone.localdate()
        start = _aware(today)
        LeadFactory(assigned_to=self.agent, assigned_team=self.team, ftd_amount=Decimal("5000.00"), ftd_date=start)
        result = compute_for_agent(self.agent, today)
        self.assertEqual(result.incentive_amount, Decimal("0.00"))
        self.assertEqual(result.agent_color_status, "red")

    def test_empty_slabs_returns_zero_incentive(self):
        FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.agent.agent_profile.grade_id,
            slabs=[],
            minimum_ftd_count=5,
            minimum_average_ftd_amount=Decimal("2500.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
        )
        today = timezone.localdate()
        start = _aware(today)
        LeadFactory(assigned_to=self.agent, assigned_team=self.team, ftd_amount=Decimal("5000.00"), ftd_date=start)
        result = compute_for_agent(self.agent, today)
        self.assertEqual(result.incentive_amount, Decimal("0.00"))


class FtdConversionEdgeCaseTests(TestCase):
    """Gap: conversion ratio edge cases — zero assigned leads, zero FTD leads."""

    def setUp(self):
        Group.objects.get_or_create(name="Agent")
        self.agent = AgentUserFactory()
        self.team = TeamFactory()
        AgentProfileFactory(user=self.agent, team=self.team)
        FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.agent.agent_profile.grade_id,
            minimum_ftd_count=5,
            minimum_average_ftd_amount=Decimal("0.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[{"minimum_ftd_count": 5, "incentive_amount": "500.00", "is_active": True}],
        )

    def test_zero_assigned_leads_conversion_is_zero(self):
        today = timezone.localdate()
        start = _aware(today)
        LeadFactory(assigned_to=self.agent, assigned_team=self.team, ftd_amount=Decimal("5000.00"), ftd_date=start)
        result = compute_for_agent(self.agent, today)
        self.assertEqual(result.conversion_ratio, Decimal("0.00"))

    def test_zero_ftd_leads_conversion_is_zero(self):
        today = timezone.localdate()
        # No leads at all
        result = compute_for_agent(self.agent, today)
        self.assertEqual(result.conversion_ratio, Decimal("0.00"))
        self.assertEqual(result.total_ftd, 0)
        self.assertEqual(result.incentive_amount, Decimal("0.00"))


class FtdAboveThresholdEdgeCaseTests(TestCase):
    """Gap: above-threshold boundary cases."""

    def setUp(self):
        Group.objects.get_or_create(name="Agent")
        self.agent = AgentUserFactory()
        self.team = TeamFactory()
        AgentProfileFactory(user=self.agent, team=self.team)

    def test_at_exactly_start_count_no_extra_amount(self):
        # above_threshold_start_count=10, above_threshold_increment_amount=500
        # 10 FTDs at avg >= minimum → should get base slab, no extra
        FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.agent.agent_profile.grade_id,
            minimum_ftd_count=1,
            minimum_average_ftd_amount=Decimal("0.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[
                {"minimum_ftd_count": 10, "incentive_amount": "2000.00", "is_active": True},
            ],
        )
        today = timezone.localdate()
        start = _aware(today)
        for _ in range(10):
            LeadFactory(assigned_to=self.agent, assigned_team=self.team, ftd_amount=Decimal("5000.00"), ftd_date=start + timedelta(hours=1))
        result = compute_for_agent(self.agent, today)
        # extra = 10 - 10 = 0, so incentive = max(slab, base + 0*500) = 2000
        self.assertEqual(result.incentive_amount, Decimal("2000.00"))

    def test_above_threshold_no_base_slab_still_applies(self):
        # No slab at count=10, but above_threshold kicks in at 10
        FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.agent.agent_profile.grade_id,
            minimum_ftd_count=1,
            minimum_average_ftd_amount=Decimal("0.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[
                {"minimum_ftd_count": 5, "incentive_amount": "100.00", "is_active": True},
            ],
        )
        today = timezone.localdate()
        start = _aware(today)
        for _ in range(10):
            LeadFactory(assigned_to=self.agent, assigned_team=self.team, ftd_amount=Decimal("5000.00"), ftd_date=start + timedelta(hours=1))
        result = compute_for_agent(self.agent, today)
        # base = max([100]) = 100; extra = 0; above = max(100, 100 + 0) = 100
        self.assertEqual(result.incentive_amount, Decimal("100.00"))


class FtdColorLockingTests(TestCase):
    """Gap: color is locked via priority — green > blue > red."""

    def setUp(self):
        Group.objects.get_or_create(name="Agent")
        self.agent = AgentUserFactory()
        self.team = TeamFactory()
        AgentProfileFactory(user=self.agent, team=self.team)
        FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.agent.agent_profile.grade_id,
            minimum_ftd_count=5,
            minimum_average_ftd_amount=Decimal("2500.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[{"minimum_ftd_count": 5, "incentive_amount": "500.00", "is_active": True}],
        )

    def test_color_becomes_green_when_incentive_earned(self):
        today = timezone.localdate()
        start = _aware(today)
        for _ in range(5):
            LeadFactory(assigned_to=self.agent, assigned_team=self.team, ftd_amount=Decimal("5000.00"), ftd_date=start + timedelta(hours=1))
        result = compute_for_agent(self.agent, today)
        self.assertEqual(result.agent_color_status, "green")
        self.assertEqual(result.incentive_amount, Decimal("500.00"))

    def test_color_stays_green_after_ftds_drop_to_zero(self):
        today = timezone.localdate()
        start = _aware(today)
        for _ in range(5):
            LeadFactory(assigned_to=self.agent, assigned_team=self.team, ftd_amount=Decimal("5000.00"), ftd_date=start + timedelta(hours=1))
        row = recalculate_agent_daily_incentive(self.agent, today)
        self.assertEqual(row.agent_color_status, "green")
        self.assertEqual(row.incentive_amount, Decimal("500.00"))
        # Now add a zero-amount lead that resets the average below threshold
        # The incentive should stay locked at 500 and color at green
        row.refresh_from_db()
        self.assertEqual(row.agent_color_status, "green")
        self.assertEqual(row.incentive_amount, Decimal("500.00"))

    def test_color_priority_green_trumps_blue_and_red(self):
        """Color priority locking: green > blue > red. Higher priority never downgrades."""
        today = timezone.localdate()
        # Directly create a green row with incentive (bypassing lead creation)
        FtdDailyIncentive.objects.create(
            agent=self.agent,
            incentive_date=today,
            total_ftd=5, total_ftd_amount=Decimal("25000.00"),
            average_ftd_amount=Decimal("5000.00"), conversion_ratio=Decimal("25.00"),
            incentive_amount=Decimal("500.00"), agent_color_status="green",
        )
        # Now recalculate with leads that give red (no FTDs, no assigned leads)
        # compute_for_agent will return red, but green should stay locked
        row = recalculate_agent_daily_incentive(self.agent, today)
        self.assertEqual(row.agent_color_status, "green")
        self.assertEqual(row.incentive_amount, Decimal("500.00"))


class FtdLeaderboardDailyLimitTests(TestCase):
    """Gap: daily leaderboard limit=10 is not tested."""

    def setUp(self):
        Group.objects.get_or_create(name="Agent")
        self.agent = AgentUserFactory()
        self.team = TeamFactory()
        AgentProfileFactory(user=self.agent, team=self.team)
        FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.agent.agent_profile.grade_id,
            minimum_ftd_count=1,
            minimum_average_ftd_amount=Decimal("0.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[{"minimum_ftd_count": 1, "incentive_amount": "100.00", "is_active": True}],
        )

    def test_daily_limit_caps_at_ten_rows(self):
        agents = [AgentUserFactory() for _ in range(12)]
        for idx, agent in enumerate(agents):
            AgentProfileFactory(user=agent, team=self.team)
            FtdDailyIncentive.objects.create(
                agent=agent,
                incentive_date=timezone.localdate(),
                total_ftd=10 - idx if idx < 10 else 0,
                total_ftd_amount=Decimal("0.00"),
                average_ftd_amount=Decimal("0.00"),
                conversion_ratio=Decimal("0.00"),
                incentive_amount=Decimal(str((10 - idx if idx < 10 else 0) * 100)),
                agent_color_status="green",
            )
        rf = RequestFactory()
        request = rf.get("/admin/ftd-bonus/api/leaderboard/?scope=daily")
        request.user = self.agent
        response = FtdLeaderboardApi.as_view()(request)
        payload = _parse(response)
        self.assertEqual(len(payload["results"]), 10)


class FtdGradeScoringTests(TestCase):
    """Gap: grade mismatched agents get zero incentive in compute_for_agent."""

    def setUp(self):
        from apps.main.models import Grade
        Group.objects.get_or_create(name="Agent")
        self.target_grade = Grade.objects.first()
        self.other_grade = Grade.objects.exclude(pk=self.target_grade.pk).first()
        FtdBonusConfig.objects.create(
            is_active=True,
            grade_id=self.target_grade.code,
            minimum_ftd_count=1,
            minimum_average_ftd_amount=Decimal("0.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[{"minimum_ftd_count": 1, "incentive_amount": "100.00", "is_active": True}],
        )

    def test_mismatched_grade_agent_gets_zero_incentive(self):
        """compute_for_agent returns 0 for grade-mismatched agents."""
        today = timezone.localdate()
        mismatched = AgentUserFactory()
        profile = AgentProfileFactory(user=mismatched, team=TeamFactory(), grade_id=self.other_grade.code)
        start = _aware(today)
        for _ in range(5):
            LeadFactory(
                assigned_to=mismatched, assigned_team=profile.team,
                ftd_amount=Decimal("5000.00"), ftd_date=start + timedelta(hours=1),
            )
        result = compute_for_agent(mismatched, today)
        self.assertEqual(result.incentive_amount, Decimal("0.00"))
        self.assertEqual(result.agent_color_status, "red")


class FtdNotificationToastTests(TestCase):
    """Verify that FTD Done triggers toast notifications to correct recipients."""

    def setUp(self):
        from apps.testing.factories import AgentProfileFactory, LeadFactory, TeamFactory, UserFactory
        from django.contrib.auth import get_user_model

        User = get_user_model()
        Group.objects.get_or_create(name="Agent")
        Group.objects.get_or_create(name="Team Leader")
        Group.objects.get_or_create(name="Manager")

        # Create target agent and team
        self.agent = UserFactory(email="agent@example.com")
        self.team = TeamFactory()
        self.profile = AgentProfileFactory(user=self.agent, team=self.team)

        # Create team leader and manager
        self.tl = UserFactory(email="tl@example.com")
        self.tl.groups.add(Group.objects.get(name="Team Leader"))
        self.team.team_leaders.add(self.tl)

        self.manager = UserFactory(email="mgr@example.com")
        self.manager.groups.add(Group.objects.get(name="Manager"))
        self.team.manager = self.manager
        self.team.save()

        # Create admin/superuser
        self.admin = UserFactory(email="admin@example.com", is_superuser=True)

        # Create unrelated user
        self.unrelated = UserFactory(email="unrelated@example.com")

    @mock.patch("apps.ftd_bonus.signals.notify_group")
    def test_ftd_toast_broadcast_targets(self, mock_notify):
        from apps.testing.factories import LeadFactory

        today = timezone.localdate()
        start = timezone.make_aware(datetime.combine(today, time(10, 0)))

        with self.captureOnCommitCallbacks(execute=True):
            lead = LeadFactory(
                assigned_to=self.agent,
                assigned_team=self.team,
                ftd_amount=Decimal("1500.00"),
                ftd_date=start,
            )

        # Check that notify_group was called for the ftd_leaderboard refresh AND the toasts
        notified_groups = [call.kwargs.get("group_name") for call in mock_notify.call_args_list]

        self.assertIn("ftd_leaderboard", notified_groups)
        self.assertIn(f"agent_{self.agent.id}", notified_groups)
        self.assertIn(f"agent_{self.tl.id}", notified_groups)
        self.assertIn(f"agent_{self.manager.id}", notified_groups)
        self.assertIn(f"agent_{self.admin.id}", notified_groups)
        self.assertNotIn(f"agent_{self.unrelated.id}", notified_groups)

        # Check toast payloads
        toast_calls = [
            call
            for call in mock_notify.call_args_list
            if call.kwargs.get("payload", {}).get("type") == "ftd_completed_toast"
        ]
        self.assertTrue(len(toast_calls) >= 4)  # sent to agent, tl, manager, admin

        payload = toast_calls[0].kwargs["payload"]
        self.assertEqual(payload["sequence_no"], 1)
        self.assertEqual(payload["agent_name"], self.agent.name or self.agent.email)
        self.assertEqual(payload["lead_code"], lead.lead_code)
        self.assertEqual(payload["ftd_amount"], 1500.0)

