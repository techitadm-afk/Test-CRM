from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("leads", "0011_assignmentrule_grade_fallback_rollover"),
    ]

    operations = [
        migrations.RunSQL(
            sql="""
                ALTER TABLE leads_lead
                ALTER COLUMN is_assignable SET DEFAULT TRUE;
                UPDATE leads_lead
                SET is_assignable = TRUE
                WHERE is_assignable IS NULL;
            """,
            reverse_sql="""
                ALTER TABLE leads_lead
                ALTER COLUMN is_assignable DROP DEFAULT;
            """,
        ),
        migrations.AlterField(
            model_name="lead",
            name="is_assignable",
            field=models.BooleanField(db_default=True, db_index=True, default=True),
        ),
    ]
