# CRM ویوملک (crm.vumelk.ir)

CRM مشاوران و آژانس‌های املاک ویوملک با Python و Django. کنار پلتفرم اصلی ویوملک روی زیردامنه‌ی `crm.vumelk.ir`
اجرا می‌شود و از راه API و Webhook به آن وصل است: مخاطب، فایل ملک و متقاضی، پرونده، تقویم، قرارداد و گزارش.

## اجرای محلی (توسعه)

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo          # داده‌ی نمونه، فقط برای توسعه
python manage.py runserver
```

با `DJANGO_DEBUG=1` ورود ویوملک شبیه‌سازی می‌شود (`VUMELK_MODE=mock`).

آزمون‌ها:

```bash
python manage.py test
```

## اجرا با Docker

```bash
cp .env.docker.example .env         # مقدارها را پر کنید
docker compose up -d --build
```

سرویس‌ها: `web`، `worker`، `cron`، `db`، `redis`؛ و با profile: `voice` (تبدیل ویس به متن)، `proxy` یا `edge` (nginx).
تنظیم‌ها و توضیح هر متغیر در `.env.docker.example` آمده است.

تا وقتی ورود مشترک ویوملک آماده نیست، `CRM_AUTH_MODE=local` ورود با موبایل و رمز را فعال می‌کند. آژانس و مدیر آن:

```bash
docker compose exec web python manage.py crm_agency --name "نام آژانس" --manager "نام مدیر" --mobile 09xxxxxxxxx
```

پشتیبان شبانه: `docker/backup.sh` (پایگاه داده و فایل‌های بارگذاری‌شده).
