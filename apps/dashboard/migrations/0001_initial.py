from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="DashboardLayout",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("layout_json", models.JSONField(default=list, help_text="GridStack positions [{id,x,y,w,h}, ...]")),
                ("widget_visibility", models.JSONField(default=dict, help_text="{widget_key: bool}")),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "user",
                    models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="dashboard_layout", to=settings.AUTH_USER_MODEL),
                ),
            ],
            options={
                "verbose_name": "Dashboard Layout",
                "verbose_name_plural": "Dashboard Layouts",
            },
        ),
    ]
