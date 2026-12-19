"""Realistic Tehran sample data (from the design's data layer): 1 agency,
5 members, 35 contacts, 25 property files, 12 demand files, 20 cases,
60 activities, 3 contracts, 15 leads.

    python manage.py seed_demo           # adds the demo agency if missing
    python manage.py seed_demo --reset   # wipes the demo agency and recreates it
"""
import datetime as dt

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Agency, Member, User
from apps.crm import locations
from apps.crm.fa import fa
from apps.crm.models import (AccessLog, Activity, Ad, Case, Contact, Contract, ContractShare, Demand, Lead, Notification,
                             Property, Prospect, VisitRequest)
from apps.crm.services.defaults import ensure_agency_defaults
from apps.crm.views.prospects import url_key

DEMO_REF = "demo-parseh"

MEMBERS = [("مهدی پارسا", "manager", "09121001120"), ("سینا مرادی", "agent", "09123334455"),
           ("هومن رحیمی", "agent", "09125556677"), ("نیلوفر کاظمی", "agent", "09127778899"),
           ("زهرا امیری", "secretary", "09129990011")]
FN = "علی محمد سارا مریم رضا نگار کیان فرشته احمد لیلا حسین پویا کامران الهام بهاره امیر نسرین شهرام مینا داوود ژیلا بابک آرش سمیرا فرهاد هانیه مسعود پریسا سعید طاها یاسمن جواد ترانه نادر شیرین".split()
LN = "رضایی احمدی کریمی صالحی قاسمی امینی رستمی مهدوی نوری شریفی جعفری نادری یزدانی حسینی موسوی تهرانی افشار کاظمی صادقی رحمانی فرهمند اکبری بهرامی سلطانی زارعی عباسی نیکو پاکزاد ملکی کرمانی وحیدی شفیعی دانشور میرزایی حیدری".split()
# region, deal, size, rooms, price|deposit, rent, status, ad, agent#, visibility, features, stale days, needs
P = [
    ("سعادت‌آباد", "sale", 120, 3, 14.2e9, 0, "active", "published", 1, "public", "آسانسور,پارکینگ,انباری", 0, 0),
    ("شهرک غرب", "sale", 125, 3, 13.6e9, 0, "reserved", "inactive", 2, "public", "آسانسور,پارکینگ", 3, 0),
    ("سعادت‌آباد", "sale", 150, 3, 0, 0, "inspection", "none", 1, "private", "آسانسور,پارکینگ", 0, 0),
    ("ونک", "rent", 90, 2, 2.4e9, 40e6, "active", "pending", 2, "public", "آسانسور,پارکینگ", 1, 1),
    ("نیاوران", "sale", 220, 4, 48e9, 0, "active", "rejected", 3, "public", "آسانسور,پارکینگ,انباری,بالکن", 42, 0),
    ("سعادت‌آباد", "sale", 130, 3, 16.5e9, 0, "active", "published", 2, "agency", "آسانسور,پارکینگ,بالکن", 2, 0),
    ("شهرک غرب", "sale", 105, 2, 11.8e9, 0, "active", "published", 3, "agency", "آسانسور,انباری", 5, 0),
    ("پونک", "sale", 95, 2, 8.9e9, 0, "active", "published", 1, "public", "آسانسور,پارکینگ", 8, 0),
    ("یوسف‌آباد", "sale", 90, 2, 10.4e9, 0, "pricing", "none", 3, "private", "آسانسور", 1, 0),
    ("الهیه", "rent", 160, 3, 8e9, 120e6, "active", "published", 2, "public", "آسانسور,پارکینگ,انباری", 4, 0),
    ("زعفرانیه", "sale", 180, 3, 38e9, 0, "active", "published", 3, "public", "آسانسور,پارکینگ,انباری,نوساز", 38, 0),
    ("میرداماد", "rent", 110, 2, 3.5e9, 55e6, "active", "published", 1, "agency", "آسانسور,پارکینگ", 6, 0),
    ("ونک", "sale", 140, 3, 19.5e9, 0, "active", "published", 2, "public", "آسانسور,پارکینگ,انباری", 31, 0),
    ("تهرانپارس", "sale", 85, 2, 6.2e9, 0, "received", "none", 1, "private", "پارکینگ", 0, 0),
    ("سعادت‌آباد", "rent", 100, 2, 3e9, 45e6, "active", "published", 1, "public", "آسانسور,پارکینگ,بالکن", 2, 0),
    ("شهرک غرب", "sale", 135, 3, 15.1e9, 0, "active", "published", 1, "agency", "آسانسور,پارکینگ,انباری,نوساز", 1, 0),
    ("سعادت‌آباد", "sale", 118, 3, 13.9e9, 0, "sold", "inactive", 1, "public", "آسانسور,پارکینگ", 12, 0),
    ("پونک", "rent", 75, 1, 1.2e9, 22e6, "active", "published", 3, "public", "آسانسور", 9, 0),
    ("نیاوران", "rent", 200, 4, 10e9, 150e6, "reserved", "inactive", 2, "public", "آسانسور,پارکینگ,انباری", 7, 0),
    ("یوسف‌آباد", "rent", 95, 2, 2.8e9, 48e6, "sold", "inactive", 3, "public", "آسانسور,پارکینگ", 20, 0),
    ("الهیه", "sale", 250, 4, 62e9, 0, "archived", "inactive", 2, "private", "آسانسور,پارکینگ,انباری,بالکن", 90, 0),
    ("ونک", "rent", 70, 1, 1.5e9, 30e6, "active", "published", 1, "public", "آسانسور", 3, 1),
    ("سعادت‌آباد", "sale", 160, 4, 18.8e9, 0, "active", "published", 2, "public", "آسانسور,پارکینگ,انباری", 4, 0),
    ("میرداماد", "sale", 115, 2, 14.6e9, 0, "sold", "inactive", 2, "public", "آسانسور,پارکینگ", 25, 0),
    ("شهرک غرب", "rent", 120, 3, 4e9, 70e6, "pricing", "none", 1, "agency", "آسانسور,پارکینگ,انباری", 0, 0),
]
STREETS = ["سرو غربی", "فلامک شمالی", "ملاصدرا", "خیابان ۲۱", "باهنر", "آفریقا", "علامه طباطبایی", "گاندی", "نارمک", "بهزاد"]
# contact#, agent#, deal, regions, bmin, bmax|depMax, rentMax, smin, smax, rooms, musts
D = [(0, 1, "sale", "سعادت‌آباد,شهرک غرب", 12e9, 15e9, 0, 100, 140, 2, "آسانسور,پارکینگ"),
     (1, 2, "sale", "سعادت‌آباد", 15e9, 17e9, 0, 120, 150, 3, "آسانسور,پارکینگ"),
     (2, 1, "sale", "سعادت‌آباد,پونک", 12e9, 14.5e9, 0, 100, 130, 2, "پارکینگ"),
     (3, 2, "sale", "شهرک غرب", 12e9, 14e9, 0, 110, 140, 3, "آسانسور"),
     (4, 1, "rent", "ونک,میرداماد", 0, 3e9, 50e6, 70, 110, 2, "آسانسور"),
     (6, 3, "sale", "نیاوران,زعفرانیه", 35e9, 50e9, 0, 170, 240, 3, "آسانسور,پارکینگ,انباری"),
     (7, 1, "sale", "پونک,سعادت‌آباد", 8e9, 10e9, 0, 80, 110, 2, "آسانسور"),
     (9, 2, "rent", "الهیه,زعفرانیه", 0, 9e9, 130e6, 140, 200, 3, "پارکینگ"),
     (10, 3, "rent", "پونک", 0, 1.5e9, 25e6, 60, 90, 1, ""),
     (11, 2, "sale", "ونک,میرداماد", 14e9, 20e9, 0, 110, 150, 2, "آسانسور,پارکینگ"),
     (12, 1, "sale", "سعادت‌آباد", 17e9, 20e9, 0, 140, 170, 3, "آسانسور,پارکینگ,انباری"),
     (13, 3, "rent", "یوسف‌آباد,ونک", 0, 3e9, 50e6, 85, 110, 2, "پارکینگ")]
