from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("adminyar", "0011_clear_held_account_bans")]

    operations = [
        migrations.AddField(
            model_name="adforward",
            name="skips",
            field=models.JSONField(blank=True, default=list, help_text="When no account could send: [{account, status: tried|skipped|ok, why}] for every ad account, as of the last look."),
        ),
    ]
