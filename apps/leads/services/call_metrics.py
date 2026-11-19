"""
Shared call metrics logic for LeadCall.

Defines answered/missed/total/talktime using the same definition as Live Reports:
- Answered: call_connected=True AND outbound_sec > 0
- Missed: call_connected=True AND outbound_sec = 0
- Total: call_connected=True (only connected calls)
- Talktime: AVG(outbound_sec) where call_connected=True AND outbound_sec > 0
"""

from django.db.models import Avg, Count, Q


def call_metrics_annotation():
    """
    Returns dict of Q-based annotation expressions for use in group-by queries.

    Use with .annotate(**call_metrics_annotation()) for daily/cumulative aggregation.

    Note: caller provides date filters on the base queryset.

    Usage:
        daily_qs = (
            calls.annotate(call_date=TruncDate("placed_at"))
            .values("agent_id", "call_date")
            .annotate(
                **call_metrics_annotation(),
            )
            .filter(answered_calls__gt=0)
        )
    """
    from django.db.models import Case, When, F

    connected_filter = Q(call_connected=True)
    answered_filter = connected_filter & (
        Q(is_outgoing=True, outbound_sec__gt=0) | Q(is_outgoing=False, inbound_sec__gt=0)
    )
    missed_filter = connected_filter & (
        Q(is_outgoing=True, outbound_sec=0) | Q(is_outgoing=False, inbound_sec=0)
    )
    talktime_filter = answered_filter

    talktime_expr = Case(
        When(is_outgoing=True, then=F("outbound_sec")),
        default=F("inbound_sec")
    )

    return {
        "total_calls": Count("id", filter=connected_filter),
        "answered_calls": Count("id", filter=answered_filter),
        "missed_calls": Count("id", filter=missed_filter),
        "talktime": Avg(talktime_expr, filter=talktime_filter),
    }