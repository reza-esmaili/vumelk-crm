"""Domain model of CRM ویوملک.

Contact → Property file (supply) → Ad (public view on vumelk.ir)
Contact → Demand file (want)  → Case (demand × property) → Activities → Contract
"""
from django.db import models
from django.utils import timezone

from apps.accounts.models import Agency, Member
from apps.crm.services import documents

TONES = [
    ("info", "آبی"), ("amber", "کهربایی"), ("green", "سبز"),
    ("purple", "بنفش"), ("red", "قرمز"), ("neutral", "خاکستری"),
]
DEALS = [("sale", "فروش"), ("rent", "اجاره")]
# Same ids as the platform lookups (/estateType/Ads/list, /usage/type/list).
ESTATE_TYPES = [(1, "آپارتمان"), (2, "ویلایی"), (3, "اداری"), (4, "مغازه"), (5, "کلنگی")]
USAGE_TYPES = [(1, "مسکونی"), (2, "تجاری"), (3, "اداری"), (4, "صنعتی"), (8, "خدماتی")]
FEATURES = ["آسانسور", "پارکینگ", "انباری", "بالکن", "نوساز"]
# Several models have a field called «property»; keep a handle on the builtin.
computed = property


# ── Locations ─────────────────────────────────────────────────────────────
class Province(models.Model):
    name = models.CharField(max_length=60, unique=True)
    vumelk_id = models.PositiveIntegerField(null=True, blank=True, unique=True)
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)

    def __str__(self):
        return self.name


class County(models.Model):
    """A county (شهرستان) of a province. Neshan names the county of every
    point, inside a city or not, so it is how a village is placed. Names repeat
    between provinces: a county is known by its province and name together."""
    province = models.ForeignKey(Province, on_delete=models.CASCADE, related_name="counties")
    name = models.CharField(max_length=60)
    # The county's town, where Vumelk files the county's villages.
    seat = models.ForeignKey("City", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
                             verbose_name="مرکز شهرستان")
    vumelk_id = models.PositiveIntegerField("شناسه شهرستان در ویوملک", null=True, blank=True, unique=True)

    class Meta:
        unique_together = [("province", "name")]
        ordering = ["province_id", "name"]
        verbose_name_plural = "counties"

    def __str__(self):
        return self.name


class City(models.Model):
    province = models.ForeignKey(Province, on_delete=models.CASCADE, related_name="cities")
    name = models.CharField(max_length=60)
    county = models.ForeignKey(County, on_delete=models.SET_NULL, null=True, blank=True, related_name="cities",
                               verbose_name="شهرستان")
    vumelk_id = models.PositiveIntegerField(null=True, blank=True, unique=True)
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)
    # Lets an administrator offer the learned districts and neighborhoods before the thresholds are met.
    regions_open = models.BooleanField("منطقه و محله زودتر باز شود", default=False)
    # What Neshan calls this city where it differs from the list («گچساران» for «دوگنبدان»), one per line.
    known_as = models.TextField("نام‌های دیگر", blank=True)

    class Meta:
        unique_together = [("province", "name")]

    def __str__(self):
        return self.name


class District(models.Model):
    city = models.ForeignKey(City, on_delete=models.CASCADE, related_name="districts")
    name = models.CharField(max_length=60)
    vumelk_id = models.PositiveIntegerField("شناسه منطقه در ویوملک (areaId)", null=True, blank=True, unique=True)
    # How many saved files reported this name, and whether it comes from a checked list; see services/places.py.
    seen = models.PositiveIntegerField(default=0)
    verified = models.BooleanField(default=False)

    class Meta:
        unique_together = [("city", "name")]
        ordering = ["id"]

    def __str__(self):
        return self.name


class Neighborhood(models.Model):
    city = models.ForeignKey(City, on_delete=models.CASCADE, related_name="neighborhoods")
    # Most cities have neighborhoods but no districts.
    district = models.ForeignKey(District, on_delete=models.SET_NULL, null=True, blank=True, related_name="neighborhoods")
    name = models.CharField(max_length=60)
    vumelk_id = models.PositiveIntegerField("شناسه محله در ویوملک (zoneId)", null=True, blank=True, unique=True)
    adjacent = models.ManyToManyField("self", blank=True, symmetrical=True)
    # Centre on the real map: inside the outline where there is one, otherwise the
    # average of the points Neshan named so, or fetched once for a file with no point.
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)
    seen = models.PositiveIntegerField(default=0)
    verified = models.BooleanField(default=False)
    # Other names of this place, one per line: what it was called before Neshan's name replaced it.
    known_as = models.TextField("نام‌های دیگر", blank=True)

    class Meta:
        unique_together = [("district", "name")]
        ordering = ["id"]

    def __str__(self):
        return self.name

    def save(self, *args, **kw):
        if self.district_id and not self.city_id:
            self.city_id = self.district.city_id
        super().save(*args, **kw)


