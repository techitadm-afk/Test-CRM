from datetime import datetime


def format_duration_hiding_leading_zeros(total_seconds: int | float | None) -> str:
    """Format total seconds into '0d 0h 0m 0s' suppressing units before the first non-zero unit.

    Examples:
        - 90065 -> '1d 1h 1m 5s'
        - 3605 -> '1h 0m 5s'  (0d hidden, 0m kept)
        - 245 -> '4m 5s'      (0d 0h hidden)
        - 30 -> '30s'         (0d 0h 0m hidden)
        - 0 -> '0s'
        - None -> '-'
    """
    if total_seconds is None:
        return "-"

    seconds = abs(int(total_seconds))
    days = seconds // 86400
    remainder = seconds % 86400
    hours = remainder // 3600
    remainder = remainder % 3600
    minutes = remainder // 60
    secs = remainder % 60

    if days > 0:
        return f"{days}d {hours}h {minutes}m {secs}s"
    elif hours > 0:
        return f"{hours}h {minutes}m {secs}s"
    elif minutes > 0:
        return f"{minutes}m {secs}s"
    else:
        return f"{secs}s"


def format_call_time_diff(assigned_at: datetime | None, first_call_at: datetime | None) -> str:
    """Compute and format the time difference between assignment date and 1st connected call time."""
    if not assigned_at or not first_call_at:
        return "-"
    diff_seconds = (first_call_at - assigned_at).total_seconds()
    return format_duration_hiding_leading_zeros(diff_seconds)
