# استقرار روی crm.vumelk.ir

نمونه برای Ubuntu 24.04 روی یک VPS جدا، با PostgreSQL، Redis، Gunicorn و Nginx. همه‌ی دستورها با کاربر root یا sudo.

## ۱. سرور و DNS

- رکورد `A` برای `crm.vumelk.ir` به IP سرور. تا این رکورد درست نشود certbot گواهی نمی‌دهد.
- پورت‌های ورودی: فقط `22` (بهتر است به IPهای مدیر محدود شود)، `80` و `443`. پورت‌های 8001، 8008، 5432 و 6379 فقط روی `127.0.0.1` گوش می‌دهند.
- خروجی لازم: `vumelk.ir` و آدرس API ویوملک، `pna.shaparak.ir` (درگاه)، `api.kavenegar.com` (پیامک)، `api.neshan.org` (نقشه)، `divar.ir` و `sheypoor.com` (وارد کردن آگهی) و یک بار `huggingface.co` برای دانلود مدل ویس.
- ساعت سرور با NTP همگام باشد (`timedatectl set-ntp true`)؛ امضای webhook فقط ۵ دقیقه اعتبار دارد.

```bash
apt update && apt install -y python3.12-venv python3-dev build-essential postgresql redis-server nginx certbot python3-certbot-nginx
sudo -u postgres createuser crm -P && sudo -u postgres createdb vumelk_crm -O crm

mkdir -p /srv/crm && cd /srv/crm                 # کد پروژه اینجا
python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt
mkdir -p /srv/crm/media /srv/crm/private && chown -R www-data:www-data /srv/crm/media /srv/crm/private
chmod 750 /srv/crm/private
cp .env.example .env && chmod 640 .env && chown root:www-data .env   # مقادیر واقعی، DJANGO_DEBUG=0
.venv/bin/python manage.py migrate
.venv/bin/python manage.py collectstatic --noinput
.venv/bin/python manage.py createsuperuser        # برای /admin
```

Redis با تنظیم پیش‌فرض Ubuntu فقط روی `127.0.0.1` گوش می‌دهد. در `.env` مقدار `REDIS_URL=redis://127.0.0.1:6379/1` را بگذارید؛ بدون آن، با `DJANGO_DEBUG=0` برنامه بالا نمی‌آید، چون کش جدا برای هر worker محدودیت تعداد تلاش کد پیامکی و درخواست‌ها را بی‌اثر می‌کند.

## ۲. سرویس‌ها (systemd)

`/etc/systemd/system/crm.service`:

```ini
[Unit]
Description=Vumelk CRM
After=network.target postgresql.service redis-server.service

[Service]
User=www-data
WorkingDirectory=/srv/crm
ExecStart=/srv/crm/.venv/bin/gunicorn config.wsgi:application --bind 127.0.0.1:8001 --workers 3 --timeout 300
Restart=always

[Install]
WantedBy=multi-user.target
```

`--timeout 300` برای «ثبت با ویس» است: درخواست تا پایان تبدیل ویس به متن باز می‌ماند و ویس سه‌دقیقه‌ای روی CPU حدود دو دقیقه طول می‌کشد. با `--timeout 60` این درخواست‌ها وسط کار قطع می‌شوند. برای بیش از حدود ۱۰۰ کاربر هم‌زمان `--workers` را بالا ببرید.

صف ارسال به ویوملک، `/etc/systemd/system/crm-worker.service`. تغییری که CRM همان لحظه نتوانست به ویوملک بفرستد اینجا خودکار دوباره فرستاده می‌شود، با فاصله‌ی ۵ و ۱۵ ثانیه، ۱، ۵، ۱۵ و ۳۰ دقیقه و بعد ساعتی تا ۲۴ ساعت. صف در پایگاه‌داده است:

