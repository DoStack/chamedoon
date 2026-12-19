"""Sunday 04:00 Toronto: scorecards, judge, diagnose, start safe A/B changes. `--no-judge` / `--no-changes` for a numbers-only run."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand

from evaluator.run import run_week


class Command(BaseCommand):
    help = __doc__.splitlines()[0]

    def add_arguments(self, parser):
        parser.add_argument("--no-judge", action="store_true")
        parser.add_argument("--no-changes", action="store_true")

    def handle(self, *args, **options):
        report = run_week(use_judge=not options["no_judge"], use_changes=not options["no_changes"])
        self.stdout.write(json.dumps(report, default=str))
