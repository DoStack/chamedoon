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
    group = models.ForeignKey("adminyar.TargetGroup", null=True, blank=True, on_delete=models.SET_NULL, related_name="touches", help_text="The outside group whose short link brought them.")
    first = models.BooleanField(default=False, help_text="The person's first touch with any admin link.")
    new_user = models.BooleanField(default=False, help_text="No housing bot or Mini App record of this person before.")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["telegram_user_id", "admin_user", "via", "channel", "group"], name="adminyar_touch_once_v2")]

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
    """An outside Telegram group our admins forward channel posts into. Its short link chamedoon.info/<code> leads to
    the channel through an invite link named g:<code>, so clicks and joins count for this group."""

    code = models.SlugField(max_length=16, unique=True, help_text="City + number, e.g. hamburg3: chamedoon.info/hamburg3")
    username = models.CharField(max_length=64, blank=True, db_index=True, help_text="Public username without @; blank for a private group.")
    chat_id = models.BigIntegerField(null=True, blank=True, help_text="Internal id of a private group (from a t.me/c/<id>/<msg> link).")
    title = models.CharField(max_length=128, blank=True)
    channel = models.ForeignKey("home.HomeChannel", on_delete=models.PROTECT, related_name="+", help_text="Our channel its short link opens.")
    invite_link = models.URLField(max_length=128, blank=True, help_text="Invite link g:<code> made by the housing bot; blank: the public channel link.")
    created_by = models.ForeignKey(AdminUser, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["code"]

    def __str__(self) -> str:
        return f"{self.code} ({self.username or self.chat_id or self.title})"

    @property
    def label(self) -> str:
        return f"@{self.username}" if self.username else (self.title or f"c/{self.chat_id}")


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

    class Meta:
        ordering = ["-posted_at"]
        constraints = [models.UniqueConstraint(fields=["group", "group_message_id"], name="adminyar_forward_once")]

    def __str__(self) -> str:
        return f"{self.group.code} #{self.group_message_id}"

    @property
    def link(self) -> str:
        g = self.group
        return f"https://t.me/{g.username}/{self.group_message_id}" if g.username else f"https://t.me/c/{g.chat_id}/{self.group_message_id}"


class LinkClick(models.Model):
    """One open of chamedoon.info/<code>. No IP or user is stored. `preview`: Telegram or another bot fetching a preview."""

    group = models.ForeignKey(TargetGroup, on_delete=models.CASCADE, related_name="clicks")
    preview = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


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
