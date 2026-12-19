import django.db.models.deletion
from django.db import migrations, models

from apps.integrations.vumelk import norm_name


def loose(name):
    return norm_name(name).translate(str.maketrans({"آ": "ا", "أ": "ا", "إ": "ا", "ئ": "ی", "ؤ": "و", "ء": None, " ": None}))


def counties_from_text(apps, schema_editor):
    """Turns the county written beside each city and village into one row per
    county of a province, and gives each county its town."""
    County = apps.get_model("crm", "County")
    City = apps.get_model("crm", "City")
    Village = apps.get_model("crm", "Village")
    found = {}

    def county(prov_id, name):
        name = (name or "").removeprefix("شهرستان").strip()[:60]
        if not name:
            return None
        key = (prov_id, loose(name))
        if key not in found:
            found[key] = County.objects.create(province_id=prov_id, name=name)
        return found[key]

    for c in City.objects.all():
        row = county(c.province_id, c.county_text)
        if row:
            City.objects.filter(pk=c.pk).update(county_id=row.pk)
    for v in Village.objects.select_related("city"):
        row = county(v.city.province_id, v.county_text)
        if row:
            Village.objects.filter(pk=v.pk).update(county_id=row.pk)
    for row in found.values():
        cities = list(City.objects.filter(province_id=row.province_id))
        seat = next((c for c in cities if loose(c.name) == loose(row.name)), None) or \
            next((c for c in cities if c.county_id == row.pk), None)
        if seat:
            County.objects.filter(pk=row.pk).update(seat_id=seat.pk)


class Migration(migrations.Migration):

    dependencies = [
        ("crm", "0017_city_known_as"),
    ]

    operations = [
        migrations.CreateModel(
            name="County",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=60)),
                ("vumelk_id", models.PositiveIntegerField(blank=True, null=True, unique=True, verbose_name="شناسه شهرستان در ویوملک")),
                ("province", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="counties", to="crm.province")),
                ("seat", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+",
                                           to="crm.city", verbose_name="مرکز شهرستان")),
            ],
            options={"verbose_name_plural": "counties", "ordering": ["province_id", "name"], "unique_together": {("province", "name")}},
        ),
        migrations.RenameField("city", "county", "county_text"),
        migrations.RenameField("village", "county", "county_text"),
        migrations.AddField("city", "county", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                                                related_name="cities", to="crm.county", verbose_name="شهرستان")),
        migrations.AddField("village", "county", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                                                   related_name="villages", to="crm.county", verbose_name="شهرستان")),
        migrations.RunPython(counties_from_text, migrations.RunPython.noop),
        migrations.RemoveField("city", "county_text"),
        migrations.RemoveField("village", "county_text"),
        migrations.RemoveField("neighborhood", "x"),
        migrations.RemoveField("neighborhood", "y"),
    ]
