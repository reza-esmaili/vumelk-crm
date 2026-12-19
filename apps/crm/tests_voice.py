"""«ثبت با ویس»: spoken numbers, reading a transcript into form values, and the voice endpoints."""
import json
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings

from apps.crm.models import Neighborhood
from apps.crm.services import voice
from apps.crm.services.spoken import extract_numbers, normalize
from apps.crm.tests import AGENT, CRMTestCase, login

STT_ON = {**settings.STT, "URL": "http://stt.test", "TOKEN": "t"}


class SpokenNumberTests(SimpleTestCase):
    def test_words_digits_and_shorthand(self):
        cases = {
            "دو میلیارد و سیصد میلیون": [2_300_000_000],
            "دو میلیارد و سیصد": [2_300_000_000],          # realtor shorthand
            "۲ میلیارد و ۳۰۰ میلیون": [2_300_000_000],
            "ودیعه چهار صد میلیون": [400_000_000],
            "دو و نیم میلیارد": [2_500_000_000],
            "صد و بیست متر طبقه سوم از پنج": [120, 3, 5],
            "هجده میلیون دو خواب": [18_000_000, 2],
            "کف قیمتش شش میلیارده": [6_000_000_000],
            "1,200,000 تومان": [1_200_000],
            "دوتا نیمکت": [2],
        }
        for text, want in cases.items():
            self.assertEqual(extract_numbers(text), want, text)

    def test_everyday_words_are_not_numbers(self):
        self.assertEqual(extract_numbers("نه نمیدونم یه خونه داریم"), [])
        self.assertEqual(extract_numbers("پنج‌شنبه صد در صد میام"), [])

    def test_spelling_does_not_count_as_an_error(self):
        self.assertEqual(normalize("خانه‌ها و نمی‌دونم ۱۲۰ متر"), normalize("خانه ها و نمیدونم صد و بیست متر"))


class ReadTranscriptTests(SimpleTestCase):
    def read(self, text, form=None):
        with mock.patch.object(voice, "_place"):  # no database here
            return voice.read(text, None, form).values()

    def test_sale_apartment(self):
        v = self.read("یه آپارتمان فروشی دارم صد و بیست متر سه خوابه طبقه سوم از پنج طبقه سال ساخت نود و هشت "
                      "قیمتش هشت میلیارد و پونصد میلیون کف قیمت هشت میلیارد")
        self.assertEqual((v["deal"], v["etype"], v["utype"]), ("sale", 1, 1))
        self.assertEqual((v["size"], v["rooms"], v["floor"], v["year"]), (120, 3, "3 از 5", 1398))
        self.assertEqual((v["price"], v["floor_price"]), (8_500_000_000, 8_000_000_000))

    def test_rent(self):
        v = self.read("رهن و اجاره واحد دو خوابه هفتاد و پنج متری ودیعه چهار صد میلیون اجاره ماهی بیست و پنج میلیون")
        self.assertEqual(v["deal"], "rent")
        self.assertEqual((v["deposit"], v["rent"], v["size"], v["rooms"]), (400_000_000, 25_000_000, 75, 2))
        self.assertNotIn("price", v)

    def test_full_deposit_and_no_deposit(self):
        v = self.read("رهن کامل یک میلیارد و هشتصد واحد هشتاد و پنج متری")
        self.assertEqual((v["deposit"], v["rent"]), (1_800_000_000, 0))
        v = self.read("اجاره کامل بدون ودیعه ماهی چهل میلیون")
        self.assertEqual((v["deposit"], v["rent"]), (0, 40_000_000))

    def test_scale_left_out_is_inferred_and_flagged(self):
        with mock.patch.object(voice, "_place"):
            r = voice.read("کف قیمتش شش میلیارده ولی تو آگهی بزنیم شش و نیم")
        self.assertEqual(r.found["price"].value, 6_500_000_000)
        self.assertTrue(r.found["price"].warn)
        self.assertEqual(r.found["floor_price"].value, 6_000_000_000)

    def test_owner_phone_and_name_stay_private(self):
        r = None
        with mock.patch.object(voice, "_place"):
            r = voice.read("شماره مالک صفر نهصد و دوازده سیصد و چهل و پنج شصت و هفت هشتاد و نه آقای رضایی "
                           "آپارتمان صد متر")
        self.assertEqual(r.found["omob"].value, "09123456789")
        self.assertEqual(r.found["oname"].value, "آقای رضایی")
        self.assertNotIn("۰۹۱۲", r.found["desc"].value)
        self.assertNotIn("رضایی", r.found["desc"].value)
        self.assertTrue(all(row["private"] for row in r.rows() if row["key"] in ("omob", "oname", "note")))

    def test_features_with_negation(self):
        v = self.read("واحد طبقه همکف پارکینگ و انباری داره آسانسور نداره")
        self.assertEqual(v["feats"], ["پارکینگ", "انباری"])
        self.assertEqual(v["feats_off"], ["آسانسور"])
        self.assertEqual(v["floor"], "همکف")

    def test_land_and_built_area(self):
        self.assertEqual(self.read("ویلا سیصد متر زیربنا پونصد متر زمین قیمت چهل میلیارد")["size"], 300)
        v = self.read("خونه کلنگی دویست متر زمین هشتاد متر بنا قیمت دوازده میلیارد")
        self.assertEqual((v["etype"], v["size"]), (5, 200))

    def test_price_per_meter(self):
        v = self.read("زمین دویست و چهل متر متری صد و هشتاد میلیون")
        self.assertEqual(v["price"], 240 * 180_000_000)

    def test_later_mention_corrects(self):
        v = self.read("قیمت هفت میلیارد متراژ صد متر قیمت رو بکن هفت میلیارد و هشتصد")
        self.assertEqual(v["price"], 7_800_000_000)

    def test_suspicious_price_is_flagged(self):
        with mock.patch.object(voice, "_place"):
            r = voice.read("آپارتمان صد متر قیمت هشتاد میلیون")
        self.assertIn("صفرها", r.found["price"].warn)

    def test_description_kept_when_form_has_one(self):
        v = self.read("آپارتمان صد متر", form={"desc": "نوشته‌ی مشاور"})
        self.assertNotIn("desc", v)

    def test_apply_merges_into_form(self):
        d = {"owner_mode": "pick", "owner": "", "feats": ["آسانسور", "بالکن"], "note": "قبلی"}
        voice.apply(d, {"size": 120, "feats": ["پارکینگ"], "feats_off": ["آسانسور"], "omob": "09123456789",
                        "hood": {"prov": 1, "city": 2, "dist": "", "hood": 3}, "note": "متن ویس: …", "swap": True})
        self.assertEqual(d["size"], "120")
        self.assertEqual(d["feats"], ["بالکن", "پارکینگ"])
        self.assertEqual((d["owner_mode"], d["omob"]), ("new", "09123456789"))
        self.assertEqual((d["city"], d["hood"]), ("2", "3"))
        self.assertTrue(d["note"].startswith("قبلی") and d["swap"])


