from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("outreach", "0017_group_scout")]
    operations = [
        migrations.AddField(
            model_name="outreachgroupevent",
            name="judge",
            field=models.JSONField(blank=True, null=True, help_text="When the decision came from the judge: total score, its parts and the gate, as they were then."),
        ),
    ]
