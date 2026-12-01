"""A/B of the second message: glass-button card (inline) against plain link, per variant. Read-only."""

from __future__ import annotations

from django.core.management.base import BaseCommand

from home.inline_buttons import VARIANTS, inline_report

COLUMNS = ("conversations", "sent", "tapped", "opened", "bot_start", "active")


def rate(part: int, whole: int) -> str:
    return f"{100 * part / whole:.0f}%" if whole else "-"


class Command(BaseCommand):
    help = "Glass-button cards against plain links: sent, tapped, opened, bot start, active, by variant."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--days", type=int, default=7, help="Conversations assigned in the last N days (7).")

    def handle(self, *args, **options) -> None:
        rows = inline_report(options["days"])
        self.stdout.write(f"Last {options['days']} day(s). Rates are of sent. 'tapped' counts the card's own buttons (inline only).")
        self.stdout.write("variant  " + "  ".join(f"{name:>13}" for name in COLUMNS))
        for variant in VARIANTS:
            row = rows[variant]
            cells = []
            for name in COLUMNS:
                value = row[name]
                cells.append(f"{value:>6} {rate(value, row['sent']):>6}" if name not in {"conversations", "sent"} else f"{value:>13}")
            self.stdout.write(f"{variant:<8} " + "  ".join(cells))
