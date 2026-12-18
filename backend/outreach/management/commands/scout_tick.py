"""One round of the Chamedoon source scout (run every 15 minutes by cron on the VPS).

Judges candidates that were read, starts trials inside the caps, decides finished trials, retires dead sources, rechecks old off ones
and runs the daily web research and the weekly learning. The Telegram work (search, read, join) is done by the outreach worker
through the group-agent API; this command never touches Telegram. A judge endpoint failure pauses the scout and logs; crawl and review go on.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand
from django.utils import timezone

from outreach.models import OutreachSettings
from outreach.scout import caps, judge, learn, trial


class Command(BaseCommand):
    help = __doc__.splitlines()[0]

    def handle(self, *args, **options):
        at = timezone.now()
        row = OutreachSettings.load()
        why = caps.paused(row, at)
        if why:
            self.stdout.write(f"scout idle: {why}")
            return
        out: dict[str, object] = {}
        outcomes = []
        for candidate in judge.pending(row):
            result = judge.judge(candidate, row, at)
            outcomes.append(result)
            if result == "paused":
                break
        out["judged"] = len(outcomes)
        row = OutreachSettings.load()
        if not caps.paused(row, at):
            out["trials_started"] = trial.start_due(row, at)
            out["decided"] = trial.decide_due(row, at)
            out["retired"] = trial.retire_dead(row, at)
            out["rechecked"] = trial.recheck_due(at)
            out["web_found"] = learn.web_research(row, at)
            matrix = learn.rebuild_matrix(row, at)
            out["matrix"] = matrix.version if matrix else None
        self.stdout.write(f"scout tick: {out}")
