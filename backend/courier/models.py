"""Courier (باربری) route matcher: bot chat state, two-sided intros, route alerts and switches.

Separate from housing (home/) on purpose. Everything that messages a user other than the one
tapping a button (intro requests, alert messages) is behind a switch that is off by default.
"""

from __future__ import annotations

from django.db import models
from django.utils import timezone


class CourierSettings(models.Model):
    """Singleton. Every switch that would message users is off until Mohammad turns it on."""

    bot_chat_enabled = models.BooleanField(
        default=False,
        help_text="Answer chats in the courier bot through the Django webhook (production). Env: COURIER_BOT_CHAT_ENABLED.",
    )
    intros_enabled = models.BooleanField(
        default=False,
        help_text="Send «💬» intro requests to the other person and swap usernames on accept. Env: COURIER_INTROS_ENABLED.",
    )
    alerts_enabled = models.BooleanField(
        default=False,
        help_text="Message route alert owners when a matching traveler or package appears. Env: COURIER_ALERTS_ENABLED.",
    )
    intro_daily_limit = models.PositiveSmallIntegerField(
        default=5, help_text="Most intro requests one person sends in 24 hours (1 to 20)."
    )
    alert_daily_cap = models.PositiveSmallIntegerField(
        default=10, help_text="Most alert messages one person gets in 24 hours (1 to 50)."
    )
    prohibited_text = models.TextField(
        blank=True,
        default="",
        help_text="The «چه چیزهایی ممنوعه؟» list, one item per line. Blank: the built-in list.",
    )
    webhook_secret = models.CharField(
        "Courier bot webhook secret",
        max_length=128,
        blank=True,
        default="",
        help_text="Telegram sends it in the X-Telegram-Bot-Api-Secret-Token header of every update. Blank uses TELEGRAM_WEBHOOK_SECRET. Never shown again after saving.",
    )
    courier_v2 = models.BooleanField(
        default=False,
        help_text="Serve /api/v1/courier/ to everyone. Off: only the allowlist below. Env: COURIER_V2.",
    )
    courier_v2_allowlist = models.TextField(
        blank=True,
        default="",
        help_text="Telegram user ids that get /api/v1/courier/ while courier_v2 is off, separated by spaces, commas or lines.",
    )
    courier_intro_everywhere = models.BooleanField(
        default=False,
        help_text="Contact only after a two-sided intro. Matches made before the first time this goes on keep their contact.",
    )
    intro_everywhere_since = models.DateTimeField(null=True, blank=True, editable=False, help_text="When it first went on. Set on save.")
    courier_api_opened_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text="When /api/v1/courier/ first opened to anyone, allowlist included. Set on save. Older matches keep their contact there.",
    )
    maintenance_on = models.BooleanField(default=False, help_text="/api/v1/courier/ answers `maintenance` to every call but /meta/.")
    v4_route_bar = models.BooleanField(default=False, help_text="Mini App list: sticky route bar with swap and the side switch (design v4).")
    v4_filter_sheet = models.BooleanField(default=False, help_text="Mini App list: filter sheet with time, what it carries and size, live counts and chips (design v4).")
    v4_smart_search = models.BooleanField(default=False, help_text="Mini App: one-line smart search parsed by rules, no AI model (design v4).")
    v4_connections = models.BooleanField(default=False, help_text="Mini App account: «ارتباط‌ها» page listing intros and matches (design v4).")
    v4_report = models.BooleanField(default=False, help_text="Mini App request page: «گزارش» link that opens a REPORT_USER ticket (design v4).")
    channel_digest_on = models.BooleanField(
        default=False,
        help_text="Channels get the daily board (courier_digest) instead of one post per request. On: no per-request channel posts.",
    )
    digest_hour = models.PositiveSmallIntegerField(
        default=20, help_text="Local hour (0 to 23) the daily board goes out, in each channel's own timezone."
    )
    digest_window_days = models.PositiveSmallIntegerField(
        default=14, help_text="Country boards list trips and packages this many days ahead (1 to 60)."
    )
    digest_min_items = models.PositiveSmallIntegerField(
        default=3, help_text="Fewer active items than this: no board that day, a skip is logged (1 to 20)."
    )
    digest_rows = models.PositiveSmallIntegerField(
        default=5, help_text="Rows on a country board; the rest show as «+N» (1 to 8)."
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "courier settings"
        verbose_name_plural = "courier settings"

    def __str__(self) -> str:
        return "Courier settings"

    def save(self, *args, **kwargs) -> None:
        if self.courier_intro_everywhere and self.intro_everywhere_since is None:
            self.intro_everywhere_since = timezone.now()
        if (self.courier_v2 or self.courier_v2_allowlist.strip()) and self.courier_api_opened_at is None:
            self.courier_api_opened_at = timezone.now()
        super().save(*args, **kwargs)

    @classmethod
    def load(cls) -> "CourierSettings":
        row, _created = cls.objects.get_or_create(pk=1)
        return row


class CourierChat(models.Model):
    """Where one person is in the 4-step flow (role, route, date, what and weight)."""

    telegram_user_id = models.BigIntegerField(unique=True)
    chat_id = models.BigIntegerField()
    waiting = models.CharField(max_length=16, blank=True, default="", help_text="Typed text expected: date, note, city.")
    data = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"courier chat {self.telegram_user_id}"


class IntroStatus(models.TextChoices):
    PENDING = "PENDING", "Waiting for an answer"
    ACCEPTED = "ACCEPTED", "Accepted"
    DECLINED = "DECLINED", "Declined"
    EXPIRED = "EXPIRED", "Expired"
    UNDELIVERED = "UNDELIVERED", "The bot could not reach the target"


class CourierIntro(models.Model):
    """«💬»: one person asks to be introduced to the owner of a request. Usernames swap only on accept."""

    requester = models.ForeignKey("users.User", on_delete=models.CASCADE, related_name="courier_intros_sent")
    target = models.ForeignKey("users.User", on_delete=models.CASCADE, related_name="courier_intros_received")
    target_request = models.ForeignKey(
        "item_requests.ItemRequest", on_delete=models.CASCADE, related_name="courier_intros"
    )
    requester_request = models.ForeignKey(
        "item_requests.ItemRequest",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="courier_intros_made",
    )
    status = models.CharField(max_length=16, choices=IntroStatus.choices, default=IntroStatus.PENDING, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["requester", "target_request"], name="courier_intro_once_per_request"),
        ]

    def __str__(self) -> str:
        return f"intro {self.requester_id} -> {self.target_id} ({self.status})"


