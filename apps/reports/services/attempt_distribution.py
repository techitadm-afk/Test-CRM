from __future__ import annotations

from datetime import datetime, time

from django.contrib.auth import get_user_model
from django.db.models import CharField, Count, IntegerField, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.leads.models import LeadAssignment
from apps.leads.models import LeadCall
from .agent_summary import utc_today_bounds, visible_agents_queryset

User = get_user_model()


def _bucket_count_subquery(start, end, attempts_filter: Q):
    today_end = timezone.make_aware(datetime.combine(timezone.localdate(), time.max))
    calls_per_assignment = (
        LeadCall.objects.filter(
            lead_id=OuterRef("lead_id"),
            agent_id=OuterRef("agent_id"),
            call_connected=True,
            placed_at__lte=today_end,
        )
        .values("lead_id")
        .annotate(total=Count("id"))
        .values("total")[:1]
    )

    per_lead = (
        LeadAssignment.objects.filter(
            agent_id=OuterRef("pk"),
            assigned_at__gte=start,
            assigned_at__lte=end,
        )
        .values("agent_id", "lead_id")
        .annotate(attempts=Coalesce(Subquery(calls_per_assignment, output_field=IntegerField()), Value(0)))
        .filter(attempts_filter)
        .values("agent_id")
        .annotate(total=Count("lead_id", distinct=True))
        .values("total")[:1]
    )
    return Coalesce(Subquery(per_lead, output_field=IntegerField()), Value(0), output_field=IntegerField())


def report_queryset(request_user, start_dt=None, end_dt=None, include_inactive: bool = True):
    if start_dt is None or end_dt is None:
        start, end, _today = utc_today_bounds()
        start_dt = start_dt or start
        end_dt = end_dt or end

    today_end = timezone.make_aware(datetime.combine(timezone.localdate(), time.max))

    leader_name_sq = Subquery(
        User.objects.filter(led_teams__id=OuterRef("agent_profile__team_id")).order_by("id").values("name")[:1],
        output_field=CharField(),
    )

    # lead_claimed: assigned in window AND has at least one connected call in same window
    claimed_calls_in_window = (
        LeadCall.objects.filter(
            lead_id=OuterRef("lead_id"),
            agent_id=OuterRef("agent_id"),
            call_connected=True,
            placed_at__gte=start_dt,
            placed_at__lte=end_dt,
        )
        .values("lead_id")
        .annotate(total=Count("id"))
        .values("total")[:1]
    )
    claimed_leads_subq = (
        LeadAssignment.objects.filter(
            agent_id=OuterRef("pk"),
            assigned_at__gte=start_dt,
            assigned_at__lte=end_dt,
        )
        .exclude(deactivation_reason="language_mismatch")
        .values("agent_id", "lead_id")
        .annotate(claimed=Coalesce(Subquery(claimed_calls_in_window, output_field=IntegerField()), Value(0)))
        .filter(claimed__gte=1)
        .values("agent_id")
        .annotate(total=Count("lead_id", distinct=True))
        .values("total")[:1]
    )

    return visible_agents_queryset(request_user, include_inactive=include_inactive).annotate(
        agent_name=Coalesce("name", "email", output_field=CharField()),
        team_name=Coalesce("agent_profile__team__name", Value("-")),
        agent_grade=Coalesce("agent_profile__grade__code", Value("-")),
        team_leader=Coalesce(leader_name_sq, Value("-")),
        lead_claimed=Coalesce(Subquery(claimed_leads_subq, output_field=IntegerField()), Value(0), output_field=IntegerField()),
        one_attempt=_bucket_count_subquery(start_dt, end_dt, Q(attempts=1)),
        two_attempt=_bucket_count_subquery(start_dt, end_dt, Q(attempts=2)),
        three_attempt=_bucket_count_subquery(start_dt, end_dt, Q(attempts=3)),
        four_attempt=_bucket_count_subquery(start_dt, end_dt, Q(attempts=4)),
        five_plus_attempt=_bucket_count_subquery(start_dt, end_dt, Q(attempts__gte=5)),
    ).order_by("agent_name", "id")