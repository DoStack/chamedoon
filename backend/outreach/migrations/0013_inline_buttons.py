# Additive only: inline «glass button» cards (home/inline_buttons.py). Every new column is nullable or has a default.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("home", "0039_listing_owner_claim_stats"),
        ("outreach", "0012_message_sent_by"),
    ]

    operations = [
        migrations.AddField(
            model_name="outreachsettings",
            name="inline_buttons_enabled",
            field=models.BooleanField(
                default=False,
                db_default=False,
                help_text="Second message after a reply as a card with buttons (the housing bot's inline mode), for the A/B share below. Off: plain links as before.",
            ),
        ),
        migrations.AddField(
            model_name="outreachsettings",
            name="inline_buttons_share",
            field=models.PositiveSmallIntegerField(
                default=50,
                db_default=50,
                help_text="Percent of new conversations that get the card (the rest get the plain link). Decided once per conversation.",
            ),
        ),
        migrations.AddField(
            model_name="outreachaccount",
            name="telegram_user_id",
            field=models.BigIntegerField(
                blank=True,
                null=True,
                unique=True,
                help_text="This account's own Telegram id, reported by the worker. Only these ids get the housing bot's inline cards.",
            ),
        ),
        migrations.AddField(
            model_name="outreachconversation",
            name="inline_variant",
            field=models.CharField(
                blank=True, default="", db_default="", max_length=8, help_text="A/B of the second message: inline (card with buttons) or plain (link). Decided once."
            ),
        ),
        migrations.AddField(
            model_name="outreachconversation",
            name="inline_variant_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.CreateModel(
            name="OutreachInlineCard",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(help_text="seeker (their matches) or poster (their own ad).", max_length=8)),
                ("listing_ids", models.JSONField(blank=True, default=list, help_text="The listings the card shows, in order.")),
                (
                    "token",
                    models.CharField(help_text="Rides in the buttons' links (src-ib-<token>, start=ib<token>).", max_length=16, unique=True),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[("queued", "Waiting for the worker"), ("sending", "Handed to the worker"), ("sent", "Sent"), ("failed", "Failed")],
                        db_index=True,
                        default="queued",
                        max_length=8,
                    ),
                ),
                ("attempts", models.PositiveSmallIntegerField(default=0)),
                ("claimed_at", models.DateTimeField(blank=True, null=True)),
                ("sent_at", models.DateTimeField(blank=True, db_index=True, null=True)),
                ("chosen_at", models.DateTimeField(blank=True, help_text="Telegram's chosen-inline-result feedback, when on.", null=True)),
                (
                    "tapped_at",
                    models.DateTimeField(blank=True, help_text="First tap on one of its buttons (Mini App open or bot start).", null=True),
                ),
                ("error", models.CharField(blank=True, max_length=64)),
                ("telegram_message_id", models.BigIntegerField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                (
                    "account",
                    models.ForeignKey(
                        blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="outreach.outreachaccount"
                    ),
                ),
                (
                    "conversation",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="inline_cards", to="outreach.outreachconversation"
                    ),
                ),
                (
                    "listing",
                    models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to="home.homelisting"),
                ),
            ],
            options={"ordering": ["-created_at"]},
        ),
    ]