class CourierRouteAlert(models.Model):
    """«🔔 گوش به زنگ مسیر»: tell me when a matching traveler (or package) appears on this route."""

    telegram_user_id = models.BigIntegerField(db_index=True)
    chat_id = models.BigIntegerField()
    user = models.ForeignKey(
        "users.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="courier_alerts"
    )
    role = models.CharField(
        max_length=16,
        help_text="The owner's side: DEMAND (has a package, wants travelers) or SUPPLY (traveler, wants packages).",
    )
    origin_country = models.CharField(max_length=2)
    origin_city = models.SlugField(max_length=64)
    destination_country = models.CharField(max_length=2)
    destination_city = models.SlugField(max_length=64)
    date_from = models.DateField(null=True, blank=True)
    date_to = models.DateField(null=True, blank=True, help_text="Blank: any upcoming date.")
    weight_kg = models.DecimalField(
        max_digits=6, decimal_places=2, null=True, blank=True, help_text="Package weight or free space."
    )
    active = models.BooleanField(default=True, help_text="Off = paused.")
    created_at = models.DateTimeField(auto_now_add=True)
    last_sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.role} {self.origin_city} -> {self.destination_city}"


class CourierUserPrefs(models.Model):
    """What the new courier Mini App remembers about one person. A missing row means the defaults."""

    user = models.OneToOneField("users.User", on_delete=models.CASCADE, related_name="courier_prefs")
    side = models.CharField(max_length=16, blank=True, default="", help_text="Last side: DEMAND or SUPPLY.")
    last_origin = models.CharField(max_length=70, blank=True, default="", help_text="COUNTRY:city-slug.")
    last_destination = models.CharField(max_length=70, blank=True, default="", help_text="COUNTRY:city-slug.")
    locale = models.CharField(max_length=2, blank=True, default="", help_text="fa or en. Blank: follow Telegram.")
    theme = models.CharField(max_length=8, blank=True, default="", help_text="light or dark. Blank: follow Telegram.")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "courier user prefs"
        verbose_name_plural = "courier user prefs"

    def __str__(self) -> str:
        return f"courier prefs {self.user_id}"


