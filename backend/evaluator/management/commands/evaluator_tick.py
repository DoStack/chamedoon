"""Daily: stop rules on every running change, and the keep/rollback verdict on every change whose week is over. `--stop-all` rolls everything back."""

from __future__ import annotations

from django.core.management.base import BaseCommand

from evaluator import changes


class Command(BaseCommand):
    help = __doc__.splitlines()[0]

    def add_arguments(self, parser):
        parser.add_argument("--stop-all", action="store_true")

    def handle(self, *args, **options):
        if options["stop_all"]:
            self.stdout.write(f"rolled back {changes.stop_all()}")
            return
        self.stdout.write(str(changes.tick()))
