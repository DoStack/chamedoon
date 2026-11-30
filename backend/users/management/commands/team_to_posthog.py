"""Set the PostHog person property is_team=true on every team account (users.team), so cohort 689777 leaves them out.

New entries set it on their own (home.entry); run this once after deploy and whenever the team changes.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Send is_team=true to PostHog for every team Telegram id. Writes nothing to the database."

    def handle(self, *args, **options):
        import telemetry
        from users.team import team_ids

        ids = sorted(team_ids())
        for telegram_id in ids:
            telemetry.capture("team_flag", telegram_id=telegram_id, source="api", person={"is_team": True})
        telemetry.flush(10)
        self.stdout.write(f"is_team sent for {len(ids)} team accounts (telemetry {'on' if telemetry.enabled() else 'off'}).")