class CourierIdempotencyKey(models.Model):
    """The answer to a write, kept so a retry after a lost response gets it again instead of acting twice."""

    user = models.ForeignKey("users.User", on_delete=models.CASCADE, related_name="courier_idempotency_keys")
    key = models.CharField(max_length=64)
    status_code = models.PositiveSmallIntegerField()
    body = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "key"], name="courier_idempotency_once")]

    def __str__(self) -> str:
        return f"idempotency {self.user_id}:{self.key}"


class CourierAlertSent(models.Model):
    """One alert message about one request. The unique pair keeps it from sending twice."""

    alert = models.ForeignKey(CourierRouteAlert, on_delete=models.CASCADE, related_name="sent")
    request = models.ForeignKey(
        "item_requests.ItemRequest", on_delete=models.CASCADE, related_name="courier_alerts_sent"
    )
    sent_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["alert", "request"], name="courier_alert_sent_once")]


class CourierDigestPost(models.Model):
    """One daily board sent (or skipped) to one channel. Unique per scope and local day, so a rerun never posts twice."""

    scope = models.CharField(max_length=8)
    day = models.DateField(help_text="Local date of the board in the channel's timezone.")
    chat_id = models.BigIntegerField(null=True, blank=True)
    message_id = models.BigIntegerField(null=True, blank=True)
    status = models.CharField(max_length=16, default="sent", help_text="sent, skipped or failed.")
    payload = models.JSONField(default=dict, blank=True)
    error = models.CharField(max_length=300, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["scope", "day"], name="courier_digest_scope_day")]
        ordering = ["-day", "scope"]

    def __str__(self) -> str:
        return f"{self.scope} {self.day} {self.status}"


class CourierEntry(models.Model):
    """One courier Mini App open (courier.entry.record_open): its signed start param and where the link came from.

    Like home.HomeEntry: a retry of the same open within 30 minutes is not a second row. Since 2026-12-10.
    """

    telegram_user_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    start_param = models.CharField(max_length=64, blank=True)
    source = models.CharField(max_length=32, db_index=True, help_text="home.entry.source_of: board, courier, site-<page>, direct...")
    bot = models.CharField(max_length=8, blank=True, default="courier", help_text="The bot that signed the launch: courier or housing.")
    surface = models.CharField(max_length=8, blank=True, default="app", help_text="app (the React Mini App) or legacy (the template pages).")
    first_open = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["telegram_user_id", "created_at"], name="courier_entry_user_idx")]

    def __str__(self) -> str:
        return f"{self.start_param} {self.telegram_user_id}"


class CourierContactReveal(models.Model):
    """One person got the contact of one courier request on one day. Unique, so a retry never counts twice.

    via: app (the Mini App request page shows it at once), direct (the bot sent it after «💬»), intro (an accepted intro).
    """

    user = models.ForeignKey("users.User", on_delete=models.CASCADE, related_name="courier_reveals")
    request = models.ForeignKey("item_requests.ItemRequest", on_delete=models.CASCADE, related_name="courier_reveals")
    via = models.CharField(max_length=8, default="app")
    day = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user", "request", "day"], name="courier_reveal_user_request_day")]
        indexes = [models.Index(fields=["user", "day"], name="courier_reveal_user_day")]

    def __str__(self) -> str:
        return f"{self.user_id} got {self.request_id} on {self.day} ({self.via})"
