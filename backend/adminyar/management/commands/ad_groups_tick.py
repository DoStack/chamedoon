"""Ad lane housekeeping, from cron every 30 min: plan today's forwards, decide the winner, tell Mohammad if the lane sits stopped.
The forwards themselves are sent by the outreach worker (monis) when it asks the backend for a task."""

from django.core.management.base import BaseCommand

from adminyar.adgroups import plan, results, winner
from adminyar.models import AdLaneState


class Command(BaseCommand):
    help = "Plan the day, decide the winner, watch the stop state."

    def handle(self, *args, **options):
        if not AdLaneState.load().enabled:
            self.stdout.write("ad lane is off")
            return
        made = plan.plan_day()
        self.stdout.write(f"planned {len(made)} forwards; winner: {winner.decide()}; watch: {results.watch() or 'ok'}")
