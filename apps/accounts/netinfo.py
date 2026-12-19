"""The client's address as nginx saw it.

Behind the proxy REMOTE_ADDR is always 127.0.0.1; nginx appends the real
address to X-Forwarded-For ($proxy_add_x_forwarded_for), so the last entry is
the one nginx itself added. Earlier entries come from the client and are not
trusted. Without the proxy (development) REMOTE_ADDR is the client.
"""
TRUSTED_PROXIES = {"127.0.0.1", "::1"}


def client_ip(request):
    remote = request.META.get("REMOTE_ADDR", "")
    if remote in TRUSTED_PROXIES:
        forwarded = [p.strip() for p in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if p.strip()]
        if forwarded:
            return forwarded[-1][:45]
    return remote[:45]