class Village(models.Model):
    """A village, under the city Vumelk files it under: the centre of its
    county, which is where Neshan sends a point outside every city. Two
    villages of one name in one county are one row, as they are in Vumelk."""
    city = models.ForeignKey(City, on_delete=models.CASCADE, related_name="villages")
    name = models.CharField(max_length=80)
    county = models.ForeignKey(County, on_delete=models.SET_NULL, null=True, blank=True, related_name="villages",
                               verbose_name="شهرستان")
    vumelk_id = models.PositiveIntegerField("شناسه روستا در ویوملک", null=True, blank=True, unique=True)
    lat = models.FloatField(null=True, blank=True)
    lng = models.FloatField(null=True, blank=True)
    osm_id = models.BigIntegerField(null=True, blank=True)
    # Neshan named it so at its point; otherwise the name is OpenStreetMap's.
    verified = models.BooleanField(default=False)

    class Meta:
        unique_together = [("city", "name")]
        ordering = ["id"]

    def __str__(self):
        return self.name


class Boundary(models.Model):
    """The outline of a place, for drawing on the map. Provinces and most
    cities come from Neshan, the rest from OpenStreetMap under Neshan's names;
    see the load_boundaries command. A shape never decides where a file is: that
    stays with Neshan's answer for the file's point.

    A ناحیه has no row of its own, since neither Neshan nor the forms know
    about it: it exists here only, under its district.
    """
    LEVELS = [("province", "استان"), ("city", "شهر"), ("district", "منطقه"), ("area", "ناحیه"), ("hood", "محله")]
    level = models.CharField("سطح", max_length=10, choices=LEVELS)
    name = models.CharField("نام", max_length=120)
    province = models.ForeignKey(Province, on_delete=models.CASCADE, null=True, blank=True, related_name="boundaries")
    city = models.ForeignKey(City, on_delete=models.CASCADE, null=True, blank=True, related_name="boundaries")
    district = models.ForeignKey(District, on_delete=models.SET_NULL, null=True, blank=True, related_name="boundaries")
    neighborhood = models.ForeignKey(Neighborhood, on_delete=models.SET_NULL, null=True, blank=True, related_name="boundaries")
    geometry = models.TextField("هندسه (GeoJSON)")
    south = models.FloatField()
    west = models.FloatField()
    north = models.FloatField()
    east = models.FloatField()
    source = models.CharField("منبع", max_length=10, choices=[("neshan", "نشان"), ("osm", "OpenStreetMap")])
    # Neshan gave no clear name for this shape: hidden until someone ties it to a place.
    review = models.BooleanField("نیاز به بررسی", default=False)
    note = models.CharField("یادداشت", max_length=200, blank=True)

    class Meta:
        ordering = ["level", "name"]
        indexes = [models.Index(fields=["city", "level"])]
        verbose_name_plural = "boundaries"

    def __str__(self):
        return f"{self.get_level_display()} {self.name}"


class BoundaryMiss(models.Model):
    """A saved file whose point Neshan describes otherwise than the CRM:
    another name than the outline it falls in, a name where no outline is
    (boundary empty), or another city than the file's (neshan_city).
    Kept for review, and used as extra evidence by `load_boundaries --refine`
    and `--fill`, which clear them once applied. The point is rounded to
    about ten metres: an admin needs the place, not the house."""
    city = models.ForeignKey(City, on_delete=models.CASCADE, related_name="boundary_misses")
    boundary = models.ForeignKey(Boundary, on_delete=models.CASCADE, null=True, blank=True, related_name="misses")
    name = models.CharField("نام نشان", max_length=120, blank=True)
    zone = models.CharField("منطقه نشان", max_length=10, blank=True)
    neshan_city = models.CharField("شهر نشان", max_length=60, blank=True)
    lat = models.FloatField()
    lng = models.FloatField()
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at"]
        verbose_name_plural = "boundary misses"

    @property
    def kind(self):
        if self.neshan_city:
            return "شهر دیگر"
        return "نام دیگر" if self.boundary_id else "بیرون از مرزها"

    def __str__(self):
        where = self.boundary.name if self.boundary_id else self.city.name
        return f"{where} ≠ {self.neshan_city or self.name}"


