from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("leads", "0020_alter_assignmentrule_fallback_grade_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="leadcall",
            name="remark_pending",
            field=models.BooleanField(db_index=True, default=False),
        ),
    ]
