"""Groups that were stopped only because monis cannot write in them go back to active (Mohammad 2026-12-18): sara or saeid may forward there
instead. The block is remembered per account in `ad_blocked`. Reversible: the stop is written back."""

from django.db import migrations

PREFIX = "monis cannot write in the group"


def forward(apps, schema_editor):
    TargetGroup = apps.get_model("adminyar", "TargetGroup")
    for group in TargetGroup.objects.filter(ad_allowed=True, ad_status="stopped", ad_stop_reason__startswith=PREFIX):
        day = (group.ad_stopped_at or None) and f"{group.ad_stopped_at:%Y-%m-%d}"
        blocked = dict(group.ad_blocked or {})
        blocked["monis"] = f"{day or '2026-12-18'}:cannot write"
        group.ad_blocked, group.ad_status, group.ad_stop_reason, group.ad_stopped_at = blocked, "active", "", None
        group.save(update_fields=["ad_blocked", "ad_status", "ad_stop_reason", "ad_stopped_at"])


def backward(apps, schema_editor):
    TargetGroup = apps.get_model("adminyar", "TargetGroup")
    for group in TargetGroup.objects.filter(ad_allowed=True, ad_status="active").exclude(ad_blocked={}):
        if "monis" in (group.ad_blocked or {}) and len(group.ad_blocked) == 1:
            group.ad_status, group.ad_stop_reason, group.ad_blocked = "stopped", f"{PREFIX} (restored by rollback)", {}
            group.save(update_fields=["ad_status", "ad_stop_reason", "ad_blocked"])


class Migration(migrations.Migration):
    dependencies = [("adminyar", "0006_ad_groups_retry")]
    operations = [migrations.RunPython(forward, backward)]