# ── Agency configuration ─────────────────────────────────────────────────
class AgencySettings(models.Model):
    REC_SCOPES = [("agency", "همه فایل‌های آژانس"), ("own", "فقط فایل‌های همان مشاور")]

    agency = models.OneToOneField(Agency, on_delete=models.CASCADE, related_name="settings")
    comm_sale = models.DecimalField("کمیسیون فروش از هر طرف (٪)", max_digits=5, decimal_places=2, default=0.5)
    comm_rent = models.DecimalField("کمیسیون اجاره از هر طرف (٪ اجاره معادل)", max_digits=5, decimal_places=2, default=25)
    rec_scope = models.CharField("منبع پیشنهاد جایگزین", max_length=10, choices=REC_SCOPES, default="agency")
    regions = models.ManyToManyField(Neighborhood, blank=True, verbose_name="منطقه‌های تحت پوشش")
    onboarded = models.BooleanField(default=False)
    # {role: {permission: level}} set by the manager; see services/access.py.
    permissions = models.JSONField(default=dict, blank=True)
    # {factor: weight} for referral suggestions; see services/routing.py.
    routing_weights = models.JSONField(default=dict, blank=True)
    # {kind: {prefix, sep, year, digits, start}} for document codes; see services/numbering.py.
    numbering = models.JSONField(default=dict, blank=True)


class CodeCounter(models.Model):
    """The last number given for one kind of document of an agency, per code
    pattern («F-1405-»): a new pattern, or a new year in it, starts afresh."""

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="code_counters")
    kind = models.CharField(max_length=20)
    scope = models.CharField(max_length=40, blank=True)
    last = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["agency", "kind", "scope"], name="code_counter_once")]


class PipelineStage(models.Model):
    """Editable middle stages of a case. «new» is always first; contract and
    closed are fixed terminal stages and are not stored here."""

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="stages")
    key = models.SlugField(max_length=30)
    label = models.CharField(max_length=40)
    tone = models.CharField(max_length=10, choices=TONES, default="info")
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        unique_together = [("agency", "key")]


class LeadSource(models.Model):
    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="lead_sources")
    key = models.SlugField(max_length=30)
    label = models.CharField(max_length=40)
    tone = models.CharField(max_length=10, choices=TONES, default="neutral")
    icon = models.CharField(max_length=20, default="spark")
    system = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    deleted = models.BooleanField(default=False)

    class Meta:
        ordering = ["id"]
        unique_together = [("agency", "key")]


class ActivityType(models.Model):
    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="activity_types")
    key = models.SlugField(max_length=30)
    label = models.CharField(max_length=40)
    system = models.BooleanField(default=False)

    class Meta:
        ordering = ["id"]
        unique_together = [("agency", "key")]


class SmsTemplate(models.Model):
    VARS = ["نام", "فایل", "مشاور", "تاریخ", "ساعت", "لینک"]

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="sms_templates")
    key = models.SlugField(max_length=30)
    label = models.CharField(max_length=60)
    event = models.CharField(max_length=80)
    on = models.BooleanField(default=True)
    body = models.TextField()

    class Meta:
        ordering = ["id"]
        unique_together = [("agency", "key")]


# ── People ───────────────────────────────────────────────────────────────
class Contact(models.Model):
    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="contacts")
    # given on creation by services/numbering.py, in the format set under «کدگذاری اسناد»
    code = models.CharField("کد", max_length=40, blank=True, db_index=True, editable=False)
    first = models.CharField("نام", max_length=60)
    last = models.CharField("نام خانوادگی", max_length=80, blank=True)
    mobile = models.CharField("موبایل", max_length=11)
    note = models.TextField("یادداشت داخلی", blank=True)
    # A consultant's own long-standing client: only that consultant sees the
    # person (see access.contacts). Becomes shared once the agency gets to
    # know the same number through another channel.
    personal_of = models.ForeignKey(Member, on_delete=models.PROTECT, null=True, blank=True, related_name="personal_contacts")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [("agency", "mobile")]
        ordering = ["first", "last"]

    def __str__(self):
        return self.name

    @computed
    def name(self):
        return f"{self.first} {self.last}".strip()



