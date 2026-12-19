"""The README that goes with the boundaries export (export_boundaries)."""
from apps.crm import fa as F

LEVEL_ROWS = [
    ("province", "استان", "`proviance`", "—"),
    ("city", "شهر", "`city`", "—"),
    ("area", "منطقه‌ی شهرداری", "`area`", "مثل «منطقه ۲»"),
    ("subarea", "ناحیه", "ندارد", "فقط در CRM؛ زیر منطقه و بالای محله. اگر لازم نیست کنار بگذارید."),
    ("zone", "محله", "`zone`", "با همان نامی که نشان برمی‌گرداند"),
]


def guide(counts, cities, with_neshan, precision, day):
    n = lambda k: F.fa(counts.get(k, 0))  # noqa: E731
    inner = [f"{n(k)} {label}" for k, label in (("area", "منطقه"), ("subarea", "ناحیه"), ("zone", "محله")) if counts.get(k)]
    places = "، ".join(inner[:-1]) + (" و " if len(inner) > 1 else "") + inner[-1] if inner else ""
    town_names = " و ".join(c for _, c in cities)
    total = (f"مرز {places} در {town_names}" if places else "") + \
        (("، و " if places else "") + f"مرز {n('city')} شهر" if counts.get("city") else "") + \
        (("، و " if places or counts.get("city") else "") + f"مرز {n('province')} استان" if counts.get("province") else "")
    city_lines = "\n".join(f"- {c}، {p}" for p, c in cities) or "- —"
    level_rows = "\n".join(
        f"| `{k}` | {fa} | {table} | {n(k)} | {note} |" for k, fa, table, note in LEVEL_ROWS if counts.get(k))
    neshan_note = (
        "مرز استان‌ها و بیشتر شهرها از سرویس نشان گرفته شده و در این بسته هست. پیش از استفاده مطمئن شوید شرایط قرارداد نشان این کار را اجازه می‌دهد."
        if with_neshan else
        "مرز استان‌ها و بیشتر شهرها از سرویس نشان گرفته شده و شرایط نشان اجازه‌ی دادن آن به شرکت دیگر را روشن نمی‌کند، پس در این بسته نیست. "
        "اگر لازم دارید، یا با کلید نشان خودتان از نشان بگیرید، یا بعد از تأیید نشان بگویید تا نسخه‌ی کامل ساخته شود. "
        "مرز شهرهایی که از OpenStreetMap آمده در بسته هست.")
    return f"""# مرز منطقه‌ها و محله‌ها برای ویوملک

خروجی CRM، {F.d_m_y(day)}: {total}.

این همان مرزهایی است که CRM روی نقشه نشان می‌دهد و با آن منطقه و محله انتخاب می‌شود. نام‌ها همان نام‌های نشان است، یعنی همان نام‌هایی که در `vumelk-places.sql` به جدول‌های شما اضافه شد.

## محتوای بسته

| فایل | کاربرد |
|---|---|
| `vumelk-boundaries.geojson` | همه‌ی مرزها در یک FeatureCollection |
| `by-level/*.geojson` | همان مرزها، هر سطح در یک فایل؛ برای باز کردن در QGIS یا geojson.io |
| `vumelk-boundaries.sql` | ورود به PostgreSQL ویوملک با psql |
| `README.md` | همین راهنما |

## سطح‌ها

| `level` | یعنی | جدول ویوملک | تعداد | توضیح |
|---|---|---|---|---|
{level_rows}

## شهرهایی که مرز محله دارند

{city_lines}

بقیه‌ی شهرها فعلاً فقط نام منطقه و محله و نقطه‌ی مرکز دارند (در `vumelk-places.xlsx`). هر شهری که مرزش در CRM اضافه شود، در خروجی بعدی می‌آید.

## شکل داده

- استاندارد GeoJSON (RFC 7946)، دستگاه مختصات WGS84.
- **ترتیب مختصات `[lng, lat]` است**، نه `[lat, lng]`. Leaflet و بیشتر کتابخانه‌ها خودشان این را درست می‌خوانند؛ فقط اگر مختصات را دستی برمی‌دارید حواستان باشد.
- هندسه‌ی همه‌ی مرزها `MultiPolygon` است، حتی اگر یک تکه باشد. چند محله دو تکه‌اند و بعضی سوراخ دارند (حلقه‌ی دوم به بعد).
- همه‌ی شکل‌ها بررسی و در صورت نیاز اصلاح شده‌اند (بدون خودبرخوردی)، حلقه‌ی بیرونی پادساعتگرد است و مختصات تا {F.fa(precision)} رقم اعشار گرد شده است.
- هر عضو `bbox` دارد: `[minLng, minLat, maxLng, maxLat]`.

### ویژگی‌های هر عضو (`properties`)

| ویژگی | توضیح |
|---|---|
| `key` | شناسه‌ی ثابت، مثل `zone:812`. در خروجی‌های بعدی همین می‌ماند. |
| `level`، `level_fa` | سطح، به انگلیسی و فارسی |
| `name` | نام همین مکان |
| `province`، `city`، `area` | نام والدها؛ `area` برای ناحیه و محله پر است |
| `crm_*_id` | شناسه‌ها در CRM (همان شناسه‌های فایل اکسل مکان‌ها) |
| `vumelk_*_id` | شناسه‌ها در ویوملک، وقتی CRM آن‌ها را داشته باشد؛ فعلاً خالی است و تطبیق با نام انجام می‌شود |
| `area_km2` | مساحت تقریبی به کیلومتر مربع، برای بررسی |
| `source` | منبع شکل: `OpenStreetMap` یا `Neshan` |

## ورود به PostgreSQL

۱. اگر `vumelk-places.sql` را هنوز اجرا نکرده‌اید، اول آن را اجرا کنید تا همه‌ی منطقه‌ها و محله‌ها در جدول‌ها باشند.

۲. بعد:

```bash
psql "$VUMELK_DB" -v ON_ERROR_STOP=1 -f vumelk-boundaries.sql
```

۳. آخرِ اجرا جدولی از ردیف‌هایی چاپ می‌شود که مکانشان پیدا نشد. اگر خالی بود یعنی همه وصل شده‌اند.

اسکریپت:

- جدول `place_boundary` را اگر نباشد می‌سازد. نام جدول‌ها و ستون استان (`proviance_id`) در بالای فایل به شکل متغیر psql آمده؛ اگر در دیتابیس شما فرق دارد همان‌جا عوض کنید.
- هر مرز را با نام زیر همان والد پیدا می‌کند، با همان یکسان‌سازی فایل مکان‌ها (ی و ک عربی، آ، نیم‌فاصله و فاصله، ارقام).
- بار دوم همان ردیف‌ها را به‌روز می‌کند (کلید `crm_key`)، ردیف تکراری نمی‌سازد.
- اگر PostGIS نصب باشد ستون `geom` از نوع `geometry(MultiPolygon, 4326)` با ایندکس GiST هم می‌سازد. بدون PostGIS هم کار می‌کند و شکل در ستون `geojson` (jsonb) هست.
- همه در یک تراکنش است؛ اگر جایی خطا بدهد چیزی عوض نمی‌شود.

### جدول `place_boundary`

| ستون | نوع | توضیح |
|---|---|---|
| `id` | bigserial | |
| `crm_key` | varchar(40)، یکتا | همان `key` در GeoJSON |
| `level` | varchar(10) | `province`، `city`، `area`، `subarea`، `zone` |
| `name` | varchar(255) | |
| `proviance_id`، `city_id`، `area_id`، `zone_id` | bigint | ارجاع به جدول‌های خودتان؛ برای ناحیه `zone_id` خالی است |
| `geojson` | jsonb | هندسه |
| `min_lng`، `min_lat`، `max_lng`، `max_lat` | double | کادر دور شکل، برای فیلتر سریع |
| `area_km2` | double | |
| `source` | varchar(20) | |
| `geom` | geometry(MultiPolygon, 4326) | فقط با PostGIS |

## نمونه‌ی استفاده

### محله‌ی یک نقطه، با PostGIS

```sql
SELECT zone_id, area_id, name
FROM place_boundary
WHERE level = 'zone'
  AND ST_Covers(geom, ST_SetSRID(ST_MakePoint(:lng, :lat), 4326))
ORDER BY area_km2
LIMIT 1;
```

`ORDER BY area_km2` برای جایی است که دو شکل روی هم افتاده‌اند: کوچک‌تر دقیق‌تر است.

### محله‌ی یک نقطه، بدون PostGIS (PHP)

اول با کادر دور شکل چند نامزد بردارید، بعد نقطه را در خود شکل بسنجید:

```php
$rows = DB::table('place_boundary')
    ->where('level', 'zone')
    ->where('min_lat', '<=', $lat)->where('max_lat', '>=', $lat)
    ->where('min_lng', '<=', $lng)->where('max_lng', '>=', $lng)
    ->orderBy('area_km2')
    ->get(['zone_id', 'area_id', 'name', 'geojson']);

foreach ($rows as $row) {{
    if (pointInMultiPolygon($lng, $lat, json_decode($row->geojson, true)['coordinates'])) {{
        return $row;
    }}
}}
return null;

function pointInMultiPolygon(float $x, float $y, array $polygons): bool
{{
    foreach ($polygons as $rings) {{
        if (!pointInRing($x, $y, $rings[0])) {{
            continue;
        }}
        $inHole = false;
        for ($i = 1; $i < count($rings); $i++) {{
            if (pointInRing($x, $y, $rings[$i])) {{
                $inHole = true;
                break;
            }}
        }}
        if (!$inHole) {{
            return true;
        }}
    }}
    return false;
}}

function pointInRing(float $x, float $y, array $ring): bool
{{
    $inside = false;
    for ($i = 0, $j = count($ring) - 1; $i < count($ring); $j = $i++) {{
        [$xi, $yi] = $ring[$i];
        [$xj, $yj] = $ring[$j];
        if ((($yi > $y) !== ($yj > $y)) && ($x < ($xj - $xi) * ($y - $yi) / ($yj - $yi) + $xi)) {{
            $inside = !$inside;
        }}
    }}
    return $inside;
}}
```

### مرزهای یک شهر برای نقشه (Laravel)

```php
Route::get('/places/{{city}}/boundaries', function (int $city) {{
    $features = Cache::remember("boundaries:$city", now()->addDay(), function () use ($city) {{
        return DB::table('place_boundary')
            ->where('city_id', $city)
            ->whereIn('level', ['area', 'zone'])
            ->get(['crm_key', 'level', 'name', 'area_id', 'zone_id', 'geojson'])
            ->map(fn ($r) => [
                'type' => 'Feature',
                'id' => $r->crm_key,
                'properties' => ['level' => $r->level, 'name' => $r->name, 'areaId' => $r->area_id, 'zoneId' => $r->zone_id],
                'geometry' => json_decode($r->geojson),
            ])->all();
    }});
    return response()->json(['type' => 'FeatureCollection', 'features' => $features])
        ->header('Cache-Control', 'public, max-age=86400');
}});
```

### نمایش روی نقشه (Leaflet یا SDK وب نشان)

```js
const data = await (await fetch(`/places/${{cityId}}/boundaries`)).json();
L.geoJSON(data, {{
  filter: f => f.properties.level === 'zone',
  style: {{ color: '#00985b', weight: 1.5, fillOpacity: 0.08 }},
  onEachFeature: (f, layer) => layer.bindTooltip(f.properties.name, {{ sticky: true }}),
}}).addTo(map);
map.attributionControl.addAttribution('© OpenStreetMap contributors');
```

## نکته‌های مهم

- **محله‌ی آگهی را از نشان بگیرید، نه از مرز.** CRM محله‌ی هر فایل را از جواب نشان برای نقطه‌ی روی نقشه می‌گیرد و مرزها فقط برای نمایش و انتخاب محدوده است. لبه‌ی مرزها ممکن است چند ده متر با تقسیم‌بندی نشان فرق داشته باشد. اگر جواب نشان محله نداشت، مرز جایگزین خوبی است.
- **ناحیه** فقط در CRM هست. اگر در ویوملک لازم نیست، ردیف‌های `subarea` را نادیده بگیرید؛ چیزی به آن وابسته نیست.
- **به‌روزرسانی:** CRM منبع این داده است. هر بار مرزی اضافه یا اصلاح شود، بسته‌ی تازه می‌فرستیم و همین اسکریپت را دوباره اجرا می‌کنید. ردیفی پاک نمی‌شود؛ اگر کلیدی در بسته‌ی تازه نبود، بعد از بررسی خودتان حذفش کنید.
- **کارایی:** فایل همه‌ی مرزها را یک‌جا به مرورگر نفرستید. مرزهای هر شهر را جدا و با cache بدهید، مثل نمونه‌ی بالا.

## منبع و مجوز

- شکل منطقه‌ها، ناحیه‌ها و محله‌ها از OpenStreetMap است و نام‌ها از نشان. داده‌ی OpenStreetMap با مجوز ODbL است:
  - روی هر نقشه‌ای که این مرزها را نشان می‌دهد باید «© OpenStreetMap contributors» دیده شود.
  - استفاده در سایت و اپ ویوملک آزاد است. اگر خود این پایگاه مرزها (نه نقشه) را عمومی منتشر کنید، باید با همان مجوز ODbL منتشر شود.
- {neshan_note}

## بررسی سریع

فایل‌های پوشه‌ی `by-level` را در [geojson.io](https://geojson.io) یا QGIS باز کنید تا شکل‌ها را ببینید. بعد از اجرای اسکریپت:

```sql
SELECT level, count(*) FROM place_boundary GROUP BY level ORDER BY level;
-- با PostGIS، همه باید هندسه گرفته باشند و همه معتبر باشند:
SELECT count(*) FILTER (WHERE geom IS NULL) AS without_geom, count(*) FILTER (WHERE NOT ST_IsValid(geom)) AS invalid FROM place_boundary;
```

تعدادها باید با جدول «سطح‌ها» در بالا یکی باشد و هر دو عدد سطر دوم صفر.
"""
