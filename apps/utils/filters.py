from django.db.models import Q


def parse_multi_values(params, field):
    """Parse all values for a field from request params.

    Handles both single-value (?field=v1) and multi-value (?field=v1&field=v2) formats.
    Works with both Django QueryDict and plain dict (for dashboard widget compatibility).
    Returns a list of values, or empty list if the field is not present.
    """
    # Handle QueryDict (Django request.GET) which has getlist()
    if hasattr(params, 'getlist'):
        return params.getlist(field)
    # Handle plain dict (e.g., from dashboard widget filters)
    if isinstance(params, dict):
        value = params.get(field)
        if value is None:
            return []
        if isinstance(value, list):
            return value
        return [value]
    return []


def apply_multi_value_filter(queryset, orm_field, values, op="or"):
    """Apply multi-value filter with AND/OR logic.

    Args:
        queryset: Django QuerySet to filter
        orm_field: The ORM field name to filter on (e.g., 'status', 'source')
        values: List of values to filter by
        op: 'or' for OR logic (default), 'and' for AND logic

    Returns:
        Filtered QuerySet

    Examples:
        # OR: status in ('New', 'Pending')
        apply_multi_value_filter(qs, 'status', ['New', 'Pending'], 'or')

        # AND: status is both 'New' AND 'Pending' (unusual but supported)
        apply_multi_value_filter(qs, 'status', ['New', 'Pending'], 'and')
    """
    if not values:
        return queryset

    if op == "or":
        # Use __in for OR logic (returns union of matching records)
        return queryset.filter(**{f"{orm_field}__in": values})

    # op == "and": chain filters for AND logic (returns intersection)
    q = Q()
    for v in values:
        q &= Q(**{orm_field: v})
    return queryset.filter(q)


def get_filter_op(params, field, default="or"):
    """Get the AND/OR operator preference for a multi-value filter.

    Looks for {field}_op param in the request (e.g., 'status_op=and').
    Defaults to 'or' for OR logic between multiple values.
    """
    return params.get(f"{field}_op", default)
