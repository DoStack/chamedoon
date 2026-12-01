from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from courier import flow


class Command(BaseCommand):
    help = (
        "The courier bot's front door: «What can this bot do?» text, the profile line and the menu button that opens "
        "the Mini App. Shows what it would do unless --apply is given. The description picture has no Bot API method: "
        "BotFather → Edit Bot → Edit Description Picture with docs/bot/courier-description-640x360.jpg."
    )

    def add_arguments(self, parser):
        parser.add_argument("--url", default="", help="The Mini App's https address for the menu button, e.g. https://chamedoon.example/app/.")
        parser.add_argument("--apply", action="store_true", help="Really call Telegram.")

    def handle(self, *args, **options):
        from notifications.telegram import call_telegram_api

        url = (options["url"] or "").strip()
        if not url.startswith("https://"):
            raise CommandError("Give the Mini App's https address with --url.")
        calls = [
            ("setMyDescription", {"description": flow.DESCRIPTION}),
            ("setMyShortDescription", {"short_description": flow.SHORT_DESCRIPTION}),
            ("setChatMenuButton", {"menu_button": {"type": "web_app", "text": flow.MENU_TEXT, "web_app": {"url": url}}}),
        ]
        for method, payload in calls:
            if not options["apply"]:
                self.stdout.write(f"{method} " + json.dumps(payload, ensure_ascii=False))
                continue
            result = call_telegram_api(method, payload)
            self.stdout.write(f"{method} {'ok' if result is not None else 'FAILED'}")
        if not options["apply"]:
            self.stdout.write("Dry run: nothing was sent. Add --apply to do it.")
