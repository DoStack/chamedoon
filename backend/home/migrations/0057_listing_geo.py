from django.db import migrations, models


class Migration(migrations.Migration):
    """Exact spot of a listing (home.geo). Additive: five nullable or blank columns, no data change."""

    dependencies = [
        ("home", "0056_studio_rule_data_fix"),
    ]

    operations = [
        migrations.AddField(
            model_name="homelisting",
            name="geo_lat",
            field=models.DecimalField(blank=True, decimal_places=6, help_text="Exact spot from home.geo. Empty: the post gives no exact address.", max_digits=9, null=True),
        ),
        migrations.AddField(
            model_name="homelisting",
            name="geo_lng",
            field=models.DecimalField(blank=True, decimal_places=6, max_digits=9, null=True),
        ),
        migrations.AddField(
            model_name="homelisting",
            name="geo_precision",
            field=models.CharField(blank=True, db_default="", default="", help_text="house: street and number. postcode: a full Canadian postcode. Blank: no pin.", max_length=8),
        ),
        migrations.AddField(
            model_name="homelisting",
            name="geo_text",
            field=models.CharField(blank=True, db_default="", default="", help_text="The address or postcode the pin came from, as the post wrote it.", max_length=120),
        ),
        migrations.AddField(
            model_name="homelisting",
            name="geo_checked_at",
            field=models.DateTimeField(blank=True, help_text="When home.geo looked. Empty: not yet; clear it to look again.", null=True),
        ),
    ]
