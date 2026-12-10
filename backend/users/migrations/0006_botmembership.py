import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


def backfill_blocked(apps, schema_editor):
    """A housing alert that came back «blocked» means the person blocked the housing bot. One row per person, at the
    last such send, unless they started the housing bot again after it."""
    HomeAlertSent = apps.get_model("home", "HomeAlertSent")
    BotStart = apps.get_model("users", "BotStart")
    BotMembership = apps.get_model("users", "BotMembership")
    User = apps.get_model("users", "User")
    last = (
        HomeAlertSent.objects.filter(status="blocked", telegram_user_id__isnull=False)
        .values("telegram_user_id")
        .annotate(at=models.Max("sent_at"))
    )
    for row in last.iterator():
        tg, at = row["telegram_user_id"], row["at"]
        if not tg or at is None:
            continue
        user = User.objects.filter(telegram_user_id=tg).first()
        if user is not None and BotStart.objects.filter(user=user, bot="housing", started_at__gt=at).exists():
            continue
        BotMembership.objects.get_or_create(
            telegram_user_id=tg, bot="housing", defaults={"user": user, "status": "blocked", "changed_at": at, "via": "backfill"}
        )


class Migration(migrations.Migration):

    dependencies = [
        ("users", "0005_botstart_bot_source_user_is_team"),
        ("home", "0050_price_check"),
    ]

    operations = [
        migrations.CreateModel(
            name="BotMembership",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("telegram_user_id", models.BigIntegerField(db_index=True)),
                ("bot", models.CharField(choices=[("courier", "Courier bot"), ("housing", "Housing bot")], db_index=True, max_length=8)),
                ("status", models.CharField(choices=[("member", "Can be messaged"), ("blocked", "Blocked the bot")], db_index=True, max_length=8)),
                ("changed_at", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ("via", models.CharField(default="update", help_text="update (Telegram my_chat_member) or backfill.", max_length=8)),
                (
                    "user",
                    models.ForeignKey(
                        blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="bot_memberships", to="users.user"
                    ),
                ),
            ],
            options={"ordering": ["-changed_at"]},
        ),
        migrations.AddConstraint(
            model_name="botmembership",
            constraint=models.UniqueConstraint(fields=("telegram_user_id", "bot"), name="bot_membership_once"),
        ),
        migrations.RunPython(backfill_blocked, migrations.RunPython.noop),
    ]
