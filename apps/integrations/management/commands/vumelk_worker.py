"""Sends queued CRM changes to vumelk.ir as soon as they are due.

Runs for good (the worker service in docker-compose.yml); `--once` sends what is due and
exits, for cron or a quick check. Several workers may run side by side: a job
is locked while one of them sends it.
"""
import signal
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from apps.integrations import outbox


class Command(BaseCommand):
    help = "Delivers queued changes to vumelk.ir with automatic retries"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="send what is due now and exit")
        parser.add_argument("--interval", type=float, default=1.0, help="seconds between looks at the queue")

    def handle(self, *args, **opts):
        if opts["once"]:
            self.stdout.write(f"sent {outbox.run_due(limit=500)}")
            return
        stop = []
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.append(1))
        self.stdout.write("vumelk_worker: started")
        while not stop:
            close_old_connections()
            try:
                busy = outbox.run_due()
            except Exception as e:   # database away for a moment: wait and go on
                self.stderr.write(f"vumelk_worker: {e}")
                busy = 0
            if not busy:
                time.sleep(opts["interval"])
        self.stdout.write("vumelk_worker: stopped")
