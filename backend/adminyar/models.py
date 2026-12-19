"""@Chamedoon_adminyar_bot: who may use it, and what they did. Plan: projects/chamedoon/ADMINYAR-PLAN.md section 3."""

from __future__ import annotations

from django.db import models


class AdminRole(models.TextChoices):
    ADMIN = "admin", "Admin"
    OWNER = "owner", "Owner"


class AdminUser(models.Model):
    """One Telegram account allowed to talk to the bot. Team accounts carry `team_account` (sara, saeid, ...)."""

    telegram_user_id = models.BigIntegerField(unique=True)
    name = models.CharField(max_length=64, blank=True)
    role = models.CharField(max_length=8, choices=AdminRole.choices, default=AdminRole.ADMIN)
    team_account = models.CharField(max_length=32, blank=True, help_text="sara / saeid / niloofar / monis / fateme / mahtab, blank for a personal account.")
    code = models.SlugField(
        max_length=16, unique=True, null=True, blank=True,
        help_text="Tag in this admin's links (t.me/chamedoon_home_bot?start=a_<code>). Blank: set on first use from the team account or name.",
    )
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["role", "name"]

    def __str__(self) -> str:
        return f"{self.name or self.telegram_user_id} ({self.role})"


class AuditLog(models.Model):
    """Every button and action in the bot: who, what, with which arguments, and the result. Append-only."""

    telegram_user_id = models.BigIntegerField(db_index=True)
    admin_user = models.ForeignKey(AdminUser, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit")
    action = models.CharField(max_length=48, db_index=True)
    args = models.JSONField(default=dict, blank=True)
    result = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.telegram_user_id} {self.action} {self.result}"


class ReadyCategory(models.TextChoices):
    INTRO = "intro", "معرفی"
    GUIDE = "guide", "راهنما"


class ReadyPost(models.Model):
    """An intro or guide post already published in one of our channels; the admin forwards it to a person.

    Weekly, monthly and country posts are not listed here: the bot reads them from home_contentpost.
    """

    category = models.CharField(max_length=8, choices=ReadyCategory.choices)
    channel = models.ForeignKey("home.HomeChannel", on_delete=models.CASCADE, related_name="ready_posts")
    message_id = models.BigIntegerField(help_text="The post's number in the channel: t.me/<channel>/<this number>.")
    title = models.CharField(max_length=80, help_text="Short name the admin sees on the button.")
    enabled = models.BooleanField(default=True)
    views = models.PositiveIntegerField(null=True, blank=True)
    views_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["category", "-created_at"]
        constraints = [models.UniqueConstraint(fields=["channel", "message_id"], name="adminyar_readypost_once")]

    def __str__(self) -> str:
        return f"{self.get_category_display()}: {self.title}"


class TouchVia(models.TextChoices):
    BOT = "bot", "Home bot start"
    APP = "app", "Mini App open"
    JOIN = "join", "Channel join"


class AdminTouch(models.Model):
    """A person reached us through one admin's link: home bot /start a_<code>, a Mini App link with src-a-<code>, or
    that admin's channel invite link. One row per person per admin per way in; the person's first row overall is
    their first touch (`first`)."""

    telegram_user_id = models.BigIntegerField(db_index=True)
    admin_user = models.ForeignKey(AdminUser, on_delete=models.CASCADE, related_name="touches")
    via = models.CharField(max_length=4, choices=TouchVia.choices)
    start_param = models.CharField(max_length=64, blank=True)
    channel = models.ForeignKey("home.HomeChannel", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    first = models.BooleanField(default=False, help_text="The person's first touch with any admin link.")
    new_user = models.BooleanField(default=False, help_text="No housing bot or Mini App record of this person before.")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["telegram_user_id", "admin_user", "via", "channel"], name="adminyar_touch_once")]

    def __str__(self) -> str:
        return f"{self.telegram_user_id} via {self.via} <- {self.admin_user_id}"


class AdminInvite(models.Model):
    """One admin's own invite link to one of our channels, made by the housing bot (createChatInviteLink, name a:<code>)."""

    admin_user = models.ForeignKey(AdminUser, on_delete=models.CASCADE, related_name="invites")
    channel = models.ForeignKey("home.HomeChannel", on_delete=models.CASCADE, related_name="+")
    link = models.URLField(max_length=128)
    name = models.CharField(max_length=32)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["admin_user", "channel"], name="adminyar_invite_once")]

    def __str__(self) -> str:
        return f"{self.name} {self.link}"


