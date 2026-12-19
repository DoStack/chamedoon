"""sara and saeid are held from posting in groups (until 2026-12-28 and a clean SpamBot). On 2026-12-18/19 the ad lane let them forward anyway
and Telegram answered USER_BANNED_IN_CHANNEL, which the lane read as "banned in this group": member rows went to `banned` and `ad_blocked`
got a `banned` note (five rows, three groups). That says nothing about the groups, so those marks are cleared; the rows were joined members.
Not reversible in a useful way (the ban was never real): backward does nothing."""

from django.db import migrations

HELD = ("sara", "saeid")


def forward(apps, schema_editor):
    AdMember = apps.get_model("adminyar", "AdMember")
    TargetGroup = apps.get_model("adminyar", "TargetGroup")
    AdMember.objects.filter(account__in=HELD, state="banned", error="banned in the group", joined_at__isnull=False).update(state="member", can_write=True, error="")
    for group in TargetGroup.objects.exclude(ad_blocked={}):
        blocked = dict(group.ad_blocked or {})
        kept = {a: n for a, n in blocked.items() if not (a in HELD and str(n).endswith(":banned"))}
        if kept != blocked:
            group.ad_blocked = kept
            group.save(update_fields=["ad_blocked"])


class Migration(migrations.Migration):
    dependencies = [("adminyar", "0010_forward_stay_checks")]
    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
