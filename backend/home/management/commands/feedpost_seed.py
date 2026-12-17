"""Make the four first home-post drafts (owner-approved texts). They still wait for the owner's yes in @Chamedoon_adminyar_bot.

    python manage.py feedpost_seed [--dry-run]
"""

from __future__ import annotations

from django.core.management.base import BaseCommand
from django.db import transaction

from home.feedposts import first


class Command(BaseCommand):
    help = "Create the first home-post drafts (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Build the drafts, print them, roll everything back.")

    def handle(self, *args, **options):
        with transaction.atomic():
            made = first.seed()
            for post in made:
                self.stdout.write(f"#{post.pk} {post.channel.username} {post.kind} v{post.version} {post.hour}:00 send_after={post.send_after:%Y-%m-%d %H:%M} homes={post.listing_ids}")
            if not made:
                self.stdout.write("nothing to make")
            if options["dry_run"]:
                transaction.set_rollback(True)
