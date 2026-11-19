from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("main", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="agentprofile",
            name="grade",
            field=models.CharField(
                choices=[
                    ("G1_WFO", "G1 (WFO)"),
                    ("G1_WFH", "G1 (WFH)"),
                    ("G2", "G2"),
                    ("GR", "GR"),
                ],
                max_length=10,
            ),
        ),
        migrations.RunSQL(
            sql="""
                UPDATE main_agentprofile SET grade='G1_WFO' WHERE grade='G1';
                UPDATE main_agentprofile SET grade='GR' WHERE grade='G3';
            """,
            reverse_sql="""
                UPDATE main_agentprofile SET grade='G1' WHERE grade='G1_WFO';
                UPDATE main_agentprofile SET grade='G3' WHERE grade='GR';
            """,
        ),
    ]
