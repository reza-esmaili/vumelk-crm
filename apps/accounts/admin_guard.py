"""Sign-in to /admin/ is by password, so wrong passwords are counted:
ten for one username or thirty from one address in 15 minutes close the
form for the rest of that window. The counters live in the shared cache."""
from django.core.cache import cache
from django.http import HttpResponse

from apps.accounts.netinfo import client_ip

WINDOW = 15 * 60
PER_USER = 10
PER_IP = 30


def _keys(request):
    user = (request.POST.get("username") or "").strip().lower()[:150]
    return f"adminlogin:u:{user}", f"adminlogin:ip:{client_ip(request)}"


def _blocked(request):
    u, ip = _keys(request)
    return (cache.get(u) or 0) >= PER_USER or (cache.get(ip) or 0) >= PER_IP


def _count(key):
    cache.add(key, 0, WINDOW)
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, WINDOW)


def guard(login_view):
    def login(request, extra_context=None):
        if request.method == "POST":
            if _blocked(request):
                return HttpResponse("تعداد تلاش‌های ناموفق زیاد بود. ۱۵ دقیقه دیگر دوباره امتحان کنید.",
                                    status=429, content_type="text/plain; charset=utf-8")
            resp = login_view(request, extra_context)
            u, ip = _keys(request)
            if resp.status_code == 200:      # the form came back: wrong username or password
                _count(u)
                _count(ip)
            elif resp.status_code == 302:
                cache.delete(u)
            return resp
        return login_view(request, extra_context)
    return login
