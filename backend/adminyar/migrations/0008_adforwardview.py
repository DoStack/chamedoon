"""Views of the forwarded channel post before and after each ad forward (1, 6, 24, 72 h). Additive. Pulse's read-only role gets SELECT."""

import django.db.models.deletion
from django.db import migrations, models

TABLE = "adminyar_adforwardview"


def _role_exists(cursor) -> bool:
    cursor.execute("select 1 from pg_roles where rolname = 'pulse_ro'")
    return cursor.fetchone() is not None


def grant(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        if _role_exists(cursor):
            cursor.execute(f"GRANT SELECT ON {TABLE} TO pulse_ro")


def revoke(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        if _role_exists(cursor):
            cursor.execute(f"REVOKE SELECT ON {TABLE} FROM pulse_ro")


class Migration(migrations.Migration):
    dependencies = [("adminyar", "0007_ad_groups_reactivate")]
    operations = [
        migrations.CreateModel(
            name="AdForwardView",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("stage", models.CharField(max_length=8)),
                ("views", models.PositiveIntegerField(blank=True, null=True)),
                ("forwards", models.PositiveIntegerField(blank=True, null=True, help_text="Telegram's public forward counter of the post, when it shows one.")),
                ("error", models.CharField(blank=True, max_length=60)),
                ("taken_at", models.DateTimeField(auto_now_add=True)),
                ("ad_forward", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="view_stages", to="adminyar.adforward")),
            ],
        ),
        migrations.AddConstraint(
            model_name="adforwardview",
            constraint=models.UniqueConstraint(fields=("ad_forward", "stage"), name="adminyar_adforwardview_stage"),
        ),
        migrations.RunPython(grant, revoke),
    ]
