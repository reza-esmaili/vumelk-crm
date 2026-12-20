"""Sign-in with mobile and password, kept in the CRM (CRM_AUTH_MODE=local).

Used until the shared Vumelk sign-in is live. Agencies and their managers are
created with `manage.py crm_agency`; a manager gives each member a temporary
password from «تنظیمات › اعضا», and everyone picks their own on first sign-in.

Failed attempts are counted per mobile and per address in the cache; past the
limit the form pauses for CRM_LOCAL_LOCK seconds. The answer never tells
whether a mobile number is registered.
"""
import secrets

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.sessions.models import Session
from django.core.cache import cache

from apps.accounts.models import DeviceSession, Member, User
from apps.crm.fa import to_en

# compared against when the mobile is unknown, so both answers take as long
_DUMMY = make_password("x" * 24)
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def normalize(mobile):
    m = "".join(ch for ch in to_en(mobile or "") if ch.isdigit())
    if m.startswith("98") and len(m) == 12:
        m = "0" + m[2:]
    return m


def _keys(mobile, ip):
    return f"localauth:m:{mobile}", f"localauth:ip:{ip}"


def locked_for(mobile, ip):
    """Seconds left of the pause, or 0."""
    km, ki = _keys(mobile, ip)
    if (cache.get(km) or 0) >= settings.LOCAL_SIGN_IN_TRIES or (cache.get(ki) or 0) >= settings.LOCAL_SIGN_IN_IP_TRIES:
        return settings.LOCAL_SIGN_IN_LOCK
    return 0


def _failed(mobile, ip):
    for k in _keys(mobile, ip):
        cache.add(k, 0, settings.LOCAL_SIGN_IN_LOCK)
        try:
            cache.incr(k)
        except ValueError:
            cache.set(k, 1, settings.LOCAL_SIGN_IN_LOCK)


def check(mobile, password, ip):
    """Returns (user, error). error is a message for the form."""
    mobile = normalize(mobile)
    if locked_for(mobile, ip):
        return None, f"تلاش‌های ناموفق زیاد بود؛ {settings.LOCAL_SIGN_IN_LOCK // 60} دقیقه دیگر دوباره امتحان کنید."
    user = User.objects.filter(mobile=mobile, is_active=True).first() if len(mobile) == 11 else None
    if user and user.has_usable_password():
        ok = user.check_password(password)
    else:
        check_password(password, _DUMMY)
        ok = False
    if not ok or not Member.objects.filter(user=user, active=True).exists():
        _failed(mobile, ip)
        return None, "شماره موبایل یا رمز عبور درست نیست."
    cache.delete(_keys(mobile, ip)[0])
    return user, ""


def temporary_password():
    return "".join(secrets.choice(ALPHABET) for _ in range(10))


def user_for(member):
    """The member's login, created on first need (members added in the CRM have none yet)."""
    if member.user_id:
        return member.user
    user = User.objects.filter(mobile=member.mobile).first() or \
        User.objects.create(username=f"vm{member.mobile}", mobile=member.mobile, display_name=member.name)
    member.user = user
    member.pending = False
    member.save(update_fields=["user", "pending"])
    return user


def issue_temporary(member):
    """Gives the member a new temporary password, signs them out everywhere and returns it."""
    user = user_for(member)
    temp = temporary_password()
    user.set_password(temp)
    user.must_change_password = True
    user.save(update_fields=["password", "must_change_password"])
    sign_out_everywhere(user)
    return temp


def sign_out_everywhere(user, keep=""):
    rows = DeviceSession.objects.filter(user=user).exclude(session_key=keep)
    Session.objects.filter(session_key__in=list(rows.values_list("session_key", flat=True))).delete()
    rows.delete()
