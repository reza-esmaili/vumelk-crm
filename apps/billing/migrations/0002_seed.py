from django.db import migrations

PLANS = [
    ("ماهانه", "monthly", 30, 1),
    ("سه‌ماهه", "quarterly", 90, 2),
    ("شش‌ماهه", "half-year", 180, 3),
    ("سالانه", "yearly", 365, 4),
]


def seed(apps, schema_editor):
    apps.get_model("billing", "BillingConfig").objects.get_or_create(pk=1)
    Plan = apps.get_model("billing", "Plan")
    for name, code, days, order in PLANS:
        # inactive until a price is set in the admin
        Plan.objects.get_or_create(code=code, defaults={
            "name": name, "duration_days": days, "price": 0, "max_agents": 5, "max_secretaries": 1,
            "is_active": False, "sort_order": order, "description": ""})


class Migration(migrations.Migration):
    dependencies = [("billing", "0001_initial")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
