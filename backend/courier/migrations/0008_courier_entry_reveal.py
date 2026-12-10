import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("courier", "0007_courier_v4_switches"),
        ("item_requests", "0019_seed_courier_channels"),
        ("users", "0006_botmembership"),
    ]

    operations = [
        migrations.CreateModel(
            name="CourierEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("telegram_user_id", models.BigIntegerField(blank=True, db_index=True, null=True)),
                ("start_param", models.CharField(blank=True, max_length=64)),
                ("source", models.CharField(db_index=True, help_text="home.entry.source_of: board, courier, site-<page>, direct...", max_length=32)),
                ("bot", models.CharField(blank=True, default="courier", help_text="The bot that signed the launch: courier or housing.", max_length=8)),
                ("surface", models.CharField(blank=True, default="app", help_text="app (the React Mini App) or legacy (the template pages).", max_length=8)),
                ("first_open", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
            ],
            options={
                "ordering": ["-created_at"],
                "indexes": [models.Index(fields=["telegram_user_id", "created_at"], name="courier_entry_user_idx")],
            },
        ),
        migrations.CreateModel(
            name="CourierContactReveal",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("via", models.CharField(default="app", max_length=8)),
                ("day", models.DateField()),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                (
                    "request",
                    models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="courier_reveals", to="item_requests.itemrequest"),
                ),
                (
                    "user",
                    models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="courier_reveals", to="users.user"),
                ),
            ],
            options={
                "indexes": [models.Index(fields=["user", "day"], name="courier_reveal_user_day")],
                "constraints": [models.UniqueConstraint(fields=("user", "request", "day"), name="courier_reveal_user_request_day")],
            },
        ),
    ]