# ── Property file (supply) ───────────────────────────────────────────────
class Property(models.Model):
    STATUSES = [
        ("received", "دریافت‌شده"), ("inspection", "بازدید کارشناسی"), ("pricing", "قیمت‌گذاری"),
        ("active", "فعال"), ("reserved", "رزرو"), ("sold", "معامله‌شده"), ("archived", "آرشیو"),
    ]
    STATUS_TONES = {"received": "neutral", "inspection": "amber", "pricing": "amber", "active": "green",
                    "reserved": "purple", "sold": "dark", "archived": "outline"}
    AD_STATUSES = [("none", "ندارد"), ("draft", "در انتظار تکمیل در ویوملک"), ("pending", "در انتظار تأیید"),
                   ("published", "منتشرشده"), ("rejected", "ردشده"), ("inactive", "غیرفعال")]
    AD_TONES = {"none": "outline", "draft": "info", "pending": "amber", "published": "green", "rejected": "red",
                "inactive": "neutral"}
    VISIBILITY = [("personal", "شخصی مشاور"), ("private", "خصوصی"), ("agency", "آژانس"), ("network", "شبکه همکاری ویوملک"),
                  ("public", "عمومی")]
    OPEN_STATUSES = ["received", "inspection", "pricing", "active"]
    MATCHABLE = ["active", "pricing"]

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="properties")
    # given on creation by services/numbering.py, in the format set under «کدگذاری اسناد»
    code = models.CharField("کد", max_length=40, blank=True, db_index=True, editable=False)
    ad_id = models.CharField("شناسه آگهی ویوملک", max_length=40, null=True, blank=True, db_index=True)
    title = models.CharField(max_length=200)
    deal = models.CharField(max_length=4, choices=DEALS, default="sale")
    estate_type = models.PositiveSmallIntegerField("نوع ملک", choices=ESTATE_TYPES, default=1)
    usage_type = models.PositiveSmallIntegerField("کاربری", choices=USAGE_TYPES, default=1)
    # Every file has a city; district and neighborhood exist only where the place has them.
    city = models.ForeignKey(City, on_delete=models.PROTECT, null=True, blank=True, related_name="properties")
    district = models.ForeignKey(District, on_delete=models.SET_NULL, null=True, blank=True, related_name="properties")
    neighborhood = models.ForeignKey(Neighborhood, on_delete=models.PROTECT, null=True, blank=True, related_name="properties")
    locality = models.CharField("نام محل", max_length=120, blank=True)
    size = models.PositiveIntegerField("متراژ", default=0)
    rooms = models.PositiveSmallIntegerField("خواب", default=0)
    floor = models.CharField("طبقه", max_length=30, blank=True)
    year = models.PositiveSmallIntegerField("سال ساخت", null=True, blank=True)
    features = models.JSONField(default=list, blank=True)
    description = models.TextField("توضیحات آگهی", blank=True)
    price = models.BigIntegerField("قیمت اعلامی", null=True, blank=True)
    floor_price = models.BigIntegerField("کف قیمت (خصوصی)", null=True, blank=True)
    deposit = models.BigIntegerField("ودیعه", null=True, blank=True)
    rent = models.BigIntegerField("اجاره ماهانه", null=True, blank=True)
    swap = models.BooleanField("قابل معاوضه", default=False)
    price_note = models.CharField("توضیح قیمت", max_length=200, blank=True)
    owner = models.ForeignKey(Contact, on_delete=models.PROTECT, null=True, blank=True, related_name="owned")
    source = models.CharField("منبع فایل", max_length=30, blank=True)
    source_url = models.URLField("لینک آگهی منبع", max_length=500, blank=True)
    agent = models.ForeignKey(Member, on_delete=models.PROTECT, related_name="properties")
    status = models.CharField(max_length=12, choices=STATUSES, default="received")
    ad_status = models.CharField(max_length=10, choices=AD_STATUSES, default="none")
    ad_pending_since = models.DateTimeField(null=True, blank=True)
    # Version of the ad on the platform; sent back as If-Match so concurrent edits are caught.
    ad_version = models.PositiveIntegerField(null=True, blank=True)
    # Where the user finishes a draft (photos, payment) in the Vumelk panel.
    ad_complete_path = models.CharField(max_length=200, blank=True)
    # Idempotency key of a draft request that has not been answered yet.
    ad_request_key = models.CharField(max_length=40, blank=True)
    visibility = models.CharField(max_length=8, choices=VISIBILITY, default="agency")
    needs_completion = models.BooleanField("نیازمند تکمیل", default=False)
    x = models.FloatField(null=True, blank=True)
    y = models.FloatField(null=True, blank=True)
    # Real position picked on the Neshan map. Private like the address: it pinpoints the building.
    lat = models.FloatField("عرض جغرافیایی (خصوصی)", null=True, blank=True)
    lng = models.FloatField("طول جغرافیایی (خصوصی)", null=True, blank=True)
    address = models.CharField("آدرس دقیق (خصوصی)", max_length=300, blank=True)
    note = models.TextField("یادداشت داخلی", blank=True)
    views = models.PositiveIntegerField("مشاهده آگهی", default=0)
    calls = models.PositiveIntegerField("تماس از آگهی", default=0)
    synced_at = models.DateTimeField(null=True, blank=True)
    sync_error = models.BooleanField(default=False)
    reject_reason = models.CharField(max_length=300, blank=True)
    version = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self):
        return f"{self.code} · {self.title}"


    @computed
    def region(self):
        if self.neighborhood_id:
            return self.neighborhood.name
        if self.locality:
            return self.locality
        if self.district_id:
            return self.district.name
        return self.city.name if self.city_id else ""

    @computed
    def place_path(self):
        parts = [self.city.name if self.city_id else "", self.district.name if self.district_id else "",
                 self.neighborhood.name if self.neighborhood_id else "", self.locality]
        return " › ".join(p for p in parts if p)

    def save(self, *args, **kw):
        if self.neighborhood_id:
            self.city_id = self.neighborhood.city_id
            self.district_id = self.neighborhood.district_id or self.district_id
        elif self.district_id and not self.city_id:
            self.city_id = self.district.city_id
        super().save(*args, **kw)

    @computed
    def status_tone(self):
        return self.STATUS_TONES[self.status]

    @computed
    def ad_tone(self):
        return self.AD_TONES[self.ad_status]

    @computed
    def has_ad(self):
        return self.ad_status != "none"

    @computed
    def price_per_meter(self):
        if self.deal == "sale" and self.price and self.size:
            return self.price // self.size
        return None

    def build_title(self):
        from apps.crm.fa import fa
        kind = self.get_estate_type_display()
        return f"{'اجاره ' if self.deal == 'rent' else ''}{kind} {fa(self.size)} متری {self.region}".strip()

    def touch(self):
        self.updated_at = timezone.now()


