from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("main", "0002_alter_agentprofile_grade"),
        ("leads", "0010_lead_is_assignable"),
    ]

    operations = [
        migrations.AddField(
            model_name="assignmentrule",
            name="fallback_grade",
            field=models.CharField(
                blank=True,
                choices=[
                    ("G1_WFO", "G1 (WFO)"),
                    ("G1_WFH", "G1 (WFH)"),
                    ("G2", "G2"),
                    ("GR", "GR"),
                ],
                db_index=True,
                max_length=10,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="assignmentrule",
            name="rollover_grade",
            field=models.CharField(
                blank=True,
                choices=[
                    ("G1_WFO", "G1 (WFO)"),
                    ("G1_WFH", "G1 (WFH)"),
                    ("G2", "G2"),
                    ("GR", "GR"),
                ],
                max_length=10,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="assignmentrule",
            name="rollover_make_unassignable",
            field=models.BooleanField(default=False),
        ),
        migrations.AlterField(
            model_name="assignmentrule",
            name="grade",
            field=models.CharField(
                choices=[
                    ("G1_WFO", "G1 (WFO)"),
                    ("G1_WFH", "G1 (WFH)"),
                    ("G2", "G2"),
                    ("GR", "GR"),
                ],
                db_index=True,
                max_length=10,
            ),
        ),
        migrations.AlterModelOptions(
            name="assignmentrule",
            options={"ordering": ("id",)},
        ),
        migrations.RemoveConstraint(
            model_name="assignmentrule",
            name="leads_assignment_rule_grade_priority_uniq",
        ),
        migrations.RemoveIndex(
            model_name="assignmentrule",
            name="leads_assig_grade_eb867f_idx",
        ),
        migrations.AddIndex(
            model_name="assignmentrule",
            index=models.Index(fields=["grade", "is_active"], name="leads_assig_grade_d8f647_idx"),
        ),
        migrations.RunSQL(
            sql="""
                UPDATE leads_assignmentrule SET grade='G1_WFO' WHERE grade='G1';
                UPDATE leads_assignmentrule SET grade='GR' WHERE grade='G3';
            """,
            reverse_sql="""
                UPDATE leads_assignmentrule SET grade='G1' WHERE grade='G1_WFO';
                UPDATE leads_assignmentrule SET grade='G3' WHERE grade='GR';
            """,
        ),
    ]