# --- forwards into outside groups (projects/chamedoon/exec/FORWARD-ATTRIBUTION-PROPOSAL-2026-12-01.md) ----------
class TargetGroup(models.Model):
    """An outside Telegram group our admins forward channel posts into (only the forward, no extra message)."""

    username = models.CharField(max_length=64, blank=True, db_index=True, help_text="Public username without @; blank for a private group.")
    chat_id = models.BigIntegerField(null=True, blank=True, help_text="Internal id of a private group (from a t.me/c/<id>/<msg> link).")
    title = models.CharField(max_length=128, blank=True)
    channel = models.ForeignKey("home.HomeChannel", on_delete=models.PROTECT, related_name="+", help_text="Our channel whose posts go there (its city).")
    created_by = models.ForeignKey(AdminUser, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    # Ad-groups lane (brief 2026-12-17): groups Mohammad marked «قابل تبلیغ» in the tracker sheet. monis forwards one real
    # post a day into each of them (adminyar.adgroups). `ad_allowed` follows the sheet; `ad_status` is the lane's own switch.
    ad_allowed = models.BooleanField(default=False, db_index=True, help_text="Marked «قابل تبلیغ» in the sheet: the ad lane forwards into it.")
    ad_status = models.CharField(max_length=8, default="active", help_text="active or stopped. Stopped groups get no forward until someone resumes them.")
    ad_stop_reason = models.CharField(max_length=160, blank=True)
    ad_stopped_at = models.DateTimeField(null=True, blank=True)
    ad_tz = models.CharField(max_length=40, blank=True, help_text="Clock of the group's city (quiet hours); blank: the channel's city.")
    ad_source = models.CharField(max_length=16, blank=True, help_text="sheet when the row came from the tracker sheet.")
    ad_synced_at = models.DateTimeField(null=True, blank=True)
    # Same-day retry and account fallback (Mohammad 2026-12-18): what this group refuses, and which accounts cannot write in it.
    ad_account = models.CharField(max_length=32, blank=True, help_text="Account that last forwarded into this group; blank: the lane account.")
    ad_blocked = models.JSONField(default=dict, blank=True, help_text='{"monis": "2026-12-18"}: accounts that cannot write here (given another chance after 14 days).')
    ad_refused = models.JSONField(default=list, blank=True, help_text='Media the group refuses: ["video"], ["photo"], ["text"]. Posts with it are not planned.')

    class Meta:
        ordering = ["username"]

    def __str__(self) -> str:
        return self.label

    @property
    def label(self) -> str:
        return f"@{self.username}" if self.username else (self.title or f"c/{self.chat_id}")


class AdMember(models.Model):
    """Which of our outreach accounts is in which ad group, and whether it can write there (2026-12-18, group send resilience).
    One row per (group, account). The lane account (monis) counts as a member without a row until a row says otherwise."""

    STATES = ("pending", "member", "banned", "no_write", "private", "request_sent", "full", "flood", "left", "error")

    group = models.ForeignKey(TargetGroup, on_delete=models.CASCADE, related_name="members")
    account = models.CharField(max_length=32)
    state = models.CharField(max_length=16, default="pending", help_text="pending, member, banned, no_write, private, request_sent, full, flood, left, error")
    can_write = models.BooleanField(default=False)
    tried_at = models.DateTimeField(null=True, blank=True, help_text="Last join attempt.")
    joined_at = models.DateTimeField(null=True, blank=True)
    until = models.DateTimeField(null=True, blank=True, help_text="Not tried again before this.")
    error = models.CharField(max_length=120, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["group", "account"], name="adminyar_admember_once")]

    def __str__(self) -> str:
        return f"{self.account} in {self.group_id}: {self.state}"