class VoiceViewTests(CRMTestCase):
    def setUp(self):
        cache.clear()
        voice._HOODS["index"] = None

    @override_settings(STT=STT_ON)
    def test_form_shows_voice_card_only_when_configured(self):
        c = login(AGENT)
        self.assertContains(c.get("/files/new/"), "ثبت سریع با ویس")
        with override_settings(STT={**STT_ON, "URL": ""}):
            self.assertNotContains(c.get("/files/new/"), "ثبت سریع با ویس")

    @override_settings(STT=STT_ON)
    def test_reading_corrected_text_needs_no_speech_server(self):
        hood = Neighborhood.objects.filter(properties__agency=self.agency).first()
        c = login(AGENT)
        with mock.patch.object(voice.requests, "post") as post:
            r = c.post("/files/voice/", {"text": f"آپارتمان فروشی تو {hood.name} صد متر قیمت ده میلیارد"},
                       HTTP_X_REQUESTED_WITH="XMLHttpRequest")
            post.assert_not_called()
        rows = {row["key"]: row for row in r.json()["rows"]}
        self.assertEqual(rows["price"]["value"], 10_000_000_000)
        self.assertEqual(rows["hood"]["value"]["hood"], hood.pk)

    @override_settings(STT=STT_ON)
    def test_audio_goes_to_the_speech_server(self):
        c = login(AGENT)
        fake = mock.Mock(status_code=200, json=lambda: {"text": "ودیعه پانصد میلیون اجاره بیست میلیون", "duration": 6,
                                                         "seconds": 4, "segments": [{"conf": .9}]})
        with mock.patch.object(voice.requests, "post", return_value=fake) as post:
            r = c.post("/files/voice/", {"audio": SimpleUploadedFile("v.webm", b"x" * 4000, "audio/webm")},
                       HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(post.call_args.kwargs["headers"], {"Authorization": "Bearer t"})
        rows = {row["key"]: row["value"] for row in r.json()["rows"]}
        self.assertEqual((rows["deal"], rows["deposit"], rows["rent"]), ("rent", 500_000_000, 20_000_000))

    @override_settings(STT=STT_ON)
    def test_speech_server_down_is_a_readable_error(self):
        c = login(AGENT)
        with mock.patch.object(voice.requests, "post", side_effect=voice.requests.ConnectionError):
            r = c.post("/files/voice/", {"audio": SimpleUploadedFile("v.webm", b"x" * 4000, "audio/webm")},
                       HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(r.status_code, 502)
        self.assertIn("در دسترس نیست", r.json()["error"])

    @override_settings(STT=STT_ON)
    def test_hourly_limit(self):
        c = login(AGENT)
        fake = mock.Mock(status_code=200, json=lambda: {"text": "آپارتمان", "segments": []})
        with mock.patch.object(voice.requests, "post", return_value=fake), \
                mock.patch("apps.crm.views.properties.VOICE_RATE", (2, 3600)):
            codes = [c.post("/files/voice/", {"audio": SimpleUploadedFile("v.webm", b"x" * 4000)},
                            HTTP_X_REQUESTED_WITH="XMLHttpRequest").status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])

    @override_settings(STT=STT_ON)
    def test_apply_fills_the_form_without_saving(self):
        c = login(AGENT)
        page = c.get("/files/new/")
        token = page.cookies["csrftoken"].value if "csrftoken" in page.cookies else ""
        before = self.agency.properties.count() if hasattr(self.agency, "properties") else None
        values = {"size": 140, "rooms": 3, "price": 9_000_000_000, "deal": "sale", "feats": ["پارکینگ"],
                  "evil": "x", "omob": "09120000000"}
        r = c.post("/files/new/", {"voice_apply": "1", "voice_values": json.dumps(values), "owner_mode": "pick",
                                   "deal": "sale", "etype": "1", "utype": "1", "csrfmiddlewaretoken": token})
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn('value="140"', html)
        self.assertIn("09120000000", html)
        if before is not None:
            self.assertEqual(self.agency.properties.count(), before)
