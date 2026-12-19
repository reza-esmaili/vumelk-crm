import django.db.models.deletion
from django.db import migrations, models


def fill_city(apps, schema_editor):
    Miss = apps.get_model("crm", "BoundaryMiss")
    for m in Miss.objects.select_related("boundary"):
        m.city_id = m.boundary.city_id
        m.save(update_fields=["city"])
    Miss.objects.filter(city=None).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("crm", "0014_boundary_miss"),
    ]

    operations = [
        migrations.AddField(
            model_name="boundarymiss",
            name="city",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name="boundary_misses", to="crm.city"),
        ),
        migrations.AddField(
            model_name="boundarymiss",
            name="neshan_city",
            field=models.CharField(blank=True, max_length=60, verbose_name="شهر نشان"),
        ),
        migrations.AlterField(
            model_name="boundarymiss",
            name="boundary",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="misses", to="crm.boundary"),
        ),
        migrations.AlterField(
            model_name="boundarymiss",
            name="name",
            field=models.CharField(blank=True, max_length=120, verbose_name="نام نشان"),
        ),
        migrations.RunPython(fill_city, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="boundarymiss",
            name="city",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="boundary_misses", to="crm.city"),
        ),
    ]
