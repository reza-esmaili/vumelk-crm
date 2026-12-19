"""Container health check: the site answers for the host name nginx sends."""
import os
import sys
import urllib.request

host = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost").split(",")[0].strip()
req = urllib.request.Request("http://127.0.0.1:8001/manifest.webmanifest",
                             headers={"Host": host, "X-Forwarded-Proto": "https"})
try:
    sys.exit(0 if urllib.request.urlopen(req, timeout=5).status == 200 else 1)
except Exception:
    sys.exit(1)