class ForwardLog(models.Model):
    """One forward of a channel post into an outside group, as the admin reported it (message link) or an agent ran it.
    Views: the forwarded copy shows the channel post's own counter, so the numbers are the post's views at that time."""

    group = models.ForeignKey(TargetGroup, on_delete=models.CASCADE, related_name="forwards")
    group_message_id = models.BigIntegerField()
    admin_user = models.ForeignKey(AdminUser, null=True, blank=True, on_delete=models.SET_NULL, related_name="forwards")
    account = models.CharField(max_length=32, blank=True, help_text="Team account that sent it, when known.")
    source = models.CharField(max_length=8, default="human", help_text="human (adminyar) or agent (missions).")
    channel = models.ForeignKey("home.HomeChannel", null=True, blank=True, on_delete=models.SET_NULL, related_name="+", help_text="Channel of the forwarded post (read from the message).")
    channel_message_id = models.BigIntegerField(null=True, blank=True)
    posted_at = models.DateTimeField(db_index=True)
    views_start = models.PositiveIntegerField(null=True, blank=True, help_text="Post views when the forward was first read.")
    views_start_at = models.DateTimeField(null=True, blank=True)
    views_24h = models.PositiveIntegerField(null=True, blank=True)
    views_48h = models.PositiveIntegerField(null=True, blank=True)
    alive = models.BooleanField(null=True, blank=True, help_text="Still in the group at the last check; None: not checked or not readable.")
    checked_at = models.DateTimeField(null=True, blank=True)
    check_note = models.CharField(max_length=120, blank=True)
    reported_at = models.DateTimeField(null=True, blank=True, help_text="When the admin got the 24 h result.")
    created_at = models.DateTimeField(auto_now_add=True)
    # Ad lane (source "ad"): the kind of post, whether it stayed 1 h after, and what the group did with it.
    kind = models.CharField(max_length=8, blank=True, db_index=True, help_text="Post kind (single, three, demand, weekly, country) for ad-lane forwards.")
    stay_1h = models.BooleanField(null=True, blank=True, help_text="Still in the group 1 h after the forward; None: not checked.")
    stay_24h = models.BooleanField(null=True, blank=True, help_text="Still in the group 24 h after the forward; None: not checked.")
    stay_72h = models.BooleanField(null=True, blank=True, help_text="Still in the group 72 h after the forward; None: not checked.")
    gone_at = models.DateTimeField(null=True, blank=True, help_text="First check that found the forwarded copy gone.")
    reactions = models.PositiveIntegerField(null=True, blank=True, help_text="Reactions on the forwarded copy, when readable.")
    replies = models.PositiveIntegerField(null=True, blank=True, help_text="Replies under the forwarded copy, when readable.")

    class Meta:
        ordering = ["-posted_at"]
        constraints = [models.UniqueConstraint(fields=["group", "group_message_id"], name="adminyar_forward_once")]

    def __str__(self) -> str:
        return f"{self.group.code} #{self.group_message_id}"

    @property
    def link(self) -> str:
        g = self.group
        return f"https://t.me/{g.username}/{self.group_message_id}" if g.username else f"https://t.me/c/{g.chat_id}/{self.group_message_id}"


# --- our own copy of Telegram channel data (Telegram keeps the admin log only 48 h) ---------------------------------
class ChannelAdminEvent(models.Model):
    """One admin-log event of our channel: join, leave, join by invite link, post deleted or edited."""

    channel = models.ForeignKey("home.HomeChannel", on_delete=models.CASCADE, related_name="+")
    event_id = models.BigIntegerField()
    date = models.DateTimeField(db_index=True)
    kind = models.CharField(max_length=48, db_index=True)
    telegram_user_id = models.BigIntegerField(null=True, blank=True, help_text="The member (joins/leaves) or the admin who acted.")
    invite_title = models.CharField(max_length=64, blank=True, help_text="Name of the invite link used to join, e.g. g:hamburg3.")
    invite_link = models.CharField(max_length=128, blank=True)
    message_id = models.BigIntegerField(null=True, blank=True)
    captured_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date"]
        constraints = [models.UniqueConstraint(fields=["channel", "event_id"], name="adminyar_adminevent_once")]

    def __str__(self) -> str:
        return f"{self.channel_id} {self.kind} {self.date:%Y-%m-%d %H:%M}"


class ChannelDayStats(models.Model):
    """One day of Telegram's channel statistics graphs, kept so the history outlives Telegram's window."""

    channel = models.ForeignKey("home.HomeChannel", on_delete=models.CASCADE, related_name="+")
    day = models.DateField(db_index=True)
    views_by_source = models.JSONField(default=dict, blank=True, help_text='e.g. {"Groups": 40, "Followers": 25}')
    new_followers_by_source = models.JSONField(default=dict, blank=True)
    joined = models.IntegerField(null=True, blank=True)
    left = models.IntegerField(null=True, blank=True)
    captured_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-day"]
        constraints = [models.UniqueConstraint(fields=["channel", "day"], name="adminyar_channelday_once")]

    def __str__(self) -> str:
        return f"{self.channel_id} {self.day}"


class PostViewSnapshot(models.Model):
    """Views and forwards of one channel post at one time. A row is written only when the numbers changed."""

    channel = models.ForeignKey("home.HomeChannel", on_delete=models.CASCADE, related_name="+")
    message_id = models.BigIntegerField()
    views = models.PositiveIntegerField()
    forwards = models.PositiveIntegerField(default=0)
    at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ["-at"]
        indexes = [models.Index(fields=["channel", "message_id", "at"], name="adminyar_snap_post_at")]


