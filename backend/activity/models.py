from django.db import models


class Agent(models.TextChoices):
    DM = "dm", "Direct messages"
    ADLANE = "adlane", "Ad groups"
    GROUP_SCOUT = "group_scout", "Group Scout"
    SOURCE_SCOUT = "source_scout", "Source Scout"
    HOME_POSTS = "home_posts", "Home posts"
    CRAWL = "crawl", "Crawl"
    INSTAGRAM = "instagram", "Instagram"
    HOST_HEALTH = "host_health", "Host health"
    IG_ENGAGE = "ig_engage", "Instagram engagement"


class AgentEvent(models.Model):
    """One thing an agent did that no other table keeps (crawl run, Instagram publish, host alert). Never updated, never deleted."""

    ts = models.DateTimeField(db_index=True, help_text="When it happened (the agent's clock).")
    agent = models.CharField(max_length=16, choices=Agent.choices, db_index=True)
    actor = models.CharField(max_length=64, blank=True, help_text="Account, bot or host that did it.")
    action = models.CharField(max_length=32)
    target_kind = models.CharField(max_length=16, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    target_label = models.CharField(max_length=160, blank=True)
    outcome = models.CharField(max_length=16, db_index=True)
    metrics = models.JSONField(default=dict, blank=True)
    link = models.CharField(max_length=300, blank=True)
    reason = models.CharField(max_length=500, blank=True)
    ext_id = models.CharField(max_length=80, blank=True, help_text="Sender's own id, so a resent event is stored once.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-ts", "-id"]
        indexes = [models.Index(fields=["agent", "ts"], name="activity_agent_ts_idx")]
        constraints = [
            models.UniqueConstraint(fields=["agent", "ext_id"], condition=~models.Q(ext_id=""), name="activity_event_once"),
        ]

    def __str__(self) -> str:
        return f"{self.agent} {self.action} {self.outcome}"