SOURCES = ["vumelk", "divar", "walkin", "referral", "phone"]
# demand#, property#, stage, agent#, created days ago, close reason
C = [(0, 0, "visit", 1, 8), (1, 5, "negotiate", 2, 12), (2, 7, "follow", 1, 5), (3, 1, "negotiate", 2, 10), (4, 11, "new", 1, 1),
     (5, 10, "follow", 3, 6), (6, 7, "new", 1, 0), (7, 9, "visit", 2, 4), (8, 17, "follow", 3, 3), (9, 12, "new", 2, 2),
     (10, 22, "follow", 1, 7), (11, 19, "contract", 3, 30), (0, 16, "contract", 1, 25), (9, 23, "contract", 2, 28),
     (2, 0, "closed", 1, 20, "عدم توافق · اختلاف قیمت"), (3, 6, "closed", 2, 22, "منصرف شده · تغییر نیاز مشتری"),
     (6, 0, "closed", 1, 18, "ناموفق · وام بانکی مهیا نشد"), (1, 22, "follow", 2, 3), (0, 15, "new", 1, 1),
     (4, 21, "closed", 1, 15, "معامله از جای دیگر")]
A = [(0, "call", -3, 10, 30, "done", "تماس اول", "درباره قیمت سؤال کرد."), (0, "sms", -1, 14, 0, "done", "پیامک تأیید بازدید", "بازدید هماهنگ شد."),
     (0, "visit", 0, 16, 30, "planned", "بازدید حضوری", ""), (1, "negotiate", -1, 11, 0, "done", "جلسه مذاکره", "پیشنهاد ۱۵٫۸ میلیارد"),
     (1, "follow", 1, 12, 0, "planned", "پیگیری پاسخ مالک", ""), (2, "call", -2, 9, 0, "done", "تماس", "منتظر وام است."),
     (2, "follow", -1, 9, 30, "planned", "پیگیری مدارک وام", ""), (3, "visit", -4, 17, 0, "done", "بازدید حضوری", "پسندید."),
     (3, "negotiate", 0, 18, 0, "planned", "مذاکره نهایی", ""), (4, "call", 0, 17, 0, "planned", "تماس اول", ""),
     (5, "call", -2, 12, 0, "done", "تماس", "بودجه را بالا برد."), (5, "follow", 0, 11, 0, "planned", "ارسال عکس‌های جدید", ""),
     (7, "visit", 1, 16, 0, "planned", "بازدید حضوری", ""), (7, "call", -1, 10, 0, "done", "تماس", "هماهنگی کلید"),
     (8, "follow", 2, 10, 0, "planned", "پیگیری", ""), (9, "call", 0, 10, 0, "done", "تماس", "شماره را چک کرد"),
     (10, "call", -6, 13, 0, "done", "تماس", ""), (10, "follow", 0, 12, 30, "planned", "پیگیری تصمیم", ""),
     (11, "visit", -28, 16, 0, "done", "بازدید حضوری", ""), (12, "negotiate", -21, 11, 0, "done", "مذاکره", ""),
     (13, "negotiate", -23, 15, 0, "done", "مذاکره", ""), (14, "call", -19, 10, 0, "done", "تماس", "قیمت را نپذیرفت"),
     (17, "call", -2, 11, 0, "done", "تماس", ""), (17, "visit", 3, 11, 0, "planned", "بازدید حضوری", ""),
     (18, "call", 0, 9, 30, "planned", "تماس معرفی", ""), (0, "note", -3, 10, 45, "done", "یادداشت", "منتظر پاسخ مالک درباره تخفیف."),
     (2, "visit", 2, 17, 30, "planned", "بازدید حضوری", ""), (4, "sms", -1, 19, 0, "done", "پیامک معرفی", ""),
     (6, "call", 0, 15, 0, "planned", "تماس اول", ""), (5, "visit", 4, 10, 0, "planned", "بازدید حضوری", ""),
     (1, "call", -5, 10, 0, "done", "تماس", ""), (3, "call", -6, 10, 0, "done", "تماس", ""),
     (7, "note", -1, 10, 20, "done", "یادداشت", "کلید دست سرایدار"), (9, "follow", 3, 12, 0, "planned", "پیگیری", ""),
     (10, "note", -6, 13, 20, "done", "یادداشت", "دو گزینه دیگر هم دیده"), (12, "visit", -23, 16, 0, "done", "بازدید حضوری", ""),
     (13, "visit", -25, 17, 0, "done", "بازدید حضوری", ""), (15, "call", -21, 10, 0, "done", "تماس", ""),
     (16, "visit", -17, 16, 0, "done", "بازدید حضوری", "مشتری حاضر نشد"), (19, "call", -14, 10, 0, "done", "تماس", "")]
