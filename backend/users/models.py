from django.db import models
from django.utils import timezone


class User(models.Model):
    telegram_user_id = models.BigIntegerField(unique=True)
    telegram_username = models.CharField(max_length=32, null=True, blank=True)
    first_name = models.CharField(max_length=64)
    last_name = models.CharField(max_length=64, null=True, blank=True)
    is_active = models.BooleanField(default=True)
    from_market = models.BooleanField(default=False, db_index=True)
    first_started_at = models.DateTimeField(null=True, blank=True, db_index=True)
    last_started_at = models.DateTimeField(null=True, blank=True)
    start_count = models.PositiveIntegerField(default=0)
    # Our own people (team accounts, admins, testers): left out of growth numbers and sent to PostHog as is_team.
    is_team = models.BooleanField(default=False, db_index=True)
    # Browser sign-in by email (web app). Lower case. An email-only account has a synthetic telegram_user_id
    # (users.identity); a Telegram account may carry an email too once it was verified while signed in.
    email = models.EmailField(max_length=254, null=True, blank=True)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    # Browser sessions (cookie) issued before this moment are void: set by logout, so a copied cookie dies with it.
    web_sessions_valid_after = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["email"], condition=models.Q(email__isnull=False), name="users_user_email_unique")]

    def __str__(self) -> str:
        handle = f"@{self.telegram_username}" if self.telegram_username else str(self.telegram_user_id)
        return f"{self.first_name} ({handle})"

    @property
    def is_authenticated(self) -> bool:
        return True

    @property
    def is_anonymous(self) -> bool:
        return False

    @property
    def started_bot(self) -> bool:
        return self.first_started_at is not None

    @property
    def origin(self) -> str:
        started = self.started_bot
        if started and self.from_market:
            return "Market + bot"
        if started:
            return "Organic"
        if self.from_market:
            return "Market extracted"
        return "Unknown"


class BotKind(models.TextChoices):
    COURIER = "courier", "Courier bot"
    HOUSING = "housing", "Housing bot"


class BotStart(models.Model):
    """One /start in a private chat with one of our bots, with its payload (the link it came from)."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="bot_starts")
    telegram_user_id = models.BigIntegerField(db_index=True)
    payload = models.CharField(max_length=64, blank=True, default="")
    bot = models.CharField(max_length=8, choices=BotKind.choices, default=BotKind.COURIER, db_index=True)
    source = models.CharField(max_length=32, blank=True, default="", db_index=True, help_text="Where the link came from (home.entry.source_of).")
    started_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-started_at"]

    def __str__(self) -> str:
        return f"/start {self.bot} {self.telegram_user_id} @ {self.started_at}"


class MembershipStatus(models.TextChoices):
    MEMBER = "member", "Can be messaged"
    BLOCKED = "blocked", "Blocked the bot"


class BotMembership(models.Model):
    """Whether one person can still be messaged by one of our bots: the last `my_chat_member` update in their private chat.

    `blocked` rows were also backfilled from housing alert sends Telegram refused with 403 (via=backfill). No row means
    unknown: Telegram only tells us when the status changes.
    """

    telegram_user_id = models.BigIntegerField(db_index=True)
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="bot_memberships")
    bot = models.CharField(max_length=8, choices=BotKind.choices, db_index=True)
    status = models.CharField(max_length=8, choices=MembershipStatus.choices, db_index=True)
    changed_at = models.DateTimeField(default=timezone.now, db_index=True)
    via = models.CharField(max_length=8, default="update", help_text="update (Telegram my_chat_member) or backfill.")

    class Meta:
        ordering = ["-changed_at"]
        constraints = [models.UniqueConstraint(fields=["telegram_user_id", "bot"], name="bot_membership_once")]

    def __str__(self) -> str:
        return f"{self.bot} {self.telegram_user_id} {self.status}"
