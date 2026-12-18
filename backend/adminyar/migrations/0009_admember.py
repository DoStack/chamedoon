"""Which outreach account is a member of which ad group (join + failover). Additive: one new table. Pulse's read-only role gets SELECT."""

import django.db.models.deletion
from django.db import migrations, models

TABLE = "adminyar_admember"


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
    dependencies = [("adminyar", "0008_adforwardview")]
    operations = [
        migrations.CreateModel(
            name="AdMember",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("account", models.CharField(max_length=32)),
                ("state", models.CharField(default="pending", help_text="pending, member, banned, no_write, private, request_sent, full, flood, left, error", max_length=16)),
                ("can_write", models.BooleanField(default=False)),
                ("tried_at", models.DateTimeField(blank=True, help_text="Last join attempt.", null=True)),
                ("joined_at", models.DateTimeField(blank=True, null=True)),
                ("until", models.DateTimeField(blank=True, help_text="Not tried again before this.", null=True)),
                ("error", models.CharField(blank=True, max_length=120)),
                ("group", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="members", to="adminyar.targetgroup")),
            ],
        ),
        migrations.AddConstraint(
            model_name="admember",
            constraint=models.UniqueConstraint(fields=("group", "account"), name="adminyar_admember_once"),
        ),
        migrations.RunPython(grant, revoke),
    ]