# --- ad-groups lane ------------------------------------------------------------------------------------------------
class AdForwardStatus(models.TextChoices):
    PENDING = "pending", "Waits for its hour"
    CLAIMED = "claimed", "Handed to the worker"
    SENT = "sent", "Forwarded"
    FAILED = "failed", "Could not be forwarded"
    CANCELLED = "cancelled", "Cancelled"


class AdForward(models.Model):
    """One planned forward of the ad lane: this group, this post kind, this day. The backend plans it, monis' worker runs it."""

    group = models.ForeignKey(TargetGroup, on_delete=models.CASCADE, related_name="ad_forwards")
    channel = models.ForeignKey("home.HomeChannel", on_delete=models.CASCADE, related_name="+")
    kind = models.CharField(max_length=8)
    message_ids = models.JSONField(default=list, help_text="Post message ids in the channel (an album has several).")
    day = models.DateField(db_index=True, help_text="Day it was planned for (UTC).")
    due_at = models.DateTimeField(db_index=True)
    status = models.CharField(max_length=10, choices=AdForwardStatus.choices, default=AdForwardStatus.PENDING, db_index=True)
    account = models.CharField(max_length=32, default="monis")
    claimed_at = models.DateTimeField(null=True, blank=True)
    done_at = models.DateTimeField(null=True, blank=True)
    group_message_id = models.BigIntegerField(null=True, blank=True)
    error = models.CharField(max_length=160, blank=True)
    forward = models.OneToOneField(ForwardLog, null=True, blank=True, on_delete=models.SET_NULL, related_name="ad_plan")
    tries = models.JSONField(default=list, blank=True, help_text="Every attempt of this day: [{account, kind, at, error}]. A retry reuses this row, so a day never sends twice.")
    skips = models.JSONField(default=list, blank=True, help_text="When no account could send: [{account, status: tried|skipped|ok, why}] for every ad account, as of the last look.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-due_at", "-id"]
        constraints = [models.UniqueConstraint(fields=["group", "day"], name="adminyar_adforward_group_day")]

    def __str__(self) -> str:
        return f"{self.group.label} {self.kind} {self.day}"


class AdForwardView(models.Model):
    """The channel post's own view counter, read by the account that forwarded it: just before (`before`), then 1, 6, 24 and 72 h later.
    Gain of a stage = its views minus `before`. Two forwards of the same post close together share the gain (see adgroups.yieldviews)."""

    ad_forward = models.ForeignKey(AdForward, on_delete=models.CASCADE, related_name="view_stages")
    stage = models.CharField(max_length=8)
    views = models.PositiveIntegerField(null=True, blank=True)
    forwards = models.PositiveIntegerField(null=True, blank=True, help_text="Telegram's public forward counter of the post, when it shows one.")
    error = models.CharField(max_length=60, blank=True)
    taken_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["ad_forward", "stage"], name="adminyar_adforwardview_stage")]

    def __str__(self) -> str:
        return f"{self.ad_forward_id} {self.stage} {self.views}"


class AdLaneState(models.Model):
    """One row (pk 1): the lane's switches, stop timers and the winner decision."""

    enabled = models.BooleanField(default=False, help_text="Master switch of the ad-groups lane.")
    account = models.CharField(max_length=32, default="monis")
    paused_until = models.DateTimeField(null=True, blank=True, help_text="3 groups stopped in 7 days: the whole lane waits until this.")
    account_stop_until = models.DateTimeField(null=True, blank=True, help_text="monis hit a Telegram limit: no ad forwards until this (72 h).")
    stop_reason = models.CharField(max_length=160, blank=True)
    stopped_since = models.DateTimeField(null=True, blank=True, help_text="Since when the lane has sent nothing because of a stop.")
    told_at = models.DateTimeField(null=True, blank=True, help_text="When Mohammad was last told about a stop.")
    winner = models.JSONField(default=dict, blank=True, help_text='{"CA": "single", "DE": "weekly"} or {"ALL": ...}; empty: every kind rotates.')
    retest_until = models.DateTimeField(null=True, blank=True, help_text="All kinds rotate again until this (winner yield dropped).")
    winner_yield = models.JSONField(default=dict, blank=True, help_text="Yield per forward the winner had when it was chosen, per scope.")
    decided_at = models.DateTimeField(null=True, blank=True)
    sheet_synced_at = models.DateTimeField(null=True, blank=True)
    sheet_note = models.CharField(max_length=200, blank=True)

    class Meta:
        verbose_name = "ad lane"

    @classmethod
    def load(cls) -> "AdLaneState":
        row, _ = cls.objects.get_or_create(pk=1)
        return row
