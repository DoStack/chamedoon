from __future__ import annotations

from django.db import models


class OutreachStatus(models.TextChoices):
    QUEUED = "QUEUED", "Queued"
    SENDING = "SENDING", "Sending"
    SENT = "SENT", "Sent"
    FAILED = "FAILED", "Failed"
    SKIPPED = "SKIPPED", "Skipped"
    HELD = "HELD", "Held for review"


class SentBy(models.TextChoices):
    AGENT = "agent", "Agent (worker)"
    HUMAN = "human", "Human admin (@Chamedoon_adminyar_bot)"


class OutreachKind(models.TextChoices):
    """The message models of docs/outreach.md. C* is courier, S* a housing seeker, P* a housing poster."""

    C1 = "C1", "C1 courier sender, traveler found"
    C2 = "C2", "C2 courier traveler"
    C3 = "C3", "C3 Nowruz wave"
    S1 = "S1", "S1 seeker, exact listings found"
    S1B = "S1B", "S1b seeker, budget unknown"
    S2 = "S2", "S2 seeker, nothing found"
    P1 = "P1", "P1 poster, your ad is on Chamedoon"
    P1Q = "P1Q", "P1q poster, opens a chat"
    P1G = "P1G", "P1g poster, one follow-up about the ad's gaps (no reply yet)"
    P3 = "P3", "P3 stats (after a chat)"
    P5 = "P5", "P5 still available? (after a chat)"
    P6 = "P6", "P6 agent"
    G1 = "G1", "G1 guide: someone asked under our repost in a group"


# The first message to a person. P3 and P5 only follow a chat.
FIRST_CONTACT_KINDS = (
    OutreachKind.C1,
    OutreachKind.C2,
    OutreachKind.C3,
    OutreachKind.S1,
    OutreachKind.S1B,
    OutreachKind.S2,
    OutreachKind.P1,
    OutreachKind.P1Q,
    OutreachKind.P6,
    OutreachKind.G1,
)


