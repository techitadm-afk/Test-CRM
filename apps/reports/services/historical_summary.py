from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db.models import CharField, Count, DecimalField, F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from apps.leads.models import Lead
from apps.leads.models import LeadAssignment
from apps.leads.models import LeadCall
from apps.leads.models import LeadReminder
from apps.ftd_bonus.models import FtdDailyIncentive
from .agent_summary import visible_agents_queryset

User = get_user_model()


def resolve_date_window(request):
    tz = timezone.get_current_timezone()
    today = timezone.localdate()
    preset = (request.GET.get("date_preset") or "this_week").strip()

    if preset == "today":
        start_date = today
        end_date = today
    elif preset == "yesterday":
        start_date = today - timedelta(days=1)
        end_date = start_date
    elif preset == "this_month":
        start_date = today.replace(day=1)
        end_date = today
    elif preset == "custom":
        start_raw = (request.GET.get("start_date") or "").strip()
        end_raw = (request.GET.get("end_date") or "").strip()
        start_date = timezone.datetime.strptime(start_raw, "%Y-%m-%d").date() if start_raw else None
        end_date = timezone.datetime.strptime(end_raw, "%Y-%m-%d").date() if end_raw else None
    else:  # default this_week
        start_date = today - timedelta(days=today.weekday())
        end_date = today
        preset = "this_week"

    valid = bool(start_date and end_date)
    if valid and start_date > end_date:
        start_date, end_date = end_date, start_date

    start_dt = timezone.make_aware(datetime.combine(start_date, time.min), tz) if valid else None
    end_dt = timezone.make_aware(datetime.combine(end_date, time.max), tz) if valid else None
    days_count = ((end_date - start_date).days + 1) if valid else 0
    return {
        "preset": preset,
        "start_date": start_date,
        "end_date": end_date,
        "start_dt": start_dt,
        "end_dt": end_dt,
        "days_count": max(days_count, 1) if valid else 0,
        "valid": valid,
    }


