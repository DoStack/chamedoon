"""Exact pins (home.geo): look at offers not looked at yet. The housing job does a few a run; --backfill does them all."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand

from home.geo import locate_pending, pending


class Command(BaseCommand):
    help = "Find the exact spot of offers whose post gives a street number or a full postcode."

    def add_arguments(self, parser):
        parser.add_argument("--backfill", action="store_true", help="Every offer not looked at yet, in batches, until none is left.")
        parser.add_argument("--limit", type=int, default=15, help="Offers per batch.")
        parser.add_argument("--recheck", action="store_true", help="Look again at live offers, pinned or not (clears geo_checked_at first).")

    def handle(self, *args, backfill: bool = False, limit: int = 15, recheck: bool = False, **options):
        if recheck:
            from home.models import HomeListing, ListingKind, ListingStatus

            cleared = HomeListing.objects.filter(kind=ListingKind.OFFER, status=ListingStatus.ACTIVE).update(geo_checked_at=None)
            self.stdout.write(f"cleared {cleared}")
        total = {"checked": 0, "pinned": 0, "failed": 0, "batches": 0}
        while True:
            out = locate_pending(limit=max(1, limit))
            total["batches"] += 1
            for key in ("checked", "pinned", "failed"):
                total[key] += out[key]
            self.stdout.write(json.dumps(out))
            if not backfill or out["checked"] == 0:
                break
        total["left"] = pending().count()
        self.stdout.write(json.dumps(total))