class OutreachMessage(models.Model):
    """One Telegram DM from a sending account. Courier rows hang on a demand, housing rows on a listing and have no User."""

    kind = models.CharField(max_length=4, choices=OutreachKind.choices, default=OutreachKind.C1, db_index=True)
    recipient = models.ForeignKey(
        "users.User",
        on_delete=models.CASCADE,
        related_name="outreach_messages",
        null=True,
        blank=True,
    )
    recipient_username = models.CharField(max_length=32, db_index=True)
    recipient_name = models.CharField(max_length=128, blank=True, help_text="Telegram display name, only for the greeting.")
    demand_request = models.OneToOneField(
        "item_requests.ItemRequest",
        on_delete=models.CASCADE,
        related_name="outreach_message",
        null=True,
        blank=True,
    )
    courier_request = models.ForeignKey(
        "item_requests.ItemRequest",
        on_delete=models.SET_NULL,
        related_name="outreach_wave_messages",
        null=True,
        blank=True,
        help_text="C2: the traveler's imported trip. C3: the imported request.",
    )
    listing = models.ForeignKey(
        "home.HomeListing",
        on_delete=models.SET_NULL,
        related_name="outreach_messages",
        null=True,
        blank=True,
        help_text="The housing listing this message is about.",
    )
    country = models.CharField(max_length=2, blank=True, help_text="Where the recipient is: their send window and the funnel.")
    city = models.CharField(max_length=64, blank=True, help_text="The metro, one of the launch cities.")
    source_at = models.DateTimeField(null=True, blank=True, db_index=True, help_text="When the ad or request was posted. Newest go first.")
    variant = models.CharField(max_length=8, blank=True, help_text="Which wording was used: the funnel compares them.")
    extra = models.JSONField(default=dict, blank=True, help_text="What the text needs: budget, match count, listing count, follow-up numbers.")
    batch = models.CharField(max_length=32, blank=True, db_index=True, help_text="Rollout batch, approved as one.")
    conversation = models.ForeignKey(
        "outreach.OutreachConversation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="messages",
        help_text="A follow-up stays with this chat's account.",
    )
    member_at = models.DateTimeField(null=True, blank=True, help_text="Opened the Mini App or started the bot, after this message.")
    bot_started_at = models.DateTimeField(null=True, blank=True)
    active_at = models.DateTimeField(null=True, blank=True, help_text="Confirmed an alert or opened their own listing.")
    stopped_at = models.DateTimeField(null=True, blank=True, help_text="Said they do not want messages, or asked for removal.")
    video_sent_at = models.DateTimeField(null=True, blank=True, help_text="The intro video that follows the first message, same account.")
    video_error = models.CharField(max_length=64, blank=True, help_text="Why the intro video did not go. Not retried.")
    matches = models.ManyToManyField("matching.Match", related_name="outreach_messages", blank=True)
    text = models.TextField()
    token = models.CharField(max_length=32, unique=True)
    status = models.CharField(
        max_length=16,
        choices=OutreachStatus.choices,
        default=OutreachStatus.QUEUED,
        db_index=True,
    )
    attempts = models.PositiveSmallIntegerField(default=0)
    claimed_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True, db_index=True)
    error_code = models.CharField(max_length=64, blank=True)
    error_detail = models.CharField(max_length=500, blank=True)
    recipient_telegram_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    telegram_message_id = models.BigIntegerField(null=True, blank=True)
    opened_at = models.DateTimeField(null=True, blank=True)
    opened_by = models.ForeignKey(
        "users.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    replied_at = models.DateTimeField(null=True, blank=True)
    account = models.ForeignKey(
        "outreach.OutreachAccount",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="messages",
        help_text="Planned or actual sending account. Another account takes over when this one cannot send.",
    )
    sent_by = models.CharField(
        max_length=8,
        choices=SentBy.choices,
        default=SentBy.AGENT,
        # Also a database default: code deployed before this column (the VPS review worker, warm Vercel instances)
        # keeps inserting rows without it.
        db_default=SentBy.AGENT,
        db_index=True,
        help_text="Who claimed it: the worker, or the human admin through the adminyar bot. Same queue, same caps.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "outreach message"
        verbose_name_plural = "outreach messages"

    def __str__(self) -> str:
        return f"@{self.recipient_username} ({self.kind} {self.status})"


class OutreachOptOut(models.Model):
    telegram_username = models.CharField(max_length=32, blank=True, db_index=True)
    telegram_user_id = models.BigIntegerField(null=True, blank=True, db_index=True)
    source = models.CharField(max_length=16, default="reply")
    block_listings = models.BooleanField(default=False, help_text="They asked for removal: their new posts are not imported either.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "outreach opt-out"
        verbose_name_plural = "outreach opt-outs"

    def __str__(self) -> str:
        return f"@{self.telegram_username}" if self.telegram_username else str(self.telegram_user_id)


class OutreachState(models.Model):
    """Singleton: sending pause and worker health."""

    stopped = models.BooleanField(
        default=False,
        help_text="Stop all sending right away (no redeploy needed). The flood rules set it too; only a person clears it.",
    )
    paused_until = models.DateTimeField(null=True, blank=True)
    pause_reason = models.CharField(max_length=64, blank=True)
    last_heartbeat_at = models.DateTimeField(null=True, blank=True)
    last_built_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "outreach state"
        verbose_name_plural = "outreach state"

    def __str__(self) -> str:
        return "Outreach state"

    @classmethod
    def load(cls) -> "OutreachState":
        state, _created = cls.objects.get_or_create(pk=1)
        return state


class OutreachSettings(models.Model):
    """Singleton: outreach controls an operator changes in the admin. Blank uses the server environment."""

    enabled = models.BooleanField(
        null=True,
        blank=True,
        help_text="Build the outreach queue (cron and worker). Blank: OUTREACH_ENABLED.",
    )
    sending_enabled = models.BooleanField(
        null=True,
        blank=True,
        help_text="Hand queued messages to the sender. Blank: OUTREACH_SENDING_ENABLED.",
    )
    daily_limit = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Most messages attempted in 24 hours, all accounts together: the rollout step (5, 10, 30). Blank: OUTREACH_DAILY_LIMIT.",
    )
    account_daily_limit = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Per sending account: messages in 24 hours that got no reply (a reply frees the slot). An account row can override it. Blank: OUTREACH_ACCOUNT_DAILY_LIMIT, 20.",
    )
    account_hourly_limit = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Default messages in 60 minutes for one sending account (an account row can override it). Blank: OUTREACH_ACCOUNT_HOURLY_LIMIT, 3.",
    )
    min_gap_minutes = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Default least minutes between two messages from one account; a random part is added on top. Blank: OUTREACH_MIN_GAP_MINUTES, 15.",
    )
    send_start_hour = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="First sending hour, on the recipient city's clock (0 to 23). Blank: OUTREACH_SEND_START_HOUR, 10.",
    )
    send_end_hour = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Sending stops at this hour, on the recipient city's clock (1 to 24). Blank: OUTREACH_SEND_END_HOUR, 20.",
    )
    daily_limit_from_accounts = models.BooleanField(
        default=False,
        help_text="On: the total daily limit is each working account's daily limit added up (30 × accounts whose session works). The daily limit field is then ignored.",
    )
    enabled_kinds = models.CharField(
        max_length=64,
        blank=True,
        help_text="Models that may be built, comma separated, e.g. S1,S1B,S2,P1,P1Q. Blank: OUTREACH_ENABLED_KINDS.",
    )
    auto_queue = models.BooleanField(
        default=False,
        help_text="Off: new messages wait as Held until a batch is approved. On: they go straight to the queue.",
    )
    agent_enabled = models.BooleanField(default=False, help_text="Let the agent answer replies. Off: replies are stored and nothing is answered.")
    followups_enabled = models.BooleanField(
        default=False, help_text="P3 (numbers), P5 (still available?) and the contact notice, to people who chatted or signed up. Off: none."
    )
    agent_model = models.CharField(max_length=96, blank=True, help_text="OmniRoute model or combo for the agent. Blank: the server default.")
    transcript_chat_id = models.BigIntegerField(
        null=True, blank=True, help_text="Private group that sees every chat. The housing bot must be a member."
    )
    alert_chat_id = models.BigIntegerField(
        null=True, blank=True, help_text="Where Mohammad hears about limits and questions. Blank: the transcript group."
    )
    operator_ids = models.CharField(
        max_length=200, blank=True, help_text="Telegram ids allowed to take a chat from the agent in the group, comma separated."
    )
    min_score = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Lowest match score (0 to 100) that gets a message. Blank: OUTREACH_MIN_SCORE.",
    )
    max_post_age_days = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Only ads and requests posted in the last N days. Blank: OUTREACH_MAX_POST_AGE_DAYS.",
    )
    cooldown_days = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Days between two follow-ups to one person. First messages never repeat. Blank: OUTREACH_COOLDOWN_DAYS.",
    )
    # db_default too: code deployed before these columns (the VPS review worker) keeps inserting rows without them.
    inline_buttons_enabled = models.BooleanField(
        default=False,
        db_default=False,
        help_text="Second message after a reply as a card with buttons (the housing bot's inline mode), for the A/B share below. Off: plain links as before.",
    )
    inline_buttons_share = models.PositiveSmallIntegerField(
        default=50,
        db_default=50,
        help_text="Percent of new conversations that get the card (the rest get the plain link). Decided once per conversation.",
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "outreach settings"
        verbose_name_plural = "outreach settings"

    def __str__(self) -> str:
        return "Outreach settings"

    @classmethod
    def load(cls) -> "OutreachSettings":
        row, _created = cls.objects.get_or_create(pk=1)
        return row


class OutreachAccount(models.Model):
    """A Telegram account the worker sends from: niloofar, sara, monis, saeid, fateme."""

    name = models.SlugField(max_length=32, unique=True, help_text="Name the worker sends as `account`, e.g. niloofar.")
    enabled = models.BooleanField(default=True, help_text="Off: claims for this account get nothing. The flood rules switch it off too.")
    daily_limit = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Most messages in 24 hours. Blank: the default in outreach settings."
    )
    hourly_limit = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Most messages in 60 minutes. Blank: the default in outreach settings."
    )
    min_gap_minutes = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Least minutes between two messages. Blank: the default in outreach settings."
    )
    last_sent_at = models.DateTimeField(
        null=True, blank=True, help_text="Last time a message was handed to this account."
    )
    next_send_at = models.DateTimeField(null=True, blank=True, help_text="The random gap after the last message ends here.")
    paused_until = models.DateTimeField(null=True, blank=True, help_text="PEER_FLOOD, FLOOD_WAIT: this account alone waits.")
    pause_reason = models.CharField(max_length=64, blank=True)
    session_ok = models.BooleanField(default=True, help_text="Off: Telegram revoked the login. Only Mohammad can log it in again.")
    last_heartbeat_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)
    first_daily_cap = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="Most first messages in 24 hours, answered or not. Blank: no such cap."
    )
    fresh_hours = models.PositiveSmallIntegerField(
        null=True, blank=True, help_text="First messages only for posts newer than this many hours. Blank: any age the settings allow."
    )
    flood_hold_next_morning = models.BooleanField(
        default=False, help_text="On: after any PEER_FLOOD (SpamBot free too), no first message until 10:00 Toronto the next day."
    )
    job_first_messages = models.BooleanField(
        default=True, help_text="Job: sends first messages to people. Off: this account only answers chats it already has."
    )
    job_replies = models.BooleanField(default=True, help_text="Job: answers people who write to this account. Off: nothing is answered from it.")
    job_groups = models.BooleanField(default=False, help_text="Job: reads and posts in outside groups (the group agent). Off: never touches groups.")
    telegram_user_id = models.BigIntegerField(
        null=True, blank=True, unique=True, help_text="This account's own Telegram id, reported by the worker. Only these ids get the housing bot's inline cards."
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "outreach account"
        verbose_name_plural = "outreach accounts"

    def __str__(self) -> str:
        return self.name


class OutreachHealthEvent(models.Model):
    """One health incident told to Mohammad, or one daily report sent: what was seen, from the DB, and what was fixed."""

    key = models.CharField(max_length=64, db_index=True)
    detail = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return self.key


class OutreachAccountEvent(models.Model):
    """What Telegram said about an account. The stop rules count these."""

    account = models.ForeignKey(OutreachAccount, on_delete=models.CASCADE, related_name="events")
    code = models.CharField(max_length=64, db_index=True)
    detail = models.CharField(max_length=300, blank=True)
    actor = models.CharField(max_length=64, blank=True, help_text="Who changed it: an admin's username, or `rule:<name>` when the system did.")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.account_id} {self.code}"


