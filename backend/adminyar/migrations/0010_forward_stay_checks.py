from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("adminyar", "0009_admember")]
    operations = [
        migrations.AddField(model_name="forwardlog", name="stay_24h", field=models.BooleanField(blank=True, null=True, help_text="Still in the group 24 h after the forward; None: not checked.")),
        migrations.AddField(model_name="forwardlog", name="stay_72h", field=models.BooleanField(blank=True, null=True, help_text="Still in the group 72 h after the forward; None: not checked.")),
        migrations.AddField(model_name="forwardlog", name="gone_at", field=models.DateTimeField(blank=True, null=True, help_text="First check that found the forwarded copy gone.")),
    ]
