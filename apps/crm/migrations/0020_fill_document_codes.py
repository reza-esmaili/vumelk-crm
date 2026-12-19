"""Writes down the codes the CRM used to compute from the id, so every
existing document keeps its code, and sets each agency's counters to the
last number it has used."""
from django.db import migrations

# kind: (model, prefix before the number, offset added to the id, zero padding)
OLD = {
    "property": ("Property", "F-", 2040, 0),
    "demand": ("Demand", "D-", 86, 3),
    "case": ("Case", "C-", 299, 0),
    "contract": ("Contract", "K-", 0, 0),
    "contact": ("Contact", "P", 100, 0),
    "lead": ("Lead", "L", 899, 0),
}


def fill(apps, schema_editor):
    Counter = apps.get_model("crm", "CodeCounter")
    for kind, (name, prefix, offset, pad) in OLD.items():
        model = apps.get_model("crm", name)
        last = {}
        for row in model.objects.filter(code="").only("pk", "agency_id").iterator():
            n = offset + row.pk
            model.objects.filter(pk=row.pk).update(code=prefix + str(n).zfill(pad))
            last[row.agency_id] = max(last.get(row.agency_id, 0), n)
        for agency_id, n in last.items():
            Counter.objects.update_or_create(agency_id=agency_id, kind=kind, scope=prefix, defaults={"last": n})


class Migration(migrations.Migration):
    dependencies = [("crm", "0019_document_codes")]
    operations = [migrations.RunPython(fill, migrations.RunPython.noop)]