```ini
[Unit]
Description=Vumelk CRM outbound worker
After=network.target postgresql.service

[Service]
User=www-data
WorkingDirectory=/srv/crm
ExecStart=/srv/crm/.venv/bin/python manage.py vumelk_worker
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

سرویس ویس (`stt/`) طبق `docs/voice.md` با `stt/vumelk-stt.service` نصب می‌شود.

```bash
systemctl daemon-reload
systemctl enable --now crm crm-worker vumelk-stt
```

صف در `/admin/` زیر «صف ارسال به ویوملک» دیده می‌شود. اگر worker خاموش باشد، `sync_vumelk` هر ۲ دقیقه کارهای عقب‌افتاده را می‌فرستد.

## ۳. Nginx

`/etc/nginx/sites-available/crm`:

```nginx
server {
    server_name crm.vumelk.ir;
    client_max_body_size 25m;
    server_tokens off;

    # عکس‌های ملک عمومی‌اند؛ ویوملک عکس آگهی را از همین آدرس دانلود می‌کند.
    location /media/ {
        alias /srv/crm/media/;
        add_header X-Content-Type-Options nosniff;
    }

    # مدارک ملک (سند، قرارداد) فقط بعد از بررسی دسترسی در Django و با X-Accel-Redirect.
    # internal یعنی از بیرون مستقیم باز نمی‌شود. DJANGO_PRIVATE_INTERNAL_URL=/_private/
    location /_private/ {
        internal;
        alias /srv/crm/private/;
    }

    location / {
        proxy_pass http://127.0.0.1:8001;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_read_timeout 300s;
    }

    listen 80;
}
```

```bash
ln -s /etc/nginx/sites-available/crm /etc/nginx/sites-enabled/ && nginx -t && systemctl reload nginx
certbot --nginx -d crm.vumelk.ir     # گواهی و هدایت 80 به 443
```

فایل‌های static را WhiteNoise سرو می‌کند. PWA و نصب روی گوشی فقط روی HTTPS کار می‌کند.

**دمو پیش از آماده شدن ویوملک:** اگر CRM با `VUMELK_MODE=mock` روی این سرور بالا می‌آید، کل `location /` را پشت رمز (`auth_basic`) یا فهرست IP (`allow ...; deny all;`) بگذارید. در حالت mock صفحه‌ی ورود فهرست اعضای دمو را نشان می‌دهد و کد ورود ثابت است.

## ۴. Cron

`crontab -u www-data -e`:

```cron
*/2  * * * * cd /srv/crm && .venv/bin/python manage.py sync_vumelk
*/10 * * * * cd /srv/crm && .venv/bin/python manage.py send_reminders
*/10 * * * * cd /srv/crm && .venv/bin/python manage.py billing_tick
```

`billing_tick` وضعیت اشتراک‌ها (پایان دوره‌ی آزمایشی، مهلت، تمدید) را جلو می‌برد و پرداخت‌های نامعلوم را با درگاه و کیف پول تطبیق می‌دهد (`docs/billing.md`).

## ۵. پشتیبان

روزانه، `/etc/cron.daily/crm-backup`:

```bash
#!/bin/sh
set -e
d=/var/backups/crm/$(date +%F)
mkdir -p "$d"
sudo -u postgres pg_dump -Fc vumelk_crm > "$d/db.dump"
tar -C /srv/crm -czf "$d/files.tgz" media private
find /var/backups/crm -maxdepth 1 -type d -mtime +14 -exec rm -rf {} +
```

نسخه‌ها را روزانه به جای دیگری هم بفرستید (snapshot سرور یا فضای ذخیره‌ی جدا). `.env`، به‌خصوص `CRM_SECRETS_KEY`، جدا از این پشتیبان نگهداری شود؛ بدون آن کلیدهای ذخیره‌شده در دیتابیس باز نمی‌شوند. بازگردانی را دست‌کم یک بار روی سرور دیگری امتحان کنید (`pg_restore -d vumelk_crm db.dump`).

## ۶. پیش از راه‌اندازی

- [ ] مسیرهای ورود مشترک در Laravel آماده‌اند (`/sso/authorize`، `/integration/sso/exchange`، `introspect` و `revoke`؛ `docs/vumelk-sso.md`). آدرس بازگشت CRM در Laravel برابر `https://crm.vumelk.ir/accounts/sso/callback/` است.
- [ ] `VUMELK_API_TOKEN` (توکن `crm-integration`) پر شده است و مسیرهای `/integration/*` روی Laravel آماده‌اند. یک پاسخ واقعی `GET /integration/ads` با `ad_to_fields` چک شده است.
- [ ] `VUMELK_WEBHOOK_SECRET` در هر دو طرف یکسان است. ویوملک رویدادها را به `https://crm.vumelk.ir/integrations/vumelk/webhook/` می‌فرستد.
- [ ] `CRM_BASE_URL` آدرس عمومی CRM است و `/media/` از بیرون در دسترس است.
- [ ] `/_private/` از بیرون باز نمی‌شود: `curl -I https://crm.vumelk.ir/_private/` باید `404` بدهد.
- [ ] `REDIS_URL` تنظیم شده و `redis-cli ping` پاسخ `PONG` می‌دهد.
- [ ] `manage.py load_iran_locations` یک بار اجرا شده است. این دستور باید پیش از `sync_vumelk_locations` اجرا شود.
- [ ] `manage.py sync_vumelk_locations` یک بار اجرا شده و محله‌هایی که «not in CRM» گزارش شده‌اند بررسی شده‌اند.
- [ ] `manage.py load_boundaries --regions` یک بار اجرا شده و برای هر شهر مورد نیاز `manage.py load_boundaries --city نام‌شهر`. قبلش با `--list` تعداد درخواست را با سهمیه‌ی کلید نشان بسنجید.
- [ ] `CRM_SECRETS_KEY` روی سرور تنظیم شده و نسخه‌ی پشتیبان آن جدا از دیتابیس نگهداری می‌شود.
- [ ] در پنل نشان دو کلید ساخته شده است: «کلید سرویس» برای وب‌سرویس‌ها و «کلید نقشه وب» که به دامنه‌ی `crm.vumelk.ir` محدود شده است. هر دو در `/admin/` (تنظیمات نقشه نشان) ثبت شده‌اند.
- [ ] درگاه پیامک (`SMS_BACKEND=kavenegar`، کلید، خط ارسال و قالب OTP) تنظیم شده است.
- [ ] درگاه پرداخت (`BILLING_GATEWAY_MODE=live`، `PNA_CORPORATION_PIN`) تنظیم شده و قیمت طرح‌ها در `/admin/` وارد شده است.
- [ ] برای «ثبت با ویس»، سرویس `stt/` طبق `docs/voice.md` نصب شده و `STT_URL` و `STT_TOKEN` در `.env` پر شده‌اند.
- [ ] `VUMELK_MODE=live` و `DJANGO_DEBUG=0`. در این حالت کد دمو و ابزار تغییر نقش غیرفعال است. `seed_demo` روی این سرور اجرا نشود.
- [ ] `manage.py check --deploy` با `.env` واقعی فقط هشدار `W021` (HSTS preload) می‌دهد.
