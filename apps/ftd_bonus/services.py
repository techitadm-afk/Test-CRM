from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal

from django.db import transaction
from django.db.models import Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.ftd_bonus.models import FtdBonusConfig, FtdDailyIncentive
from apps.leads.models import Lead, LeadAssignment


@dataclass(frozen=True)
class FtdBonusResult:
    total_ftd: int
    total_ftd_amount: Decimal
    average_ftd_amount: Decimal
    conversion_ratio: Decimal
    incentive_amount: Decimal
    agent_color_status: str


def _bounds(day):
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime.combine(day, time.min), tz)
    end = timezone.make_aware(datetime.combine(day, time.max), tz)
    return start, end


def get_active_config(agent) -> FtdBonusConfig | None:
    grade_id = getattr(getattr(agent, "agent_profile", None), "grade_id", None)
    if not grade_id:
        return None
    return (
        FtdBonusConfig.objects.filter(is_active=True, grade_id=grade_id)
        .order_by("-updated_at", "-id")
        .first()
    )


def compute_for_agent(agent, incentive_date=None) -> FtdBonusResult:
    incentive_date = incentive_date or timezone.localdate()
    start, end = _bounds(incentive_date)
    leads = Lead.objects.filter(assigned_to=agent, ftd_date__gte=start, ftd_date__lte=end)
    total = leads.count()
    import math
    total_amount = leads.aggregate(v=Coalesce(Sum("ftd_amount"), Value(Decimal("0.00"))))["v"] or Decimal("0.00")
    avg = Decimal(str(math.ceil(total_amount / total))) if total else Decimal("0.00")
    assigned = LeadAssignment.objects.filter(agent=agent, assigned_at__gte=start, assigned_at__lte=end).count()
    conversion = Decimal(str(math.ceil(Decimal(total) / Decimal(assigned) * Decimal("100")))) if assigned else Decimal("0.00")
    config = get_active_config(agent)
    if not config:
        return FtdBonusResult(total, total_amount, avg, conversion, Decimal("0.00"), "red")
    slabs = list(config.slabs or [])
    tiers = sorted(
        [
            {
                "minimum_ftd_count": int(slab.get("minimum_ftd_count") or 0),
                "incentive_amount": Decimal(str(slab.get("incentive_amount") or "0")),
                "is_active": bool(slab.get("is_active", True)),
            }
            for slab in slabs
            if isinstance(slab, dict)
        ],
        key=lambda t: t["minimum_ftd_count"],
    )
    incentive = Decimal("0.00")
    for tier in tiers:
        if not tier["is_active"]:
            continue
        if tier["minimum_ftd_count"] <= total and avg >= config.minimum_average_ftd_amount and tier["incentive_amount"] >= incentive:
            incentive = tier["incentive_amount"]
    if total >= config.above_threshold_start_count and avg >= config.minimum_average_ftd_amount:
        extra = total - config.above_threshold_start_count
        base = max([t["incentive_amount"] for t in tiers if t["minimum_ftd_count"] <= config.above_threshold_start_count] or [Decimal("0.00")])
        incentive = max(incentive, base + (Decimal(extra) * config.above_threshold_increment_amount))
    current = FtdDailyIncentive.objects.filter(agent=agent, incentive_date=incentive_date).first()
    incentive = max(incentive, current.incentive_amount if current else Decimal("0.00"))
    color = "green" if incentive > 0 else ("blue" if conversion >= config.conversion_ratio_threshold else "red")
    return FtdBonusResult(total, total_amount, avg, conversion, incentive, color)


def recalculate_agent_daily_incentive(agent, incentive_date=None):
    incentive_date = incentive_date or timezone.localdate()
    result = compute_for_agent(agent, incentive_date)
    with transaction.atomic():
        row, _ = FtdDailyIncentive.objects.select_for_update().get_or_create(agent=agent, incentive_date=incentive_date)
        if result.incentive_amount > row.incentive_amount:
            row.locked_at = timezone.now()
        row.total_ftd = result.total_ftd
        row.total_ftd_amount = result.total_ftd_amount
        row.average_ftd_amount = result.average_ftd_amount
        row.conversion_ratio = result.conversion_ratio
        row.incentive_amount = max(row.incentive_amount, result.incentive_amount)
        # Lock green: incentive > 0 takes priority over color derived from conversion ratio
        color_priority = {"red": 0, "blue": 1, "green": 2}
        current_priority = color_priority.get(row.agent_color_status, 0)
        new_priority = color_priority.get(result.agent_color_status, 0)
        if new_priority > current_priority:
            row.agent_color_status = result.agent_color_status
        row.save()
    return row
