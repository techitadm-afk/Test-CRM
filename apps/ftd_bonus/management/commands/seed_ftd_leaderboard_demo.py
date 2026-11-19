from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from apps.ftd_bonus.models import FtdBonusConfig, FtdDailyIncentive
from apps.main.models import AgentProfile, Team, User


class Command(BaseCommand):
    help = "Seed demo FTD leaderboard data for today, weekly, and monthly leaderboard views."

    @transaction.atomic
    def handle(self, *args, **options):
        agent_group = Group.objects.get_or_create(name="Agent")[0]
        manager = self._get_or_create_manager()
        team = self._get_or_create_team(manager)
        agents = self._get_or_create_agents(team, agent_group, count=12)
        config = self._get_or_create_config(agents[0].agent_profile.grade_id)
        created = self._seed_incentive_rows(agents)

        self.stdout.write(
            self.style.SUCCESS(
                f"Seeded FTD leaderboard demo data: agents={len(agents)}, rows={created}, config={config.id}"
            )
        )

    def _get_or_create_manager(self):
        manager = User.objects.filter(groups__name="Manager").order_by("id").first()
        if manager:
            return manager
        manager = User.objects.create_user(
            email="ftd.manager@example.test",
            name="FTD Manager",
            password="not-used",
            is_staff=True,
        )
        Group.objects.get_or_create(name="Manager")[0].user_set.add(manager)
        return manager

    def _get_or_create_team(self, manager):
        team = Team.objects.filter(managers=manager).order_by("id").first()
        if team:
            return team
        team = Team.objects.create(name="FTD Demo Team")
        team.managers.add(manager)
        return team

    def _get_or_create_agents(self, team, agent_group, count: int):
        agents = list(User.objects.filter(groups=agent_group, agent_profile__isnull=False).order_by("id")[:count])
        if len(agents) >= count:
            return agents[:count]

        existing = len(agents)
        for idx in range(existing, count):
            user = User.objects.create_user(
                email=f"ftd.agent.{idx + 1}@example.test",
                name=f"FTD Agent {idx + 1}",
                password="not-used",
                is_staff=True,
            )
            user.groups.add(agent_group)
            AgentProfile.objects.create(
                user=user,
                agent_id=f"FTD-DEMO-{idx + 1:02d}",
                mobile=f"95{idx + 1:08d}"[-10:],
                grade_id="G1_WFO" if idx % 2 == 0 else "G2",
                team=team,
            )
            agents.append(user)
        return agents

    def _get_or_create_config(self, grade_id):
        config = FtdBonusConfig.objects.order_by("id").first()
        if config:
            config.grade_id = grade_id
            config.minimum_ftd_count = 5
            config.minimum_average_ftd_amount = Decimal("2500.00")
            config.conversion_ratio_threshold = Decimal("20.00")
            config.above_threshold_start_count = 10
            config.above_threshold_increment_amount = Decimal("500.00")
            config.slabs = [
                {"minimum_ftd_count": 5, "incentive_amount": "500.00", "is_active": True},
                {"minimum_ftd_count": 6, "incentive_amount": "700.00", "is_active": True},
                {"minimum_ftd_count": 7, "incentive_amount": "1000.00", "is_active": True},
                {"minimum_ftd_count": 10, "incentive_amount": "2000.00", "is_active": True},
            ]
            config.is_active = True
            config.save()
            return config

        return FtdBonusConfig.objects.create(
            name="FTD Demo Config",
            is_active=True,
            grade_id=grade_id,
            minimum_ftd_count=5,
            minimum_average_ftd_amount=Decimal("2500.00"),
            conversion_ratio_threshold=Decimal("20.00"),
            above_threshold_start_count=10,
            above_threshold_increment_amount=Decimal("500.00"),
            slabs=[
                {"minimum_ftd_count": 5, "incentive_amount": "500.00", "is_active": True},
                {"minimum_ftd_count": 6, "incentive_amount": "700.00", "is_active": True},
                {"minimum_ftd_count": 7, "incentive_amount": "1000.00", "is_active": True},
                {"minimum_ftd_count": 10, "incentive_amount": "2000.00", "is_active": True},
            ],
        )

    def _seed_incentive_rows(self, agents):
        today = timezone.localdate()
        created = 0

        # Today: populate 10 distinct leaders so the daily top 10 is obvious.
        for rank, agent_index in enumerate(range(10)):
            total_ftd = 15 - rank
            avg_amount = 3600 - (rank * 120)
            incentive = Decimal("2500.00") + (Decimal(15 - rank) - Decimal("10")) * Decimal("500.00")
            color = "green" if rank < 6 else ("blue" if rank < 8 else "red")
            self._upsert_row(
                agents[agent_index],
                today,
                total_ftd,
                avg_amount,
                incentive,
                color,
            )
            created += 1

        # Tomorrow: same ten rows, but with a different ordering and a different top group.
        tomorrow = today + timedelta(days=1)
        for rank, agent_index in enumerate([3, 4, 5, 6, 7, 8, 9, 0, 1, 2]):
            total_ftd = 14 - rank
            avg_amount = 3300 - (rank * 90)
            incentive = Decimal("2200.00") + (Decimal(14 - rank) - Decimal("10")) * Decimal("400.00")
            color = "green" if rank < 5 else ("blue" if rank < 8 else "red")
            self._upsert_row(
                agents[agent_index],
                tomorrow,
                total_ftd,
                avg_amount,
                incentive,
                color,
            )
            created += 1

        # Last 5 days: make the weekly top 3 belong to agents 7, 8, 9.
        weekly_windows = {
            2: [(7, 18, 4100, "green"), (8, 17, 4050, "green"), (9, 16, 4000, "green"), (0, 6, 2500, "blue"), (1, 5, 2450, "red")],
            3: [(7, 17, 4080, "green"), (8, 16, 4030, "green"), (9, 15, 3980, "green"), (0, 5, 2480, "blue"), (1, 4, 2420, "red")],
            4: [(7, 16, 4060, "green"), (8, 15, 4010, "green"), (9, 14, 3960, "green"), (0, 4, 2460, "blue"), (1, 3, 2400, "red")],
            5: [(7, 15, 4040, "green"), (8, 14, 3990, "green"), (9, 13, 3940, "green"), (0, 3, 2440, "blue"), (1, 2, 2380, "red")],
            6: [(7, 14, 4020, "green"), (8, 13, 3970, "green"), (9, 12, 3920, "green"), (0, 2, 2420, "blue"), (1, 1, 2360, "red")],
        }
        for offset, rows in weekly_windows.items():
            target_date = today - timedelta(days=offset)
            for agent_index, total_ftd, avg_amount, color in rows:
                incentive = Decimal("1800.00") if agent_index in {7, 8, 9} else (Decimal("500.00") if total_ftd >= 5 else Decimal("0.00"))
                self._upsert_row(
                    agents[agent_index],
                    target_date,
                    total_ftd,
                    avg_amount,
                    incentive,
                    color,
                )
                created += 1

        # Last 30 days: give a different cluster the strongest accumulated incentive.
        for offset in range(7, 30):
            target_date = today - timedelta(days=offset)
            for agent_index in range(6, 10):
                base_ftd = 9 - ((offset + agent_index) % 4)
                total_ftd = max(1, base_ftd)
                avg_amount = 2600 + ((offset * 19 + agent_index * 31) % 700)
                if agent_index in {6, 7}:
                    incentive = Decimal("2200.00")
                    color = "green"
                elif agent_index in {8, 9}:
                    incentive = Decimal("1600.00")
                    color = "green"
                else:
                    incentive = Decimal("500.00") if total_ftd >= 5 else Decimal("0.00")
                    color = "green" if incentive > 0 else "blue"
                self._upsert_row(
                    agents[agent_index],
                    target_date,
                    total_ftd,
                    avg_amount,
                    incentive,
                    color,
                )
                created += 1

        return created

    def _upsert_row(self, agent, incentive_date, total_ftd, avg_amount, incentive, color):
        total_amount = Decimal(str(avg_amount)) * Decimal(str(total_ftd))
        FtdDailyIncentive.objects.update_or_create(
            agent=agent,
            incentive_date=incentive_date,
            defaults={
                "total_ftd": total_ftd,
                "total_ftd_amount": total_amount,
                "average_ftd_amount": Decimal(str(avg_amount)),
                "conversion_ratio": Decimal("0.00"),
                "incentive_amount": incentive,
                "agent_color_status": color,
            },
        )

    def _incentive_for(self, total_ftd):
        if total_ftd >= 10:
            return Decimal("2000.00") + (Decimal(total_ftd - 10) * Decimal("500.00"))
        if total_ftd >= 7:
            return Decimal("1000.00")
        if total_ftd >= 6:
            return Decimal("700.00")
        if total_ftd >= 5:
            return Decimal("500.00")
        return Decimal("0.00")
