"""The client's address as the outermost proxy saw it.

Requests arrive through one or more reverse proxies (nginx in front of the
site, and possibly the edge server in front of that). Each proxy appends the
address it received the request from to X-Forwarded-For, so the entry
PROXY_HOPS places from the end is the one the outermost proxy added; earlier
entries come from the client and are not trusted. The header is read only
when the request itself comes from a loopback or private address, i.e. from
our own proxy. Without a proxy (development) REMOTE_ADDR is the client.
"""
import ipaddress

from django.conf import settings


def _internal(addr):
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private


def client_ip(request):
    remote = request.META.get("REMOTE_ADDR", "")
    if _internal(remote):
        forwarded = [p.strip() for p in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if p.strip()]
        hops = max(1, getattr(settings, "PROXY_HOPS", 1))
        if forwarded:
            return forwarded[-min(hops, len(forwarded))][:45]
    return remote[:45]