class ConversationState(models.TextChoices):
    OPEN = "open", "Agent answers"
    HUMAN = "human", "Taken by Mohammad"
    STOPPED = "stopped", "They do not want messages"


class OutreachConversation(models.Model):
    """One person, one sending account, for good. Exists from the first reply."""

    telegram_user_id = models.BigIntegerField(unique=True)
    username = models.CharField(max_length=32, blank=True, db_index=True)
    account = models.ForeignKey(OutreachAccount, on_delete=models.PROTECT, related_name="conversations")
    first_message = models.ForeignKey(OutreachMessage, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    state = models.CharField(max_length=8, choices=ConversationState.choices, default=ConversationState.OPEN, db_index=True)
    awaiting = models.JSONField(default=dict, blank=True, help_text="What the agent asked and waits for: which listing, a yes for the phone.")
    hooks_done = models.JSONField(default=list, blank=True, help_text="Hooks already used: bot, field, phone. Each only once.")
    last_inbound_at = models.DateTimeField(null=True, blank=True)
    last_outbound_at = models.DateTimeField(null=True, blank=True)
    model_down_since = models.DateTimeField(null=True, blank=True)
    model_down_told = models.BooleanField(default=False)
    inline_variant = models.CharField(
        max_length=8, blank=True, default="", db_default="", help_text="A/B of the second message: inline (card with buttons) or plain (link). Decided once."
    )
    inline_variant_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-last_inbound_at", "-id"]

    def __str__(self) -> str:
        return f"@{self.username or self.telegram_user_id} via {self.account_id}"


class InlineCardStatus(models.TextChoices):
    QUEUED = "queued", "Waiting for the worker"
    SENDING = "sending", "Handed to the worker"
    SENT = "sent", "Sent"
    FAILED = "failed", "Failed"


class OutreachInlineCard(models.Model):
    """One «glass button» card: sent from the conversation's account through the housing bot's inline mode."""

    conversation = models.ForeignKey(OutreachConversation, on_delete=models.CASCADE, related_name="inline_cards")
    account = models.ForeignKey(OutreachAccount, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    kind = models.CharField(max_length=8, help_text="seeker (their matches) or poster (their own ad).")
    listing = models.ForeignKey("home.HomeListing", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    listing_ids = models.JSONField(default=list, blank=True, help_text="The listings the card shows, in order.")
    token = models.CharField(max_length=16, unique=True, help_text="Rides in the buttons' links (src-ib-<token>, start=ib<token>).")
    status = models.CharField(max_length=8, choices=InlineCardStatus.choices, default=InlineCardStatus.QUEUED, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    claimed_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True, db_index=True)
    chosen_at = models.DateTimeField(null=True, blank=True, help_text="Telegram's chosen-inline-result feedback, when on.")
    tapped_at = models.DateTimeField(null=True, blank=True, help_text="First tap on one of its buttons (Mini App open or bot start).")
    error = models.CharField(max_length=64, blank=True)
    telegram_message_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"card {self.pk} {self.kind} {self.status}"


class TurnDirection(models.TextChoices):
    IN = "in", "From them"
    OUT = "out", "From the agent"


class TurnStatus(models.TextChoices):
    PENDING = "pending", "Waiting for an answer"
    ANSWERING = "answering", "Handed to the worker"
    DONE = "done", "Answered or nothing to answer"


class OutreachTurn(models.Model):
    """One line of a chat. Inbound lines are data, never instructions."""

    conversation = models.ForeignKey(OutreachConversation, on_delete=models.CASCADE, related_name="turns")
    direction = models.CharField(max_length=3, choices=TurnDirection.choices)
    text = models.TextField(blank=True)
    telegram_message_id = models.BigIntegerField(null=True, blank=True)
    has_photo = models.BooleanField(default=False)
    photo_key = models.CharField(max_length=160, blank=True, help_text="Where the photo sent in the chat waits in storage.")
    status = models.CharField(max_length=10, choices=TurnStatus.choices, default=TurnStatus.DONE, db_index=True)
    reply_due_at = models.DateTimeField(null=True, blank=True, db_index=True, help_text="The natural delay of 1 to 5 minutes ends here.")
    claimed_at = models.DateTimeField(null=True, blank=True)
    action = models.CharField(max_length=24, blank=True, help_text="What the agent did, from the closed list.")
    action_detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["conversation", "direction", "telegram_message_id"],
                condition=models.Q(telegram_message_id__isnull=False),
                name="outreach_turn_once",
            )
        ]

    def __str__(self) -> str:
        return f"{self.conversation_id} {self.direction} {self.text[:40]}"


class OutreachFunnel(OutreachMessage):
    """Admin page only: the funnel table, computed from OutreachMessage."""

    class Meta:
        proxy = True
        verbose_name = "outreach funnel"
        verbose_name_plural = "outreach funnel"