L = [("ناشناس", "09351118812", "vumelk", "کلیک تماس", 0, 42, None, ""), ("مریم صالحی", "09125550041", "vumelk", "درخواست بازدید", 5, 65, None, ""),
     ("رضا قاسمی", "09191230045", "divar", "", None, 180, 1, "دنبال اجاره ۲ خوابه در ونک، تا ۳ میلیارد ودیعه"),
     ("نگار امینی", "09124440018", "walkin", "", None, 1500, 3, "می‌خواهد واحد ۹۰ متری یوسف‌آباد را بفروشد"),
     ("کیان رستمی", "09381112233", "vumelk", "چت", 12, 1440, 2, "«قیمت قطعی است؟»"),
     ("فرشته مهدوی", "09128884407", "phone", "", None, 2900, 1, "فروش ۱۵۰ متر سعادت‌آباد"),
     ("بهزاد کیانی", "09126667788", "vumelk", "کلیک تماس", 15, 20, None, ""),
     ("سحر نیک‌پی", "09359990012", "divar", "", None, 95, None, "خرید تا ۹ میلیارد پونک"),
     ("آرمین فلاحی", "09124321234", "referral", "", None, 300, 2, "معرفی از آقای نوری"),
     ("مهتاب زند", "09391231231", "vumelk", "چت", 9, 50, None, "«پارکینگ دارد؟»"),
     ("پیام شهابی", "09129876543", "vumelk", "درخواست بازدید", 7, 600, 3, ""),
     ("ثمین راد", "09123456789", "phone", "", None, 4000, 1, "اجاره کوتاه‌مدت"),
     ("اسپم تبلیغاتی", "09000000000", "vumelk", "چت", 0, 800, None, "«وام ۹۰٪ با سود صفر»"),
     ("وحید مقدم", "09335554433", "walkin", "", None, 10, None, "می‌خواهد آپارتمانش را اجاره بدهد"),
     ("رویا بهمنی", "09127771100", "vumelk", "کلیک تماس", 21, 130, 1, "")]


