"""Studio rule data fix (audit 2026-12-18): a Quebec 1½/2½ is a studio with no bedroom count, and a post that writes
no bedroom count has no rooms. Fixes listing 12273 (the post names no bedroom count; the model invented «دو خوابه»)
and the other active Canadian listings the new rules in home.review change. Rows that are missing are skipped."""

from decimal import Decimal

from django.db import migrations

# id: (property_type, rooms, summary_fa, summary_en)
FIXES = {
    10108: ('studio', None, 'واحد استودیو در مرکز شهر مونترال با لیز قابل انتقال، 970 دلار در ماه با تمام امکانات، از اول ژانویه آماده است.', 'Studio unit in downtown Montreal with lease transfer, 970 CAD per month all-inclusive, available from January 1st.'),
    10230: ('studio', None, 'استودیو 2½ در مرکز مونترال در آوِنو لینکلن با اجاره ماهانه 1345 دلار، انتقال اجاره از اول ژانویه 2027 است.', '2½ studio in downtown Montreal at Avenue Lincoln, 1345 CAD/month, lease transfer starting January 1, 2027.'),
    10949: ('studio', None, '', 'Furnished studio plus den for long-term rent in Thornhill, Toronto, with utilities and internet included, available from December 8, 2026.'),
    11213: ('studio', None, 'استودیو 2½ در مرکز مونترال در آدرس 1950 اونیو لینکلن با اجاره ماهانه 1345 دلار برای انتقال لیز در دسترس است.', '2½ studio in downtown Montreal at 1950 Avenue Lincoln is available for lease transfer at 1345 CAD per month, starting January 1, 2027.'),
    11536: ('studio', None, 'استودیو 2½ بزرگ در منطقه NDG مونترال با اجاره 1000 دلار در ماه، شامل آب و برق و گرمایش، از اول ژانویه.', 'Large 2½ studio in NDG, Montreal, for 1000 CAD/month including utilities, available from January 1st.'),
    12199: ('apartment', None, 'سوئیت کامل در محدوده مونترال بلورود، مونترال با قیمت 1200 دلار برای یک نفر خانم یا آقا آماده اجاره است.', 'A full suite in Montreal Boulevard, Montreal is available for rent for one person (male or female) at 1200 CAD.'),
    12273: ('studio', None, 'انتقال لیز استودیو ۲½ در تقاطع cote-des-neiges و cote-sainte-catherine در مونترال، ۱۰۲۰ دلار در ماه با همه قبوض، از اول ژانویه تا پایان اوت.', 'Lease transfer of a 2½ studio at cote-des-neiges and cote-sainte-catherine in Montreal, 1020 CAD per month with all bills included, from January 1st to the end of August.'),
    12372: ('studio', None, 'استودیو 2½ در مرکز مونترال در آدرس 1950 اونیو لینکلن با اجاره ماهانه 1345 دلار برای انتقال اجاره، از اول ژانویه 2027 آماده است.', '2½ studio in downtown Montreal at 1950 Avenue Lincoln for lease transfer at 1345 CAD per month, available from January 1, 2027.'),
}


def fix(apps, schema_editor):
    HomeListing = apps.get_model("home", "HomeListing")
    for pk, (property_type, rooms, summary_fa, summary_en) in FIXES.items():
        HomeListing.objects.filter(pk=pk).update(
            property_type=property_type,
            rooms=None if rooms is None else Decimal(rooms),
            summary_fa=summary_fa,
            summary_en=summary_en,
        )


class Migration(migrations.Migration):
    dependencies = [
        ("home", "0055_source_scout"),
    ]

    operations = [
        migrations.RunPython(fix, migrations.RunPython.noop),
    ]
