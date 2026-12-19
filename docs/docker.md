# استقرار با Docker

همه‌ی CRM با یک `docker-compose.yml` بالا می‌آید. راه دیگر، نصب مستقیم روی سرور، در `docs/deploy.md` است.

| سرویس | کار | حافظه‌ی پیش‌فرض |
|---|---|---|
| `web` | سایت (gunicorn، `--timeout 300`)؛ migrate هنگام شروع | `WEB_MEM=1536m` |
| `worker` | صف ارسال تغییرات به ویوملک | `384m` |
| `cron` | `sync_vumelk` هر ۲ دقیقه، `send_reminders` و `billing_tick` هر ۱۰ دقیقه | `384m` |
| `db` | PostgreSQL 16 | `DB_MEM=1g` |
| `redis` | کش مشترک (بدون ذخیره روی دیسک) | `192m` |
| `stt` | تبدیل ویس به متن، با `--profile voice` | `STT_MEM=2560m` |
| `nginx` | فقط با `--profile proxy`، وقتی سرور nginx دیگری ندارد | `128m` |
| `edge` | فقط با `--profile edge`، وقتی TLS روی سرور دیگری (لبه) تمام می‌شود و درخواست‌ها از شبکه‌ی داخلی می‌رسند | `128m` |

همه‌ی حدها در `.env` قابل تغییرند. سایت فقط روی `127.0.0.1:8001` در دسترس است و nginx جلوی آن قرار می‌گیرد.

## نصب

```bash
mkdir -p /srv/vumelk-crm && cd /srv/vumelk-crm        # کد پروژه اینجا (git clone)
cp .env.docker.example .env && chmod 600 .env       # مقادیر واقعی
mkdir -p data/media data/private && chown -R 1000:1000 data/media data/private
docker compose up -d --build                         # بدون ویس
docker compose --profile voice up -d --build         # با ویس (ساخت تصویر مدل را هم دانلود می‌کند)
docker compose run --rm web createsuperuser          # کاربر /admin
docker compose run --rm web load_iran_locations      # یک بار، پیش از sync_vumelk_locations
```

تصویر `stt` موقع ساخت مدل (حدود ۱٫۵ گیگابایت) را از huggingface می‌گیرد. اگر سرور به آن دسترسی ندارد، `HF_ENDPOINT` را به یک mirror بدهید.

## nginx

- **سرور nginx دارد** (مثلاً برای سایت‌های دیگر): `docker/nginx/crm-host.conf` را در `/etc/nginx/sites-available/crm` بگذارید، در `sites-enabled` لینک کنید، `nginx -t && systemctl reload nginx` و بعد `certbot --nginx -d crm.vumelk.ir`.
- **سرور nginx ندارد:** `docker compose --profile proxy up -d`. گواهی را با `certbot certonly --webroot -w /srv/vumelk-crm/data/acme -d crm.vumelk.ir` بگیرید و `fullchain.pem` و `privkey.pem` را در `data/certs/` بگذارید.
- **سرور پشت یک سرور لبه است** (TLS و دامنه روی سرور دیگری): در `.env` بگذارید `COMPOSE_PROFILES=edge`، `EDGE_BIND=<IP داخلی این سرور>:8088` و `PROXY_HOPS=2`، سپس `docker compose up -d`. روی سرور لبه برای crm.vumelk.ir یک server block با گواهی بسازید که به `http://<IP داخلی>:8088` پروکسی کند و `Host`، `X-Forwarded-Proto https` و `X-Forwarded-For` را بفرستد (`client_max_body_size 25m` و `proxy_read_timeout 300s`). پورت 8088 را فقط برای IP سرور لبه باز بگذارید.

در هر دو حالت `/_private/` داخلی است و مدارک ملک فقط بعد از بررسی دسترسی در Django فرستاده می‌شوند.

## به‌روزرسانی

```bash
cd /srv/vumelk-crm && git pull && docker compose up -d --build
```

## پشتیبان

`docker/backup.sh` دیتابیس و پوشه‌های `media` و `private` را در `/var/backups/vumelk-crm/<تاریخ>` می‌گذارد و ۱۴ روز نگه می‌دارد:

```cron
30 3 * * * /srv/vumelk-crm/docker/backup.sh >> /var/log/vumelk-crm-backup.log 2>&1
```

بازگردانی: `docker compose exec -T db pg_restore -U crm -d vumelk_crm --clean < db.dump` و باز کردن `files.tgz` در `data/`.

## دستورهای روزمره

```bash
docker compose ps                     # وضعیت و سلامت سرویس‌ها
docker compose logs -f web            # لاگ سایت
docker stats --no-stream              # مصرف منابع
docker compose run --rm web check --deploy
```
