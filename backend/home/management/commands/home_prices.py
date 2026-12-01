"""«سنجش قیمت»: recompute every active listing's verdict now; --calibrate also rebuilds the cut points."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand

from home.models import HomeSettings
from home.pricing import refresh_price_checks


class Command(BaseCommand):
    help = "Recompute the price check of active listings (runs in every housing job too)."

    def add_arguments(self, parser):
        parser.add_argument("--calibrate", action="store_true", help="Rebuild the cut points from an out-of-sample backtest first.")

    def handle(self, *args, calibrate: bool = False, **options):
        out = refresh_price_checks(force_calibration=calibrate)
        cal = HomeSettings.load().price_calibration or {}
        out["calibration"] = {"computed_at": cal.get("computed_at"), "mdape": cal.get("mdape"), "n": cal.get("n"), "groups": cal.get("groups")}
        self.stdout.write(json.dumps(out, indent=1, default=str))
