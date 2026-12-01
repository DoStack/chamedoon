"""The outreach funnel of the 2026-12-01 review: sent, replied, opened, bot, member, joined, active, returned.

    python manage.py outreach_funnel --since 2026-11-05
    python manage.py outreach_funnel --since 2026-11-05 --by kind      # account | kind | segment | source | variant | city

Reads only: on Postgres the whole run is one READ ONLY transaction. Column meanings: outreach/review_funnel.py.
"""

from __future__ import annotations

from datetime import datetime, time
from datetime import timezone as dt_timezone

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from outreach import review_funnel


class Command(BaseCommand):
    help = "Print the outreach funnel (sent → replied → opened → bot → member → joined → active → returned), read-only."

    def add_arguments(self, parser):
        parser.add_argument("--since", required=True, help="First DMs sent on or after this day (UTC), YYYY-MM-DD.")
        parser.add_argument("--by", default="account", choices=review_funnel.BY, help="Split rows by this field.")

    def handle(self, *args, **options):
        try:
            day = datetime.strptime(options["since"], "%Y-%m-%d").date()
        except ValueError as error:
            raise CommandError("--since must be YYYY-MM-DD") from error
        since = datetime.combine(day, time.min, tzinfo=dt_timezone.utc)
        with transaction.atomic():
            if connection.vendor == "postgresql":
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION READ ONLY")
            data = review_funnel.rows(since=since, by=options["by"])
        if not data:
            self.stdout.write(f"No first DMs sent since {day}.")
            return
        self.stdout.write(f"Outreach funnel, first DMs sent since {day} (UTC), by {options['by']}:")
        self.stdout.write(review_funnel.table(data, options["by"]))
        self.stdout.write("joined: channel admin log, archived only since 2026-12-01. active: alert/own ad or reveal/save/search/upload.")
