from django import template
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from apps.crm import fa as F
from apps.crm.icons import ICONS

register = template.Library()

register.filter("fa", F.fa)
register.filter("money", F.money)
register.filter("fanum", F.fa_num)
register.filter("words", F.words)
register.filter("mask", F.mask)
register.filter("fmob", F.fmob)
register.filter("jdm", lambda t: F.d_m(t) if t else "—")
register.filter("jdmy", lambda t: F.d_m_y(t) if t else "—")
register.filter("jfull", lambda t: F.full(t) if t else "—")
register.filter("jwd", lambda t: F.weekday(t) if t else "")
register.filter("hm", lambda t: F.hm(t) if t else "")
register.filter("rel", lambda t: F.rel(t) if t else "—")
register.filter("ago", lambda t: F.ago(t) if t else "—")


@register.filter
def pct(n):
    return F.fa(n) + "٪"


@register.simple_tag
def icon(name, size=18):
    d = ICONS.get(name, ICONS["spark"])
    return format_html(
        '<svg class="ic" width="{0}" height="{0}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="{1}"/></svg>',
        size, d,
    )


@register.simple_tag
def badge(label, tone):
    return format_html('<span class="badge t-{}"><i></i>{}</span>', tone, label)


@register.simple_tag(takes_context=True)
def qs(context, **kwargs):
    """Current querystring with some keys replaced (empty value removes)."""
    q = context["request"].GET.copy()
    for k, v in kwargs.items():
        if v in (None, ""):
            q.pop(k, None)
        else:
            q[k] = v
    s = q.urlencode()
    return mark_safe("?" + s if s else "?")


@register.filter
def get(d, k):
    try:
        return d.get(k)
    except AttributeError:
        return None


@register.filter
def upto(a, b):
    """{% for h in 6|upto:22 %} → 6..22 inclusive."""
    return range(int(a), int(b) + 1)


@register.filter
def two(n):
    return F.fa(f"{int(n):02d}")
