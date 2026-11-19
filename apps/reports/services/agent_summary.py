from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import models
from django.contrib.postgres.aggregates import StringAgg
from django.db.models import Case, CharField, Count, DecimalField, Exists, F, Max, Min, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.db.models.fields.json import KeyTextTransform
from django.utils import timezone

from apps.leads.constants import LeadStatus
from apps.leads.models import Lead
from apps.leads.models import LeadAssignment
from apps.leads.models import LeadCall
from apps.leads.models import LeadReminder
from apps.main.models import AgentProfile
from apps.ftd_bonus.models import FtdDailyIncentive
from apps.main.services.permissions import is_other_role

User = get_user_model()

AGENT_GROUPS = ("Agent", "Agent Group")
MANAGER_GROUPS = ("Manager", "Manager Group")
TEAM_LEADER_GROUPS = ("Team Leader", "Team Leader Group")


def utc_today_bounds():
    tz = timezone.get_current_timezone()
    now = timezone.now()
    local_now = timezone.localtime(now, tz)
    start_local = datetime.combine(local_now.date(), time.min)
    end_local = datetime.combine(local_now.date(), time.max)

    if timezone.is_naive(start_local):
        start_dt = timezone.make_aware(start_local, tz)
    else:
        start_dt = start_local

    if timezone.is_naive(end_local):
        end_dt = timezone.make_aware(end_local, tz)
    else:
        end_dt = end_local

    return start_dt, end_dt, local_now.date()


def scope_users_by_role(request_user, include_inactive: bool = False):
    # Use an `id__in` subquery instead of joining groups + DISTINCT on the base
    # queryset. Filtering directly on `groups__name__in` adds an INNER JOIN to
    # auth_user_groups, causing PostgreSQL to execute a inefficient Nested Loop
    # across auth_user_groups for every row when joined further downstream.
    agent_user_ids = User.groups.through.objects.filter(
        group__name__in=AGENT_GROUPS
    ).values("user_id")

    filters = {
        "id__in": agent_user_ids,
        "agent_profile__isnull": False,
    }
    if not include_inactive:
        filters["is_active"] = True
    qs = User.objects.filter(**filters).select_related("agent_profile", "agent_profile__team")

    group_names = set(request_user.groups.values_list("name", flat=True))
    is_manager = request_user.is_superuser or is_other_role(request_user) or bool(group_names.intersection(MANAGER_GROUPS))
    is_tl = bool(group_names.intersection(TEAM_LEADER_GROUPS))
    is_agent = bool(group_names.intersection(AGENT_GROUPS))

    if is_manager:
        return qs
    if is_tl and is_agent:
        # Combined role: team agents UNION self (as Agent)
        return qs.filter(
            Q(agent_profile__team__team_leaders=request_user) | Q(id=request_user.id)
        ).distinct()
    if is_tl:
        return qs.filter(agent_profile__team__team_leaders=request_user)
    if is_agent:
        return qs.filter(id=request_user.id)
    return qs.none()


visible_agents_queryset = scope_users_by_role