class PropertyPhoto(models.Model):
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name="photos")
    image = models.ImageField(upload_to="photos/%Y/%m/")
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]


class PropertyDocument(models.Model):
    """Private: kept outside MEDIA_ROOT and opened only through services.documents.serve."""
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name="documents")
    file = models.FileField(upload_to=documents.upload_to, storage=documents.private_storage, max_length=200)
    name = models.CharField(max_length=200)
    created_at = models.DateTimeField(default=timezone.now)


class PriceChange(models.Model):
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name="price_history")
    value = models.BigIntegerField()
    by = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at"]


class PropertyLog(models.Model):
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name="log")
    by = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True)
    text = models.CharField(max_length=300)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at", "-id"]


# ── Demand file (want) ───────────────────────────────────────────────────
class Demand(models.Model):
    STATUSES = [("active", "فعال"), ("done", "معامله‌کرده"), ("inactive", "غیرفعال")]

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="demands")
    # given on creation by services/numbering.py, in the format set under «کدگذاری اسناد»
    code = models.CharField("کد", max_length=40, blank=True, db_index=True, editable=False)
    contact = models.ForeignKey(Contact, on_delete=models.PROTECT, related_name="demands")
    agent = models.ForeignKey(Member, on_delete=models.PROTECT, related_name="demands")
    deal = models.CharField(max_length=4, choices=DEALS, default="sale")
    province = models.ForeignKey(Province, on_delete=models.SET_NULL, null=True, blank=True)
    city = models.ForeignKey(City, on_delete=models.SET_NULL, null=True, blank=True)
    districts = models.ManyToManyField(District, blank=True)
    neighborhoods = models.ManyToManyField(Neighborhood, blank=True)
    budget_min = models.BigIntegerField(null=True, blank=True)
    budget_max = models.BigIntegerField(null=True, blank=True)
    deposit_max = models.BigIntegerField(null=True, blank=True)
    rent_max = models.BigIntegerField(null=True, blank=True)
    size_min = models.PositiveIntegerField(default=0)
    size_max = models.PositiveIntegerField(default=0)
    rooms_min = models.PositiveSmallIntegerField(default=0)
    musts = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default="active")
    source = models.CharField(max_length=30, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]


    def region_ids(self):
        """Neighborhood ids this demand wants. Picking a district without
        neighborhoods means every neighborhood of that district."""
        picked = set(self.neighborhoods.values_list("id", flat=True))
        districts_with_pick = set(
            Neighborhood.objects.filter(id__in=picked).values_list("district_id", flat=True)
        )
        rest = self.districts.exclude(id__in=districts_with_pick)
        picked |= set(Neighborhood.objects.filter(district__in=rest).values_list("id", flat=True))
        return picked


# ── Case (demand × property) ─────────────────────────────────────────────
class Case(models.Model):
    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="cases")
    # given on creation by services/numbering.py, in the format set under «کدگذاری اسناد»
    code = models.CharField("کد", max_length=40, blank=True, db_index=True, editable=False)
    demand = models.ForeignKey(Demand, on_delete=models.CASCADE, related_name="cases")
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name="cases")
    agent = models.ForeignKey(Member, on_delete=models.PROTECT, related_name="cases")
    stage = models.CharField(max_length=30, default="new")
    close_reason = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


    @computed
    def is_open(self):
        return self.stage not in ("contract", "closed")


class Activity(models.Model):
    STATUSES = [("planned", "برنامه‌ریزی‌شده"), ("done", "انجام‌شده"), ("canceled", "لغوشده"), ("missed", "انجام‌نشده")]
    STATUS_TONES = {"planned": "info", "done": "green", "canceled": "neutral", "missed": "red"}

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="activities")
    case = models.ForeignKey(Case, on_delete=models.CASCADE, null=True, blank=True, related_name="activities")
    property = models.ForeignKey(Property, on_delete=models.CASCADE, null=True, blank=True, related_name="activities")
    agent = models.ForeignKey(Member, on_delete=models.PROTECT, related_name="activities")
    type = models.CharField(max_length=30)
    at = models.DateTimeField()
    duration = models.PositiveSmallIntegerField("مدت (دقیقه)", default=30)
    status = models.CharField(max_length=10, choices=STATUSES, default="planned")
    title = models.CharField(max_length=150)
    note = models.TextField(blank=True)
    reminded = models.BooleanField(default=False)  # visit reminder SMS / due notification sent
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["at"]


