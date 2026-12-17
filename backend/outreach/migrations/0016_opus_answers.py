from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('outreach', '0015_group_agent'),
    ]

    operations = [
        migrations.AddField(
            model_name='outreachsettings',
            name='opus_answers',
            field=models.BooleanField(db_default=False, default=False, help_text='Answers to questions are written by the agent model from a fact sheet, checked, and fall back to the fixed v2 text when any check fails. Off: the fixed v2 text as before.'),
        ),
    ]
