"""AgentEvent table and the agent_activity view (rebuilt again after every migrate, see activity.view)."""

from django.db import migrations, models


def build_view(apps, schema_editor):
    from activity import view

    view.rebuild(schema_editor.connection)


def drop_view(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("drop view if exists agent_activity")


class Migration(migrations.Migration):
    initial = True
    dependencies = [
        ("outreach", "0018_groupevent_judge"),
        ("adminyar", "0010_forward_stay_checks"),
        ("home", "0054_pulse_ro_feed_posts_on"),
    ]
    operations = [
        migrations.CreateModel(
            name="AgentEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("ts", models.DateTimeField(db_index=True, help_text="When it happened (the agent's clock).")),
                ("agent", models.CharField(choices=[("dm", "Direct messages"), ("adlane", "Ad groups"), ("group_scout", "Group Scout"), ("source_scout", "Source Scout"), ("home_posts", "Home posts"), ("crawl", "Crawl"), ("instagram", "Instagram"), ("host_health", "Host health")], db_index=True, max_length=16)),
                ("actor", models.CharField(blank=True, help_text="Account, bot or host that did it.", max_length=64)),
                ("action", models.CharField(max_length=32)),
                ("target_kind", models.CharField(blank=True, max_length=16)),
                ("target_id", models.CharField(blank=True, max_length=64)),
                ("target_label", models.CharField(blank=True, max_length=160)),
                ("outcome", models.CharField(db_index=True, max_length=16)),
                ("metrics", models.JSONField(blank=True, default=dict)),
                ("link", models.CharField(blank=True, max_length=300)),
                ("reason", models.CharField(blank=True, max_length=500)),
                ("ext_id", models.CharField(blank=True, help_text="Sender's own id, so a resent event is stored once.", max_length=80)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "ordering": ["-ts", "-id"],
                "indexes": [models.Index(fields=["agent", "ts"], name="activity_agent_ts_idx")],
                "constraints": [models.UniqueConstraint(condition=models.Q(("ext_id", ""), _negated=True), fields=("agent", "ext_id"), name="activity_event_once")],
            },
        ),
        migrations.RunPython(build_view, drop_view),
    ]