class Contract(models.Model):
    TYPES = [("sale", "خرید و فروش"), ("rent", "اجاره")]
    SYSTEMS = {"sale": "کاتب", "rent": "خودنویس"}

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="contracts")
    # given on creation by services/numbering.py, in the format set under «کدگذاری اسناد»
    code = models.CharField("کد", max_length=40, blank=True, db_index=True, editable=False)
    case = models.OneToOneField(Case, on_delete=models.PROTECT, related_name="contract")
    type = models.CharField(max_length=4, choices=TYPES)
    system = models.CharField(max_length=20)
    tracking_code = models.CharField("کد رهگیری", max_length=40)
    date = models.DateTimeField(default=timezone.now)
    amount = models.BigIntegerField("مبلغ یا ودیعه")
    rent = models.BigIntegerField(null=True, blank=True)
    commission_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    commission = models.BigIntegerField("کمیسیون کل")

    class Meta:
        ordering = ["-date"]



class ContractShare(models.Model):
    contract = models.ForeignKey(Contract, on_delete=models.CASCADE, related_name="shares")
    member = models.ForeignKey(Member, on_delete=models.PROTECT)
    percent = models.PositiveSmallIntegerField()

    @computed
    def amount(self):
        return round(self.contract.commission * self.percent / 100)


# ── Leads ────────────────────────────────────────────────────────────────
class Lead(models.Model):
    STATUSES = [("open", "باز"), ("converted", "تبدیل‌شده"), ("spam", "اسپم")]

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="leads")
    # given on creation by services/numbering.py, in the format set under «کدگذاری اسناد»
    code = models.CharField("کد", max_length=40, blank=True, db_index=True, editable=False)
    name = models.CharField(max_length=120)
    mobile = models.CharField(max_length=11)
    source = models.CharField(max_length=30)
    channel = models.CharField(max_length=40, blank=True)  # کلیک تماس / چت / درخواست بازدید
    property = models.ForeignKey(Property, on_delete=models.SET_NULL, null=True, blank=True, related_name="leads")
    about = models.TextField(blank=True)
    at = models.DateTimeField(default=timezone.now)
    assignee = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True, blank=True, related_name="leads")
    status = models.CharField(max_length=10, choices=STATUSES, default="open")
    answered = models.BooleanField(default=False)
    demand = models.ForeignKey(Demand, on_delete=models.SET_NULL, null=True, blank=True, related_name="leads")
    converted_property = models.ForeignKey(Property, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    external_id = models.CharField(max_length=64, null=True, blank=True, unique=True)

    class Meta:
        ordering = ["at"]



# ── Audit, notifications, SMS ────────────────────────────────────────────
class AccessLog(models.Model):
    ACTIONS = [("reveal", "نمایش شماره"), ("call", "تماس یک‌کلیکی"), ("export", "خروجی"), ("perms", "تغییر دسترسی‌ها"), ("network", "شبکه همکاران"),
               ("settings", "تغییر تنظیمات")]

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="access_logs")
    member = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True)
    action = models.CharField(max_length=10, choices=ACTIONS)
    target = models.CharField(max_length=200)
    reason = models.CharField(max_length=200, blank=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at"]


class Notification(models.Model):
    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="notifications")
    member = models.ForeignKey(Member, on_delete=models.CASCADE, null=True, blank=True, related_name="notifications")
    tone = models.CharField(max_length=10, default="info")
    text = models.CharField(max_length=200)
    url = models.CharField(max_length=200, blank=True)
    read = models.BooleanField(default=False)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at"]


class SmsMessage(models.Model):
    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="sms")
    to = models.CharField(max_length=11)
    body = models.TextField()
    template = models.CharField(max_length=30, blank=True)
    case = models.ForeignKey(Case, on_delete=models.SET_NULL, null=True, blank=True)
    sent_by = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True, blank=True)
    status = models.CharField(max_length=10, default="queued")  # queued | sent | failed
    provider_id = models.CharField(max_length=64, blank=True)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at"]


