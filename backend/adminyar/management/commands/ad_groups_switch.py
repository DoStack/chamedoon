"""Switch the ad lane on or off (the same switch the admin has)."""

from django.core.management.base import BaseCommand

from adminyar.models import AdLaneState


class Command(BaseCommand):
    help = "ad_groups_switch on|off"

    def add_arguments(self, parser):
        parser.add_argument("state", choices=["on", "off"])

    def handle(self, *args, **options):
        state = AdLaneState.load()
        state.enabled = options["state"] == "on"
        state.save(update_fields=["enabled"])
        self.stdout.write(f"ad lane {'on' if state.enabled else 'off'}")
