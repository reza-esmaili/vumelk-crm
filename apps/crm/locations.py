"""Sample location tree (province → city → district → neighborhood), neighborhood
adjacency and schematic map positions, from the design's data layer.
Replace with the real Vumelk location list via `manage.py load_locations`."""
from apps.crm.models import City, District, Neighborhood, Province

LOC = [
    ("تهران", [
        ("تهران", [
            ("منطقه ۱", ["نیاوران", "زعفرانیه", "الهیه", "تجریش", "فرمانیه"]),
            ("منطقه ۲", ["سعادت‌آباد", "شهرک غرب", "گیشا", "مرزداران"]),
            ("منطقه ۳", ["ونک", "میرداماد", "داوودیه", "زرگنده"]),
            ("منطقه ۴", ["پاسداران", "حکیمیه", "مجیدیه"]),
            ("منطقه ۵", ["پونک", "جنت‌آباد", "شهران"]),
            ("منطقه ۶", ["یوسف‌آباد", "امیرآباد", "فاطمی"]),
            ("منطقه ۸", ["تهرانپارس", "نارمک"]),
        ]),
        ("لواسان", [("لواسان", ["لواسان بزرگ", "گلندوک", "ناران"])]),
    ]),
    ("البرز", [("کرج", [("منطقه ۱ کرج", ["عظیمیه", "باغستان"]), ("منطقه ۴ کرج", ["گوهردشت", "رجایی‌شهر"]),
                        ("منطقه ۶ کرج", ["مهرشهر"])])]),
    ("اصفهان", [("اصفهان", [("منطقه ۱ اصفهان", ["چهارباغ", "جلفا"]), ("منطقه ۶ اصفهان", ["مرداویج", "آپادانا"])])]),
]

NEAR = {
    "سعادت‌آباد": ["شهرک غرب", "پونک"], "شهرک غرب": ["سعادت‌آباد", "پونک"], "ونک": ["میرداماد", "یوسف‌آباد"],
    "میرداماد": ["ونک", "الهیه"], "یوسف‌آباد": ["ونک"], "نیاوران": ["زعفرانیه", "الهیه"],
    "زعفرانیه": ["نیاوران", "الهیه"], "الهیه": ["زعفرانیه", "نیاوران", "میرداماد"], "پونک": ["سعادت‌آباد", "شهرک غرب"],
}

XY = {"سعادت‌آباد": (28, 38), "شهرک غرب": (18, 48), "ونک": (55, 45), "یوسف‌آباد": (52, 62), "نیاوران": (72, 14),
      "زعفرانیه": (60, 16), "الهیه": (64, 28), "پونک": (22, 24), "تهرانپارس": (88, 52), "میرداماد": (62, 40)}


def load(tree=LOC):
    by_name = {}
    for i, (pname, cities) in enumerate(tree):
        prov, _ = Province.objects.get_or_create(name=pname)
        for cname, dists in cities:
            city, _ = City.objects.get_or_create(province=prov, name=cname)
            for dname, hoods in dists:
                dist, _ = District.objects.get_or_create(city=city, name=dname, defaults={"verified": True})
                for h in hoods:
                    nb, _ = Neighborhood.objects.get_or_create(district=dist, name=h, defaults={"verified": True})
                    by_name[h] = nb
    for a, bs in NEAR.items():
        if a in by_name:
            by_name[a].adjacent.add(*[by_name[b] for b in bs if b in by_name])
    return by_name
