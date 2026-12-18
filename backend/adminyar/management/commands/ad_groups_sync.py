"""Read the ad-groups list (sheet column «قابل تبلیغ») and update TargetGroup.ad_allowed. Daily from cron; read only on the sheet."""

from django.core.management.base import BaseCommand

from adminyar.adgroups import sync


class Command(BaseCommand):
    help = "Import or refresh the ad groups from the tracker sheet (AD_GROUPS_SHEET_CSV_URL) or the seed list."

    def handle(self, *args, **options):
        result = sync.sync()
        self.stdout.write(f"ad groups: {result}")