def report_queryset(request_user, start_dt, end_dt, include_inactive: bool = True):
    if not start_dt or not end_dt:
        return visible_agents_queryset(request_user, include_inactive=include_inactive).none()

    team_leader_name_sq = Subquery(
        User.objects.filter(led_teams__id=OuterRef("agent_profile__team_id")).order_by("id").values("name")[:1],
        output_field=CharField(),
    )

    call_window = LeadCall.objects.filter(agent_id=OuterRef("pk"), call_connected=True, placed_at__gte=start_dt, placed_at__lte=end_dt)
    total_calls_sq = Subquery(call_window.values("agent_id").annotate(total=Count("id")).values("total")[:1])
    answered_calls_sq = Subquery(
        call_window.filter(
            Q(is_outgoing=True, outbound_sec__gt=0) | Q(is_outgoing=False, inbound_sec__gt=0)
        ).values("agent_id").annotate(total=Count("id")).values("total")[:1]
    )
    missed_calls_sq = Subquery(
        call_window.filter(
            Q(is_outgoing=True, outbound_sec=0) | Q(is_outgoing=False, inbound_sec=0)
        ).values("agent_id").annotate(total=Count("id")).values("total")[:1]
    )
    talktime_sq = Subquery(
        call_window.values("agent_id").annotate(
            total=Coalesce(Sum("outbound_sec"), 0) + Coalesce(Sum("inbound_sec"), 0)
        ).values("total")[:1]
    )

    outbound_total_calls_sq = Subquery(
        call_window.filter(is_outgoing=True).values("agent_id").annotate(total=Count("id")).values("total")[:1]
    )
    outbound_answered_calls_sq = Subquery(
        call_window.filter(is_outgoing=True, outbound_sec__gt=0).values("agent_id").annotate(total=Count("id")).values("total")[:1]
    )
    outbound_missed_calls_sq = Subquery(
        call_window.filter(is_outgoing=True, outbound_sec=0).values("agent_id").annotate(total=Count("id")).values("total")[:1]
    )
    outbound_talktime_sec_sq = Subquery(
        call_window.filter(is_outgoing=True).values("agent_id").annotate(total=Coalesce(Sum("outbound_sec"), 0)).values("total")[:1]
    )

    inbound_total_calls_sq = Subquery(
        call_window.filter(is_outgoing=False).values("agent_id").annotate(total=Count("id")).values("total")[:1]
    )
    inbound_answered_calls_sq = Subquery(
        call_window.filter(is_outgoing=False, inbound_sec__gt=0).values("agent_id").annotate(total=Count("id")).values("total")[:1]
    )
    inbound_missed_calls_sq = Subquery(
        call_window.filter(is_outgoing=False, inbound_sec=0).values("agent_id").annotate(total=Count("id")).values("total")[:1]
    )
    inbound_talktime_sec_sq = Subquery(
        call_window.filter(is_outgoing=False).values("agent_id").annotate(total=Coalesce(Sum("inbound_sec"), 0)).values("total")[:1]
    )

    follow_up_sq = Subquery(
        LeadReminder.objects.filter(created_by_id=OuterRef("pk"), completed_at__gte=start_dt, completed_at__lte=end_dt)
        .values("created_by_id").annotate(total=Count("lead_id", distinct=True)).values("total")[:1]
    )

    assignments = LeadAssignment.objects.filter(agent_id=OuterRef("pk"), assigned_at__gte=start_dt, assigned_at__lte=end_dt)
    lead_assigned_sq = Subquery(assignments.values("agent_id").annotate(total=Count("lead_id", distinct=True)).values("total")[:1])

    historical_claimed_leads_sq = Subquery(
        assignments.exclude(deactivation_reason="language_mismatch").filter(
            lead__calls__agent_id=F("agent_id"),
            lead__calls__call_connected=True,
        )
        .annotate(assigned_date=TruncDate("assigned_at"))
        .filter(lead__calls__placed_at__date=F("assigned_date"))
        .values("agent_id")
        .annotate(total=Count("lead_id", distinct=True))
        .values("total")[:1]
    )
    historical_created_leads_sq = Subquery(
        assignments.filter(
            lead__calls__agent_id=F("agent_id"),
            lead__calls__call_connected=True,
        )
        .annotate(assigned_date=TruncDate("assigned_at"))
        .filter(
            lead__created_at__date=F("assigned_date"),
            lead__calls__placed_at__date=F("assigned_date"),
        )
        .values("agent_id")
        .annotate(total=Count("lead_id", distinct=True))
        .values("total")[:1]
    )

    daily_ftd_qs = FtdDailyIncentive.objects.filter(agent_id=OuterRef("pk"), incentive_date__gte=start_dt.date(), incentive_date__lte=end_dt.date())
    total_ftd_sq = Subquery(
        Lead.objects.filter(
            assigned_to_id=OuterRef("pk"),
            ftd_date__date__gte=start_dt.date(),
            ftd_date__date__lte=end_dt.date(),
        )
        .values("assigned_to_id").annotate(total=Count("id")).values("total")[:1]
    )
    total_ftd_amount_sq = Subquery(
        Lead.objects.filter(
            assigned_to_id=OuterRef("pk"),
            ftd_date__date__gte=start_dt.date(),
            ftd_date__date__lte=end_dt.date(),
        )
        .values("assigned_to_id").annotate(total=Coalesce(Sum("ftd_amount"), Value(Decimal("0.00")))).values("total")[:1]
    )
    ftd_from_assigned_sq = Subquery(
        assignments.filter(
            is_active=True,
            lead__ftd_date__date__gte=start_dt.date(),
            lead__ftd_date__date__lte=end_dt.date(),
        )
        .values("agent_id")
        .annotate(total=Count("lead_id", distinct=True))
        .values("total")[:1]
    )
    ftd_amount_from_assigned_sq = Subquery(
        assignments.filter(
            is_active=True,
            lead__ftd_date__date__gte=start_dt.date(),
            lead__ftd_date__date__lte=end_dt.date(),
        )
        .values("agent_id")
        .annotate(total=Coalesce(Sum("lead__ftd_amount"), Value(Decimal("0.00"))))
        .values("total")[:1]
    )
    incentive_sq = Subquery(
        daily_ftd_qs.values("agent_id").annotate(total=Coalesce(Sum("incentive_amount"), Value(Decimal("0.00")))).values("total")[:1]
    )

    return visible_agents_queryset(request_user, include_inactive=include_inactive).annotate(
        agent_name=Coalesce(F("name"), F("email"), output_field=CharField()),
        team_name=Coalesce(F("agent_profile__team__name"), Value("-")),
        agent_grade=F("agent_profile__grade__code"),
        team_leader=Coalesce(team_leader_name_sq, Value("-")),
        historical_lead_assigned=Coalesce(lead_assigned_sq, 0),
        historical_claimed_leads=Coalesce(historical_claimed_leads_sq, 0),
        historical_created_leads=Coalesce(historical_created_leads_sq, 0),
        follow_up_count=Coalesce(follow_up_sq, 0),
        total_calls=Coalesce(total_calls_sq, 0),
        answered_calls=Coalesce(answered_calls_sq, 0),
        missed_calls=Coalesce(missed_calls_sq, 0),
        talktime_sec=Coalesce(talktime_sq, 0),
        outbound_total_calls=Coalesce(outbound_total_calls_sq, 0),
        outbound_answered_calls=Coalesce(outbound_answered_calls_sq, 0),
        outbound_missed_calls=Coalesce(outbound_missed_calls_sq, 0),
        outbound_talktime_sec=Coalesce(outbound_talktime_sec_sq, 0),
        inbound_total_calls=Coalesce(inbound_total_calls_sq, 0),
        inbound_answered_calls=Coalesce(inbound_answered_calls_sq, 0),
        inbound_missed_calls=Coalesce(inbound_missed_calls_sq, 0),
        inbound_talktime_sec=Coalesce(inbound_talktime_sec_sq, 0),
        total_ftd=Coalesce(total_ftd_sq, 0),
        total_ftd_amount=Coalesce(total_ftd_amount_sq, Value(Decimal("0.00")), output_field=DecimalField(max_digits=12, decimal_places=2)),
        incentive=Coalesce(incentive_sq, Value(Decimal("0.00")), output_field=DecimalField(max_digits=12, decimal_places=2)),
        ftd_from_lead_assigned=Coalesce(ftd_from_assigned_sq, 0),
        ftd_amount_from_lead_assigned=Coalesce(ftd_amount_from_assigned_sq, Value(Decimal("0.00")), output_field=DecimalField(max_digits=12, decimal_places=2)),
    )
