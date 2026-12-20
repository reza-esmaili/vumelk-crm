"""Agencies and their managers for the CRM's own sign-in (CRM_AUTH_MODE=local).

    python manage.py crm_agency --name "املاک نمونه" --manager "نام مدیر" --mobile 09120000000 [--branch "شعبه"]
    python manage.py crm_agency --reset 09120000000

The first form creates the agency and its manager; the second gives an existing
member a new temporary password. The temporary password is printed once; the
person must choose their own at first sign-in. The manager then adds the
consultants and secretaries from «تنظیمات › اعضا».
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts import local_auth
from apps.accounts.models import Agency, Member


class Command(BaseCommand):
    help = "Creates an agency with its manager, or resets a member's password, for the CRM's own sign-in"

    def add_arguments(self, parser):
        parser.add_argument("--name", help="agency name")
        parser.add_argument("--branch", default="")
        parser.add_argument("--manager", help="manager's full name")
        parser.add_argument("--mobile", help="manager's mobile, 09xxxxxxxxx")
        parser.add_argument("--reset", metavar="MOBILE", help="new temporary password for this member")

    def handle(self, *args, name=None, branch="", manager=None, mobile=None, reset=None, **kw):
        if reset:
            mob = local_auth.normalize(reset)
            member = Member.objects.filter(mobile=mob, active=True).select_related("agency").first()
            if not member:
                raise CommandError("no active member with this mobile")
            temp = local_auth.issue_temporary(member)
            self.stdout.write(f"{member.name} ({member.agency.name}) temporary password: {temp}")
            return
        mob = local_auth.normalize(mobile)
        if not (name and manager and len(mob) == 11 and mob.startswith("09")):
            raise CommandError("--name, --manager and a valid --mobile are required")
        if Member.objects.filter(mobile=mob, active=True).exists():
            raise CommandError("this mobile is already a member of an agency; use --reset")
        from apps.crm.services.defaults import ensure_agency_defaults
        with transaction.atomic():
            agency = Agency.objects.create(name=name.strip(), branch=branch.strip())
            member = Member.objects.create(agency=agency, name=manager.strip(), mobile=mob, role=Member.MANAGER)
            ensure_agency_defaults(agency)
            temp = local_auth.issue_temporary(member)
        self.stdout.write(f"agency «{agency.name}» created; manager {member.name} {mob}")
        self.stdout.write(f"temporary password: {temp}")
