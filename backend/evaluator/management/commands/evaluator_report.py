"""Monday 08:30 Toronto: the short Persian summary to Telegram. `--print` shows it without sending."""

from __future__ import annotations

from django.core.management.base import BaseCommand
from django.utils import timezone

from evaluator import telegram
from evaluator.run import week_key


class Command(BaseCommand):
    help = __doc__.splitlines()[0]

    def add_arguments(self, parser):
        parser.add_argument("--print", action="store_true", dest="show")

    def handle(self, *args, **options):
        self.stdout.write(telegram.text(week_key(timezone.now())) if options["show"] else telegram.send())
