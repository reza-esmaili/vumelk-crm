"""SMS gateways. Pick one with SMS_BACKEND (console | kavenegar)."""
import logging

import requests
from django.conf import settings

log = logging.getLogger("apps.sms")


class ConsoleGateway:
    """Development gateway: writes messages to the log instead of sending."""

    def send(self, to, body):
        log.info("SMS → %s: %s", to, body)
        return True, ""

    def send_otp(self, to, code):
        return self.send(to, f"کد ورود CRM ویوملک: {code}")


class KavenegarGateway:
    BASE = "https://api.kavenegar.com/v1/{key}/{path}"

    def __init__(self, conf):
        self.key, self.sender, self.otp_template = conf["API_KEY"], conf["SENDER"], conf["OTP_TEMPLATE"]

    def _post(self, path, data):
        try:
            r = requests.post(self.BASE.format(key=self.key, path=path), data=data, timeout=10)
            js = r.json()
            ok = r.ok and js.get("return", {}).get("status") == 200
            entries = js.get("entries") or [{}]
            return ok, str(entries[0].get("messageid", ""))
        except (requests.RequestException, ValueError) as e:
            log.warning("Kavenegar error: %s", e)
            return False, ""

    def send(self, to, body):
        return self._post("sms/send.json", {"receptor": to, "message": body, "sender": self.sender})

    def send_otp(self, to, code):
        if self.otp_template:
            return self._post("verify/lookup.json", {"receptor": to, "token": code, "template": self.otp_template})
        return self.send(to, f"کد ورود CRM ویوملک: {code}")


def gateway():
    conf = settings.SMS
    if conf["BACKEND"] == "kavenegar":
        return KavenegarGateway(conf)
    return ConsoleGateway()
