"""Small helpers for the UI component templates (templates/components)."""
from django import template

register = template.Library()


@register.filter
def split(value, sep=","):
    """'a|b|c'|split:'|' → ['a', 'b', 'c'] — lets a template pass a short list to a component."""
    return [part.strip() for part in str(value).split(sep)]


@register.filter
def zip_with(first, second):
    """Pair two lists for one loop: {% for a, b in xs|zip_with:ys %}."""
    return zip(first or [], second or [])


@register.filter
def eq(value, other):
    """value|eq:other → True when both read the same, e.g. active=tab|eq:k.key in a component include."""
    return str(value) == str(other)