# ── Ads and visit requests on vumelk.ir ──────────────────────────────────
class Ad(models.Model):
    """An ad the agency has on vumelk.ir, as the platform last reported it.

    Every ad of the agency is mirrored here, whether or not it has become a
    property file yet; «ثبت به‌عنوان فایل» links it to one. Once linked, the
    file holds the editable copy and this row follows its status and numbers.
    """
    STATUSES = [s for s in Property.AD_STATUSES if s[0] != "none"] + [("deleted", "حذف‌شده")]
    TONES = {**Property.AD_TONES, "deleted": "outline"}

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="ads")
    vumelk_id = models.CharField("شناسه آگهی ویوملک", max_length=40)
    agent = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True, blank=True, related_name="ads")
    property = models.OneToOneField(Property, on_delete=models.SET_NULL, null=True, blank=True, related_name="vumelk_ad")
    status = models.CharField(max_length=10, choices=STATUSES, default="pending")
    reject_reason = models.CharField(max_length=300, blank=True)
    version = models.PositiveIntegerField(null=True, blank=True)
    title = models.CharField(max_length=200, blank=True)
    deal = models.CharField(max_length=4, choices=DEALS, default="sale")
    size = models.PositiveIntegerField(default=0)
    rooms = models.PositiveSmallIntegerField(default=0)
    price = models.BigIntegerField(null=True, blank=True)
    deposit = models.BigIntegerField(null=True, blank=True)
    rent = models.BigIntegerField(null=True, blank=True)
    neighborhood = models.ForeignKey(Neighborhood, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    place = models.CharField("محله در ویوملک", max_length=120, blank=True)
    image = models.URLField(max_length=500, blank=True)
    public_url = models.URLField(max_length=500, blank=True)
    views = models.PositiveIntegerField(default=0)
    calls = models.PositiveIntegerField(default=0)
    # The last resource the platform sent, for fields the CRM does not keep in columns.
    data = models.JSONField(default=dict, blank=True)
    remote_updated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [("agency", "vumelk_id")]
        ordering = ["-remote_updated_at", "-id"]

    def __str__(self):
        return f"{self.vumelk_id} · {self.title}"

    @computed
    def tone(self):
        return self.TONES.get(self.status, "neutral")

    @computed
    def region(self):
        return self.neighborhood.name if self.neighborhood_id else self.place


class VisitRequest(models.Model):
    """A visit someone asked for on a Vumelk ad. It goes to the consultant who
    owns the ad and lands on their calendar at the chosen time."""
    STATUSES = [("new", "جدید"), ("answered", "پاسخ داده شده"), ("confirmed", "تأییدشده"),
                ("rescheduled", "زمان جدید پیشنهاد شده"), ("canceled", "لغوشده"), ("done", "انجام‌شده")]
    TONES = {"new": "red", "answered": "info", "confirmed": "green", "rescheduled": "amber", "canceled": "outline",
             "done": "dark"}
    OPEN = ("new", "answered", "confirmed", "rescheduled")

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="visit_requests")
    vumelk_id = models.CharField(max_length=40)
    ad = models.ForeignKey(Ad, on_delete=models.SET_NULL, null=True, blank=True, related_name="visit_requests")
    ad_ref = models.CharField("شناسه آگهی ویوملک", max_length=40, blank=True)
    agent = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True, blank=True, related_name="visit_requests")
    name = models.CharField(max_length=120)
    mobile = models.CharField(max_length=11, blank=True)
    visit_at = models.DateTimeField("زمان بازدید درخواستی", null=True, blank=True)
    description = models.TextField(blank=True)
    status = models.CharField(max_length=12, choices=STATUSES, default="new")
    reply_text = models.TextField(blank=True)
    version = models.PositiveIntegerField(null=True, blank=True)
    lead = models.ForeignKey("Lead", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    activity = models.OneToOneField("Activity", on_delete=models.SET_NULL, null=True, blank=True, related_name="visit_request")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [("agency", "vumelk_id")]
        ordering = ["visit_at", "-created_at"]

    @computed
    def tone(self):
        return self.TONES.get(self.status, "neutral")

    @computed
    def is_open(self):
        return self.status in self.OPEN

    @computed
    def property(self):
        return self.ad.property if self.ad_id and self.ad.property_id else None


# ── Referrals, co-brokering and outreach ─────────────────────────────────
class RoutingLog(models.Model):
    """What the system suggested when a request was handed to a consultant, and who was chosen."""
    KINDS = [("demand", "متقاضی"), ("property", "فایل ملک"), ("lead", "سرنخ")]

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="routing_logs")
    kind = models.CharField(max_length=10, choices=KINDS)
    target_id = models.PositiveIntegerField(null=True, blank=True)
    deal = models.CharField(max_length=4, choices=DEALS)
    suggested = models.JSONField(default=list, blank=True)  # [{member, score}], best first
    chosen = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True, related_name="+")
    by = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True, related_name="+")
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-at"]

    @computed
    def followed(self):
        return bool(self.suggested) and self.chosen_id == self.suggested[0].get("member")


