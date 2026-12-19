"""Encryption for third-party credentials kept in the database.

Values are encrypted with Fernet (AES-128-CBC + HMAC) using CRM_SECRETS_KEY,
so a database dump or backup alone does not reveal them. The key lives only
in the environment. Several comma-separated keys are allowed for rotation:
new values use the first, old values still open with the others.
"""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings


class VaultError(Exception):
    pass


def _fernet():
    raw = [k.strip() for k in settings.SECRETS_KEY.split(",") if k.strip()]
    if not raw:
        if not settings.DEBUG:
            raise VaultError("CRM_SECRETS_KEY is not set")
        raw = [settings.SECRET_KEY]
    return MultiFernet([Fernet(base64.urlsafe_b64encode(hashlib.sha256(k.encode()).digest())) for k in raw])


def encrypt(value):
    return _fernet().encrypt(value.encode()).decode() if value else ""


def decrypt(token):
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as e:
        raise VaultError("stored credential cannot be opened with CRM_SECRETS_KEY") from e
