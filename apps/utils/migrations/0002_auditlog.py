from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("auditlog", "0001_initial"),
        ("utils", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="AuditLog",
            fields=[],
            options={
                "verbose_name": "Audit Log",
                "verbose_name_plural": "Audit Logs",
                "proxy": True,
                "indexes": [],
                "constraints": [],
            },
            bases=("auditlog.logentry",),
        ),
    ]
