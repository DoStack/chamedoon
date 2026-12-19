"""Rewrite the waiting (DRAFT / ASKED / APPROVED) home posts into the current tone.

    python manage.py feedpost_retone [--dry-run]
"""

from __future__ import annotations

from django.core.management.base import BaseCommand
from django.db import transaction

from home.feedposts import retone


class Command(BaseCommand):
    help = "Rewrite the texts of waiting home posts in the news tone (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Rewrite, print, roll everything back.")

    def handle(self, *args, **options):
        with transaction.atomic():
            done, skipped = retone.retone_waiting()
            self.stdout.write(f"rewritten: {done}")
            self.stdout.write(f"skipped (homes gone): {skipped}")
            if options["dry_run"]:
                transaction.set_rollback(True)
