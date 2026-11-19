from django import template

register = template.Library()


@register.simple_tag
def lead_row_css_class(obj):
    """Return ' lead-most-recent-call' if this lead is the agent's most recent call, else empty string."""
    is_most_recent = getattr(obj, '_is_my_most_recent_call', False)
    if is_most_recent:
        return ' lead-most-recent-call'
    return ''