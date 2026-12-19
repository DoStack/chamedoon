from django.db import migrations, models


class Migration(migrations.Migration):
    """Choices only: the Instagram engagement agent (ig-engage) is a new agent name. No schema change."""

    dependencies = [("activity", "0001_initial")]

    operations = [
        migrations.AlterField(
            model_name="agentevent",
            name="agent",
            field=models.CharField(choices=[("dm", "Direct messages"), ("adlane", "Ad groups"), ("group_scout", "Group Scout"), ("source_scout", "Source Scout"), ("home_posts", "Home posts"), ("crawl", "Crawl"), ("instagram", "Instagram"), ("host_health", "Host health"), ("ig_engage", "Instagram engagement")], db_index=True, max_length=16),
        ),
    ]
