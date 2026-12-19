from django.core.management.base import BaseCommand

from outreach.scout import find


class Command(BaseCommand):
    help = "Add source candidates from a text file, one per line: `username city`."

    def add_arguments(self, parser):
        parser.add_argument("path")

    def handle(self, *args, **opts):
        with open(opts["path"], encoding="utf-8") as handle:
            made = find.seed_from_file(handle.read().splitlines())
        self.stdout.write(f"seeded {made}")