def report_queryset(request_user, include_inactive: bool = False):
    start, end, today = utc_today_bounds()
    team_leader_name_sq = Subquery(
        User.objects.filter(led_teams__id=OuterRef("agent_profile__team_id")).order_by("id").values("name")[:1],
        output_field=CharField(),
    )
    latest_call_today = LeadCall.objects.filter(
        agent_id=OuterRef("pk"),
        placed_at__gte=start,
        placed_at__lte=end,
    ).order_by("-placed_at", "-id")
    latest_call_pk_sq = Subquery(latest_call_today.values("pk")[:1])
    latest_call_id_sq = Subquery(latest_call_today.values("call_id")[:1], output_field=CharField())
    latest_call_ended_at_sq = Subquery(latest_call_today.values("ended_at")[:1], output_field=models.DateTimeField())
    call_window = LeadCall.objects.filter(
        agent_id=OuterRef("pk"),
        call_connected=True,
        placed_at__gte=start,
        placed_at__lte=end,
    )
    total_calls_sq = Subquery(
        call_window.values("agent_id").annotate(total=Count("id")).values("total")[:1]
    )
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
    talktime_sec_sq = Subquery(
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

    logged_in_time_sq = Subquery(
        call_window.values("agent_id").annotate(min_placed_at=Min("placed_at")).values("min_placed_at")[:1]
    )
    last_call_time_sq = Subquery(
        call_window.values("agent_id").annotate(max_placed_at=Max("placed_at")).values("max_placed_at")[:1]
    )
    follow_up_sq = Subquery(
        LeadReminder.objects.filter(
            created_by_id=OuterRef("pk"),
            completed_at__gte=start,
            completed_at__lte=end,
        )
        .values("created_by_id")
        .annotate(total=Count("lead_id", distinct=True))
        .values("total")[:1]
    )
    assignments_today = LeadAssignment.objects.filter(
        agent_id=OuterRef("pk"),
        assigned_at__gte=start,
        assigned_at__lte=end,
    )
    todays_lead_assigned_sq = Subquery(
        assignments_today.values("agent_id").annotate(total=Count("lead_id", distinct=True)).values("total")[:1]
    )
    todays_lead_claimed_sq = Subquery(
        assignments_today.exclude(deactivation_reason="language_mismatch").filter(
            lead__calls__call_connected=True,
            lead__calls__agent_id=OuterRef("pk"),
            lead__calls__placed_at__gte=start,
            lead__calls__placed_at__lte=end,
        )
        .values("agent_id")
        .annotate(total=Count("lead_id", distinct=True))
        .values("total")[:1]
    )
    todays_created_leads_sq = Subquery(
        assignments_today.filter(
            lead__created_at__gte=start,
            lead__created_at__lte=end,
            lead__calls__call_connected=True,
            lead__calls__agent_id=OuterRef("pk"),
            lead__calls__placed_at__gte=start,
            lead__calls__placed_at__lte=end,
        )
        .values("agent_id")
        .annotate(total=Count("lead_id", distinct=True))
        .values("total")[:1]
    )
    todays_total_ftd_sq = Subquery(
        Lead.objects.filter(
            assigned_to_id=OuterRef("pk"),
            ftd_date__date=today,
        )
        .values("assigned_to_id")
        .annotate(total=Count("id"))
        .values("total")[:1]
    )
    todays_total_ftd_amount_sq = Subquery(
        Lead.objects.filter(
            assigned_to_id=OuterRef("pk"),
            ftd_date__date=today,
        )
        .values("assigned_to_id")
        .annotate(total=Coalesce(Sum("ftd_amount"), Value(Decimal("0.00"))))
        .values("total")[:1]
    )
    ftd_from_todays_assigned_sq = Subquery(
        assignments_today.filter(
            is_active=True,
            lead__ftd_date__date=today,
        )
        .values("agent_id")
        .annotate(total=Count("lead_id", distinct=True))
        .values("total")[:1]
    )
    ftd_amount_from_todays_assigned_sq = Subquery(
        assignments_today.filter(
            is_active=True,
            lead__ftd_date__date=today,
        )
        .values("agent_id")
        .annotate(total=Coalesce(Sum("lead__ftd_amount"), Value(Decimal("0.00"))))
        .values("total")[:1]
    )
    ftd_daily_sq = FtdDailyIncentive.objects.filter(agent_id=OuterRef("pk"), incentive_date=today)
    incentive_sq = Subquery(ftd_daily_sq.values("incentive_amount")[:1])
    average_ftd_amount_sq = Subquery(ftd_daily_sq.values("average_ftd_amount")[:1])
    conversion_ratio_sq = Subquery(ftd_daily_sq.values("conversion_ratio")[:1])
    agent_color_status_sq = Subquery(ftd_daily_sq.values("agent_color_status")[:1])
    total_active_assignments_sq = Subquery(
        Lead.objects.filter(
            assigned_to_id=OuterRef("pk"),
        ).exclude(
            status=LeadStatus.FTD,
        )
        .values("assigned_to_id")
        .annotate(total=Count("id"))
        .values("total")[:1]
    )
    agent_source_sq = Subquery(
        Lead.objects.filter(
            assigned_to_id=OuterRef("pk"),
            source__isnull=False,
        )
        .order_by("-source__name")
        .values("source__name")[:1]
    )
    agent_language_sq = Subquery(
        AgentProfile.objects.filter(
            user_id=OuterRef("pk"),
        )
        .annotate(
            languages_list=StringAgg("languages__name", ", ", ordering="-languages__name", output_field=CharField()),
        )
        .values("languages_list")[:1]
    )

    base_queryset = visible_agents_queryset(request_user, include_inactive=include_inactive).annotate(
        agent_name=Coalesce(F("name"), F("email"), output_field=CharField()),
        team_name=Coalesce(F("agent_profile__team__name"), Value("-")),
        agent_grade=F("agent_profile__grade__code"),
        team_leader=Coalesce(team_leader_name_sq, Value("-")),
        logged_in_time=logged_in_time_sq,
        total_active_assignments=Coalesce(total_active_assignments_sq, 0),
        todays_lead_assigned=Coalesce(todays_lead_assigned_sq, 0),
        todays_lead_claimed=Coalesce(todays_lead_claimed_sq, 0),
        todays_created_leads=Coalesce(todays_created_leads_sq, 0),
        todays_follow_up=Coalesce(follow_up_sq, 0),
        total_calls=Coalesce(total_calls_sq, 0),
        answered_calls=Coalesce(answered_calls_sq, 0),
        missed_calls=Coalesce(missed_calls_sq, 0),
        talktime_sec=Coalesce(talktime_sec_sq, 0),
        outbound_total_calls=Coalesce(outbound_total_calls_sq, 0),
        outbound_answered_calls=Coalesce(outbound_answered_calls_sq, 0),
        outbound_missed_calls=Coalesce(outbound_missed_calls_sq, 0),
        outbound_talktime_sec=Coalesce(outbound_talktime_sec_sq, 0),
        inbound_total_calls=Coalesce(inbound_total_calls_sq, 0),
        inbound_answered_calls=Coalesce(inbound_answered_calls_sq, 0),
        inbound_missed_calls=Coalesce(inbound_missed_calls_sq, 0),
        inbound_talktime_sec=Coalesce(inbound_talktime_sec_sq, 0),
        todays_total_ftd=Coalesce(todays_total_ftd_sq, 0),
        todays_total_ftd_amount=Coalesce(
            todays_total_ftd_amount_sq,
            Value(Decimal("0.00")),
            output_field=DecimalField(max_digits=12, decimal_places=2),
        ),
        incentive=Coalesce(incentive_sq, Value(Decimal("0.00")), output_field=DecimalField(max_digits=12, decimal_places=2)),
        average_ftd_amount=Coalesce(average_ftd_amount_sq, Value(Decimal("0.00")), output_field=DecimalField(max_digits=12, decimal_places=2)),
        conversion_ratio=Coalesce(conversion_ratio_sq, Value(Decimal("0.00")), output_field=DecimalField(max_digits=7, decimal_places=2)),
        agent_color_status=Coalesce(agent_color_status_sq, Value("red"), output_field=CharField()),
        ftd_from_todays_assigned=Coalesce(ftd_from_todays_assigned_sq, 0),
        ftd_amount_from_todays_assigned=Coalesce(
            ftd_amount_from_todays_assigned_sq,
            Value(Decimal("0.00")),
            output_field=DecimalField(max_digits=12, decimal_places=2),
        ),
        latest_call_pk=latest_call_pk_sq,
        latest_call_id=latest_call_id_sq,
        latest_call_ended_at=latest_call_ended_at_sq,
        last_call_time=last_call_time_sq,
        source=Coalesce(agent_source_sq, Value("-")),
        language=Coalesce(agent_language_sq, Value("-")),
        latest_remark=F("agent_profile__daily_remarks"),
    )

    base_queryset = base_queryset.annotate(
        call_status=Case(
            models.When(
                Q(latest_call_pk__isnull=False) & Q(latest_call_ended_at__isnull=True),
                then=Value("On Call"),
            ),
            default=Value("Not on Call"),
            output_field=CharField(),
        ),
    )
    return base_queryset
