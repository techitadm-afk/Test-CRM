from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("leads", "0009_leadcall_call_connected"),
    ]

    operations = [
        migrations.AddField(
            model_name="lead",
            name="is_assignable",
            field=models.BooleanField(db_index=True, default=True),
        ),
    ]