class CoopRequest(models.Model):
    """A consultant asks the holder of a personal file to work on it together for one of their buyers or tenants."""
    STATUSES = [("pending", "در انتظار پاسخ"), ("accepted", "پذیرفته شد"), ("declined", "رد شد")]

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="coop_requests")
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name="coop_requests")
    demand = models.ForeignKey(Demand, on_delete=models.CASCADE, related_name="coop_requests")
    requester = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="coop_sent")
    score = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=10, choices=STATUSES, default="pending")
    case = models.ForeignKey(Case, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]


class NetworkMembership(models.Model):
    """An agency's acceptance of the network's terms. Kept after leaving, as a record."""
    agency = models.OneToOneField(Agency, on_delete=models.CASCADE, related_name="network")
    terms_version = models.PositiveSmallIntegerField("نسخه قوانین پذیرفته‌شده")
    accepted_by = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True, related_name="+")
    accepted_at = models.DateTimeField(default=timezone.now)
    left_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.agency.name


class NetworkRequest(models.Model):
    """A consultant asks an agency's consultant to work together on a network
    file. The demand belongs to the requesting agency and the holder never
    sees it; see services/network.py."""
    STATUSES = [("pending", "در انتظار پاسخ"), ("accepted", "پذیرفته شد"), ("declined", "رد شد"), ("canceled", "لغو شد")]
    TONES = {"pending": "amber", "accepted": "green", "declined": "outline", "canceled": "outline"}

    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name="network_requests")
    holder_agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="network_requests_in")
    requester_agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="network_requests_out")
    demand = models.ForeignKey(Demand, on_delete=models.CASCADE, related_name="network_requests")
    requester = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="network_requests")
    score = models.PositiveSmallIntegerField(default=0)
    note = models.CharField("پیام به صاحب فایل", max_length=300, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default="pending")
    case = models.ForeignKey(Case, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    # Commission is agreed between the two agencies, case by case; this is only what they noted.
    commission = models.CharField("توافق کمیسیون", max_length=300, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["property", "demand"], name="network_request_once"),
            models.CheckConstraint(condition=~models.Q(holder_agency=models.F("requester_agency")), name="network_request_two_agencies"),
        ]
        indexes = [models.Index(fields=["holder_agency", "status"]), models.Index(fields=["requester", "created_at"])]

    @computed
    def tone(self):
        return self.TONES[self.status]


class NetworkMatch(models.Model):
    """A network file and a demand of another agency that were told about each other, once."""
    property = models.ForeignKey(Property, on_delete=models.CASCADE, related_name="+")
    demand = models.ForeignKey(Demand, on_delete=models.CASCADE, related_name="+")
    score = models.PositiveSmallIntegerField(default=0)
    at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["property", "demand"], name="network_match_once")]


class Prospect(models.Model):
    """An ad an owner placed themselves (Divar, Sheypoor…), queued for a consultant to call."""
    SOURCES = [("divar", "دیوار"), ("sheypoor", "شیپور"), ("other", "سایر")]
    STATUSES = [("new", "تماس گرفته نشده"), ("no_answer", "جواب نداد"), ("callback", "بعداً تماس بگیرید"),
                ("interested", "مایل به همکاری"), ("declined", "مایل نیست"), ("other_agency", "با آژانس دیگر کار می‌کند"),
                ("converted", "فایل شد")]
    TONES = {"new": "neutral", "no_answer": "amber", "callback": "info", "interested": "green", "declined": "red",
             "other_agency": "outline", "converted": "dark"}
    OPEN = ("new", "no_answer", "callback", "interested")

    agency = models.ForeignKey(Agency, on_delete=models.CASCADE, related_name="prospects")
    agent = models.ForeignKey(Member, on_delete=models.SET_NULL, null=True, related_name="prospects")
    source = models.CharField(max_length=10, choices=SOURCES, default="divar")
    url = models.URLField("لینک آگهی", max_length=500, blank=True)
    url_key = models.CharField(max_length=300, blank=True, db_index=True)
    mobile = models.CharField("شماره آگهی", max_length=11, blank=True, db_index=True)
    title = models.CharField(max_length=200, blank=True)
    deal = models.CharField(max_length=4, choices=DEALS, default="sale")
    neighborhood = models.ForeignKey(Neighborhood, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    price_text = models.CharField("قیمت در آگهی", max_length=80, blank=True)
    note = models.TextField(blank=True)
    # What was read from the ad page (services/adimport.py): area, rooms, prices, description, photos…
    data = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=STATUSES, default="new")
    attempts = models.PositiveSmallIntegerField(default=0)
    callback_at = models.DateTimeField(null=True, blank=True)
    last_call_at = models.DateTimeField(null=True, blank=True)
    property = models.ForeignKey(Property, on_delete=models.SET_NULL, null=True, blank=True, related_name="prospects")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]

    @computed
    def tone(self):
        return self.TONES.get(self.status, "neutral")

    @computed
    def is_open(self):
        return self.status in self.OPEN