class Command(BaseCommand):
    help = "Loads the demo agency «املاک پارسه» with realistic sample data."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true")
        parser.add_argument("--allow-live", action="store_true", help="test runs only")

    @transaction.atomic
    def handle(self, *args, reset=False, allow_live=False, **kw):
        # Demo members have made-up mobiles; with the real Vumelk sign-in a real
        # person holding one of those numbers would land in the demo agency.
        if settings.VUMELK["MODE"] == "live" and not allow_live:
            raise CommandError("seed_demo is for mock mode only (VUMELK_MODE=mock)")
        hoods = locations.load()
        old = Agency.objects.filter(vumelk_agency_id=DEMO_REF).first()
        if old and not reset:
            self.stdout.write("Demo agency exists (use --reset to recreate).")
            return
        if old:
            for m in (Prospect, VisitRequest, Ad, Activity, Contract, Case, Lead, Demand, Property, Contact, AccessLog,
                      Notification):
                m.objects.filter(agency=old).delete()
            old.delete()
        now = timezone.now()
        t0 = timezone.make_aware(dt.datetime.combine(timezone.localdate(), dt.time.min))

        def at(d, h=0, m=0):
            return t0 + dt.timedelta(days=d, hours=h, minutes=m)

        ag = Agency.objects.create(name="املاک پارسه", branch="شعبه سعادت‌آباد", vumelk_agency_id=DEMO_REF, vumelk_connected=True)
        st = ensure_agency_defaults(ag)
        st.onboarded = True
        st.save()
        st.regions.set([hoods[n] for n in locations.XY if n in hoods][:8])
        ag.activity_types.create(key="c1", label="جلسه با مالک")
        ag.activity_types.create(key="c2", label="ارسال مدارک")
        mem = []
        for name, role, mob in MEMBERS:
            u, _ = User.objects.get_or_create(mobile=mob, defaults={"username": f"vm{mob}", "display_name": name})
            u.display_name = name
            u.save()
            mem.append(Member.objects.create(agency=ag, user=u, name=name, role=role, mobile=mob))
        contacts = [Contact.objects.create(agency=ag, first=f, last=LN[i], mobile="09" + str(12 + i % 8) + str(1000000 + i * 37717)[-7:],
                                           created_at=at(-60 + i)) for i, f in enumerate(FN)]
        props = []
        for i, (rg, deal, size, rooms, p1, p2, status, ad, agi, vis, ft, stale, needs) in enumerate(P):
            nb = hoods[rg]
            upd = at(-stale, 10, i % 50)
            price = int(p1) if deal == "sale" and p1 else None
            p = Property.objects.create(
                agency=ag, ad_id=None if ad == "none" else str(1258 + i), deal=deal, neighborhood=nb, size=size, rooms=rooms,
                floor=fa(f"{2 + i % 5} از {4 + i % 4}"), year=1390 + (i * 3) % 14, features=ft.split(","),
                price=price, floor_price=round(price * 0.95 / 1e8) * int(1e8) if price else None,
                deposit=int(p1) if deal == "rent" else None, rent=int(p2) if deal == "rent" else None,
                owner=contacts[(i * 3) % 35], agent=mem[agi], status=status, ad_status=ad, visibility=vis,
                needs_completion=bool(needs), x=max(4, min(94, locations.XY.get(rg, (50, 50))[0] + (i * 7) % 11 - 5)),
                y=max(6, min(92, locations.XY.get(rg, (50, 50))[1] + (i * 5) % 9 - 4)),
                address=fa(f"{rg}، {STREETS[i % 10]}، پلاک {10 + i * 3}، واحد {1 + i % 8}"),
                views=0 if ad == "none" else 200 + (i * 397) % 1900, calls=0 if ad == "none" else 3 + (i * 7) % 25,
                synced_at=at(0, 8, (i * 7) % 60) if ad == "published" else None,
                reject_reason="عکس شامل شماره تماس است." if ad == "rejected" else "",
                ad_pending_since=now if ad == "pending" else None,
                created_at=at(-stale - 30), updated_at=upd,
            )
            p.title = p.build_title()
            p.save(update_fields=["title"])
            if price:
                p.price_history.create(value=round(price * 1.04 / 1e8) * int(1e8), by=mem[agi], at=at(-stale - 30))
                p.price_history.create(value=price, by=mem[agi], at=upd)
            p.log.create(by=mem[agi], text="فایل ثبت شد", at=at(-stale - 30))
            props.append(p)
        demands = []
        for i, (ci, agi, deal, rg, bmin, bmax, rmax, smin, smax, rooms, mu) in enumerate(D):
            d = Demand.objects.create(
                agency=ag, contact=contacts[ci], agent=mem[agi], deal=deal,
                budget_min=int(bmin) if deal == "sale" else None, budget_max=int(bmax) if deal == "sale" else None,
                deposit_max=int(bmax) if deal == "rent" else None, rent_max=int(rmax) if deal == "rent" else None,
                size_min=smin, size_max=smax, rooms_min=rooms, musts=mu.split(",") if mu else [], source=SOURCES[i % 5],
                created_at=at(-20 + i))
            nbs = [hoods[r] for r in rg.split(",")]
            d.neighborhoods.set(nbs)
            d.districts.set({n.district for n in nbs})
            d.city = nbs[0].district.city
            d.province = d.city.province
            d.save()
            demands.append(d)
        cases = []
        for row in C:
            di, pi, stage, agi, days = row[:5]
            cases.append(Case.objects.create(agency=ag, demand=demands[di], property=props[pi], agent=mem[agi], stage=stage,
                                             close_reason=row[5] if len(row) > 5 else "", created_at=at(-days, 10),
                                             closed_at=at(-days + 6, 15) if stage in ("closed", "contract") else None))
        dur = {"visit": 60, "negotiate": 60, "follow": 30}
        acts = []
        for ci, t, d, h, m, s, title, note in A:
            c = cases[ci]
            acts.append(Activity(agency=ag, case=c, agent=c.agent, type=t, at=at(d, h, m), duration=dur.get(t, 15), status=s, title=title, note=note))
        for pi, agi, d, h, m in [(2, 1, 0, 11, 0), (8, 3, 1, 10, 0), (13, 1, 2, 9, 30), (24, 1, 0, 13, 0)]:
            acts.append(Activity(agency=ag, property=props[pi], agent=mem[agi], type="inspection", at=at(d, h, m), duration=45,
                                 title=f"بازدید کارشناسی {fa(props[pi].code)}"))
        i = 0
        while len(acts) < 60:
            c = cases[i % 20]
            acts.append(Activity(agency=ag, case=c, agent=c.agent, type=["call", "note", "sms"][i % 3], at=at(-8 - i % 12, 10 + i % 7),
                                 duration=15, status="done", title=["تماس", "یادداشت", "پیامک"][i % 3]))
            i += 1
        Activity.objects.bulk_create(acts)
        for ci, t, code, d, amount, rent, comm, split in [
            (11, "rent", "KH-1405-55120", -24, 2.7e9, 46e6, 63.5e6, [(3, 100)]),
            (12, "sale", "1405-0612-77", -19, 13.8e9, None, 138e6, [(1, 60), (2, 40)]),
            (13, "sale", "1405-0605-31", -22, 14.4e9, None, 144e6, [(2, 100)]),
        ]:
            k = Contract.objects.create(agency=ag, case=cases[ci], type=t, system=Contract.SYSTEMS[t], tracking_code=code, date=at(d),
                                        amount=int(amount), rent=int(rent) if rent else None,
                                        commission_pct=st.comm_sale if t == "sale" else st.comm_rent, commission=int(comm))
            for agi, pc in split:
                ContractShare.objects.create(contract=k, member=mem[agi], percent=pc)
            cases[ci].demand.status = "done"
            cases[ci].demand.save(update_fields=["status"])
        for i, (name, mob, src, ch, pi, mins, agi, about) in enumerate(L):
            Lead.objects.create(agency=ag, name=name, mobile=mob, source=src, channel=ch, property=props[pi] if pi is not None else None,
                                about=about, at=now - dt.timedelta(minutes=mins), assignee=mem[agi] if agi is not None else None,
                                status="spam" if i == 12 else "open", answered=i in (8, 11))
        # Deal scopes and specialty neighborhoods drive the referral suggestions.
        for m, scope, regions in [(mem[1], "sale", ["سعادت‌آباد", "شهرک غرب", "پونک"]), (mem[2], "rent", ["ونک", "یوسف‌آباد"]),
                                  (mem[3], "both", ["نیاوران", "الهیه", "زعفرانیه"])]:
            m.deal_scope = scope
            m.save(update_fields=["deal_scope"])
            m.regions.set([hoods[r] for r in regions if r in hoods])
        # A long-standing client of سینا, kept as a personal file.
        personal = next((x for x in props if x.agent_id == mem[1].pk and x.ad_status == "none"
                         and x.status in Property.OPEN_STATUSES and not x.cases.exists()), None)
        if personal:
            owner = Contact.objects.create(agency=ag, first="کامبیز", last="فروتن", mobile="09121239876", personal_of=mem[1],
                                           created_at=at(-400))
            personal.visibility, personal.owner, personal.status = "personal", owner, "active"
            personal.save(update_fields=["visibility", "owner", "status"])
        for j, (src, url, mob, title, deal, rg, price, status, agi) in enumerate([
            ("divar", "https://divar.ir/v/wZx81kQa", "09351112233", "آپارتمان ۹۰ متری دو خواب، سعادت‌آباد", "sale", "سعادت‌آباد", "۱۰٫۵ میلیارد", "new", 1),
            ("divar", "https://divar.ir/v/AbT55pLq", "09192223344", "رهن و اجاره ۷۵ متر ونک", "rent", "ونک", "۱٫۵ میلیارد / ۲۵ میلیون", "callback", 2),
            ("sheypoor", "https://www.sheypoor.com/v/88213345", "", "۱۱۰ متر شهرک غرب، نوساز", "sale", "شهرک غرب", "۱۶ میلیارد", "interested", 1),
            ("divar", "https://divar.ir/v/QqR21mNs", "09123334400", "اجاره ۶۰ متر یوسف‌آباد", "rent", "یوسف‌آباد", "۹۰۰ میلیون / ۱۸ میلیون", "declined", 2),
        ]):
            Prospect.objects.create(agency=ag, agent=mem[agi], source=src, url=url, url_key=url_key(url),
                                    mobile=mob, title=title, deal=deal, neighborhood=hoods.get(rg), price_text=price, status=status,
                                    attempts=0 if status == "new" else 1, last_call_at=None if status == "new" else at(-1, 11),
                                    callback_at=at(1, 11) if status == "callback" else None, created_at=at(-2 - j, 9))
        # Ads on vumelk.ir: the files' own ads, three placed directly on the site, and visit requests.
        from apps.crm.services import ads as ad_service, visits
        for p in props:
            ad_service.mirror(p)
        site_ads = []
        for j, (rg, deal, size, rooms, price, dep, rent, agi, title) in enumerate([
            ("ونک", "sale", 96, 2, 11_500_000_000, None, None, 1, "آپارتمان ۹۶ متری ونک، نوساز"),
            ("سعادت‌آباد", "rent", 130, 3, None, 3_000_000_000, 55_000_000, 2, "اجاره ۱۳۰ متر سعادت‌آباد با پارکینگ"),
            ("پونک", "sale", 74, 2, 7_200_000_000, None, None, 1, "۷۴ متر پونک، طبقه سوم"),
        ]):
            site_ads.append(Ad.objects.create(
                agency=ag, vumelk_id=str(1900 + j), agent=mem[agi], status="published", title=title, deal=deal, size=size,
                rooms=rooms, price=price, deposit=dep, rent=rent, neighborhood=hoods[rg], place=rg, views=120 + j * 85,
                calls=4 + j, version=1, remote_updated_at=at(-j - 1, 12), data={
                    "id": 1900 + j, "title": title, "contractTypeId": 1 if deal == "rent" else 2, "estateTypeId": 1,
                    "usageTypeId": 1, "earthArea": size, "bedCount": rooms, "floor": 3, "createYear": 1399,
                    "totalPrice": price, "depositPrice": dep, "rentalPrice": rent, "facilities": ["آسانسور", "پارکینگ"],
                    "description": "بازسازی کامل، نورگیر، دسترسی عالی به مترو.", "status": "published", "version": 1}))
        published = [p for p in props if p.ad_status == "published"][:3]
        for k, (name, mob, ad_ref, d, h, m, status, desc) in enumerate([
            ("رضا کریمی", "09121112233", published[0].ad_id, 1, 10, 30, "new", "اگر امکان دارد با همسرم بیایم."),
            ("مینا صالحی", "09125554433", published[1].ad_id, 0, 17, 0, "confirmed", ""),
            ("کاوه نادری", "09351237788", site_ads[0].vumelk_id, 2, 11, 0, "new", "ساعت ۱۱ یا بعد از ظهر"),
            ("لیلا فرهادی", "09192224466", site_ads[1].vumelk_id, 3, 16, 30, "new", "برای اجاره دانشجویی"),
        ]):
            visits.upsert(ag, {"id": 500 + k, "adId": ad_ref, "applicant": {"name": name, "mobile": mob},
                               "visitAt": at(d, h, m).isoformat(), "description": desc, "status": status, "version": 1,
                               "createdAt": (now - dt.timedelta(hours=3 + k)).isoformat()})
        for i in range(12):
            c = contacts[(i * 5) % 35]
            AccessLog.objects.create(agency=ag, member=mem[3], action="reveal", target=c.name, reason="به‌روزرسانی فایل",
                                     at=now - dt.timedelta(hours=20) + dt.timedelta(minutes=i * 4))
        AccessLog.objects.create(agency=ag, member=mem[0], action="export", target="فایل‌های ملک · ۲۵ ردیف", reason="گزارش ماهانه",
                                 at=now - dt.timedelta(hours=26))
        for tone, text, url, mins, read in [("red", "پیگیری عقب‌افتاده: سارا کریمی", f"/cases/{cases[2].pk}/", 30, False),
                                            ("amber", "بازدید امروز ۱۶:۳۰ · علی رضایی", f"/cases/{cases[0].pk}/", 60, False),
                                            ("info", "سرنخ جدید از ویوملک · بهزاد کیانی", "/leads/", 20, False),
                                            ("green", "قرارداد K-2 ثبت شد", "/contracts/", 19 * 1440, True)]:
            Notification.objects.create(agency=ag, tone=tone, text=text, url=url, read=read, at=now - dt.timedelta(minutes=mins))
        self.stdout.write(self.style.SUCCESS(
            "Demo agency ready. Sign in (mock mode) with: " + ", ".join(f"{n} {m}" for n, _, m in MEMBERS)))
