from django import forms
from django.contrib import admin, messages
from django.shortcuts import redirect
from django.urls import reverse
from unfold.admin import ModelAdmin

from home import status_posts
from home.guard import is_courier_channel
from home.models import (
    HomeArea,
    HomeSaved,
    HomeAlert,
    HomeAlertSent,
    HomeChannel,
    HomeListing,
    HomeListingEdit,
    HomeMedia,
    HomePost,
    HomePublication,
    HomeSettings,
    HomeSource,
    ListingStatus,
    MediaStatus,
)


SECRET_FIELDS = ("r2_secret_access_key", "bot_token", "webhook_secret")


FRESHNESS_DEFAULTS = {"expire_offer_days": 14, "expire_wanted_days": 21, "confirm_after_days": 7}


AI_SEARCH_DEFAULTS = {"ai_search_user_cap": 30, "ai_search_global_cap": 1500, "ai_search_timeout_seconds": 6, "search_log_retention_days": 90}


class HomeSettingsForm(forms.ModelForm):
    r2_secret_access_key = forms.CharField(
        label="R2 secret access key",
        required=False,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
        help_text="Create the R2 token with Object Read & Write on this bucket only.",
    )
    bot_token = forms.CharField(
        label="Home bot token",
        required=False,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
        help_text="Token of @chamedoon_home_bot from BotFather. Not the token of the courier bot.",
    )
    webhook_secret = forms.CharField(
        label="Home bot webhook secret",
        required=False,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
        help_text="1 to 256 characters: letters, digits, _ and -. Blank uses HOME_WEBHOOK_SECRET.",
    )

    class Meta:
        model = HomeSettings
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "alerts_daily_cap" in self.fields:
            # Blank keeps the saved cap, so older forms and scripts that leave it out still save.
            self.fields["alerts_daily_cap"].required = False
        for name in (*FRESHNESS_DEFAULTS, *AI_SEARCH_DEFAULTS):
            if name in self.fields:
                # Blank keeps the saved number, like the alert cap.
                self.fields[name].required = False
        for name in SECRET_FIELDS:
            if self.instance and getattr(self.instance, name):
                self.fields[name].help_text = (
                    "A secret is saved and is never shown. Leave blank to keep it, or type a new one to replace it."
                )

    def _keep(self, name: str) -> str:
        return self.cleaned_data.get(name) or getattr(self.instance, name)

    def clean_r2_secret_access_key(self) -> str:
        return self._keep("r2_secret_access_key")

    def clean_alerts_daily_cap(self) -> int:
        value = self.cleaned_data.get("alerts_daily_cap")
        return value if value else (self.instance.alerts_daily_cap or 10)

    def _keep_number(self, name: str) -> int:
        value = self.cleaned_data.get(name)
        return value if value else (getattr(self.instance, name) or FRESHNESS_DEFAULTS[name])

    def clean_expire_offer_days(self) -> int:
        return self._keep_number("expire_offer_days")

    def clean_expire_wanted_days(self) -> int:
        return self._keep_number("expire_wanted_days")

    def clean_confirm_after_days(self) -> int:
        return self._keep_number("confirm_after_days")

    def clean(self):
        cleaned = super().clean()
        for name, default in AI_SEARCH_DEFAULTS.items():
            if name in self.fields and not cleaned.get(name):
                cleaned[name] = getattr(self.instance, name) or default
        return cleaned

    def clean_webhook_secret(self) -> str:
        import re

        value = self._keep("webhook_secret").strip()
        if value and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
            raise forms.ValidationError("Use letters, digits, _ and - only (Telegram's rule for the secret token).")
        return value

    def clean_bot_token(self) -> str:
        value = self._keep("bot_token").strip()
        if value and ":" not in value:
            raise forms.ValidationError("That does not look like a bot token (it has the form 123456:ABC...).")
        return value


@admin.register(HomeSettings)
class HomeSettingsAdmin(ModelAdmin):
    form = HomeSettingsForm
    readonly_fields = ("snapshots_written_at", "snapshot_error")
    fieldsets = (
        (
            "Switches",
            {
                "fields": ("enabled", "ingest_enabled", "review_enabled", "media_enabled", "vision_enabled"),
                "description": "Take effect on the next run, with no redeploy. The master switch also stops the cron.",
            },
        ),
        ("Batch sizes", {"fields": ("lookback_days", "review_batch", "media_batch")}),
        ("AI review", {"fields": ("review_model", "review_workers", "review_gate_on")}),
        (
            "Photo storage (Cloudflare R2)",
            {
                "fields": (
                    "media_backend",
                    "r2_account_id",
                    "r2_bucket",
                    "r2_public_base",
                    "r2_access_key_id",
                    "r2_secret_access_key",
                ),
                "description": "Blank values fall back to the server environment. Photos are stored only when the backend is Cloudflare R2 and every value is filled.",
            },
        ),
        ("Photo reading (vision)", {"fields": ("vision_model",)}),
        (
            "Channel posting",
            {
                "fields": (
                    "bot_token",
                    "publish_enabled",
                    "feed_posts_on",
                    "publish_batch",
                    "publish_window_days",
                    "publish_daily_cap",
                    "publish_phone",
                    "channel_v2",
                ),
                "description": "Posts go to the housing channels only, through the housing bot. Keep posting off until the previews on the run page look right.",
            },
        ),
        (
            "Freshness",
            {
                "fields": ("freshness_enabled", "owner_checks_enabled", "expire_offer_days", "expire_wanted_days", "confirm_after_days"),
                "description": "The freshness step (part of every whole run, or step freshness) expires listings not seen again for these days, asks people who posted in the Mini App «هنوز موجوده؟», and retries channel edits of rented or reported listings.",
            },
        ),
        (
            "New Mini App",
            {
                "fields": ("admin_v3", "miniapp_v2", "miniapp_v2_allowlist", "web_login_on", "email_login_on", "contact_gate_on", "join_gate_poster", "snapshots_on", "snapshots_written_at", "snapshot_error", "maintenance_on", "maintenance_until", "alerts_api_on", "account_api_on", "posting_api_on", "smart_posting_on", "qa_user_ids", "post_daily_cap", "parse_daily_cap"),
            },
        ),
        ("Housing bot v2", {"fields": ("assistant_on", "bot_v2", "bot_v2_allowlist", "ai_search_enabled", "ai_search_emergency_stop", "search_model", "ai_search_user_cap", "ai_search_global_cap", "ai_search_timeout_seconds", "search_log_retention_days")}),
        (
            "Alerts (گوش به زنگ)",
            {
                "fields": ("alerts_enabled", "alerts_daily_cap", "webhook_secret"),
                "description": "The housing bot answers /start, /alerts, /search and /stop through its webhook (manage.py home_webhook). Alerts go out as the cron step alerts, only when switched on.",
            },
        ),
    )

    def has_add_permission(self, request) -> bool:
        return not HomeSettings.objects.exists()

    def has_delete_permission(self, request, obj=None) -> bool:
        return False

    def changelist_view(self, request, extra_context=None):
        return redirect(reverse("admin:home_homesettings_change", args=[HomeSettings.load().pk]))


@admin.register(HomeSource)
class HomeSourceAdmin(ModelAdmin):
    list_display = (
        "username",
        "country",
        "default_city",
        "default_currency",
        "kind",
        "enabled",
        "is_agency",
        "fetch_photos",
        "posts_7d",
        "accepted_7d",
        "last_run_at",
        "last_error",
    )
    list_filter = ("country", "enabled", "is_agency", "kind")
    list_editable = ("enabled",)
    search_fields = ("username", "title")
    actions = ("enable_selected", "disable_selected", "reread_from_start")
    fieldsets = (
        (None, {"fields": ("username", "title", "kind", "enabled", "is_agency", "fetch_photos")}),
        (
            "Defaults for posts that do not say",
            {"fields": ("country", "default_city", "default_region", "default_currency")},
        ),
        (
            "Private group",
            {
                "fields": ("invite_link",),
                "description": "For a private group, paste its invite link here. The member account must already be in the group.",
            },
        ),
        (
            "Reading state",
            {"fields": ("newest_message_id", "oldest_message_id", "backfill_complete", "last_run_at", "last_error")},
        ),
    )
    readonly_fields = ("newest_message_id", "oldest_message_id", "backfill_complete", "last_run_at", "last_error")

    def get_queryset(self, request):
        from home.status import sources_with_recent_counts

        return sources_with_recent_counts(super().get_queryset(request))

    @admin.display(description="Posts 7 d", ordering="posts_recent")
    def posts_7d(self, obj) -> int:
        return getattr(obj, "posts_recent", 0)

    @admin.display(description="Accepted 7 d", ordering="accepted_recent")
    def accepted_7d(self, obj) -> int:
        return getattr(obj, "accepted_recent", 0)

    @admin.action(description="Switch on selected")
    def enable_selected(self, request, queryset) -> None:
        self.message_user(request, f"Switched on {queryset.update(enabled=True)} source(s).", messages.SUCCESS)

    @admin.action(description="Switch off selected")
    def disable_selected(self, request, queryset) -> None:
        self.message_user(request, f"Switched off {queryset.update(enabled=False)} source(s).", messages.SUCCESS)

    @admin.action(description="Read again from the start of the lookback window")
    def reread_from_start(self, request, queryset) -> None:
        count = queryset.update(newest_message_id=None, oldest_message_id=None, backfill_complete=False)
        self.message_user(request, f"{count} source(s) will be read again; posts already stored are kept.", messages.SUCCESS)


SALE_WORDS = r"فروش|for sale|zu verkaufen|verkauf|à vendre|a vendre"


class SaleFilter(admin.SimpleListFilter):
    """Sale posts stay off the public board but are kept here. Before the «sale» reason existed they were filed as not_housing."""

    title = "sale posts"
    parameter_name = "sale"

    def lookups(self, request, model_admin):
        return (("yes", "Sale (reason «sale»)"), ("older", "Older not_housing that mention a sale"))

    def queryset(self, request, queryset):
        if self.value() == "yes":
            return queryset.filter(reject_reason="sale")
        if self.value() == "older":
            return queryset.filter(reject_reason="not_housing", text__iregex=SALE_WORDS)
        return queryset


@admin.register(HomePost)
class HomePostAdmin(ModelAdmin):
    list_display = ("posted_at", "source", "status", "reject_reason", "photo_count", "model", "telegram_message_id")
    list_filter = ("status", SaleFilter, "reject_reason", "source")
    search_fields = ("text", "author_username")
    date_hierarchy = "posted_at"
    actions = ("review_again",)
    readonly_fields = tuple(f.name for f in HomePost._meta.fields)

    def has_add_permission(self, request) -> bool:
        return False

    @admin.action(description="Send back to the AI review")
    def review_again(self, request, queryset) -> None:
        from home.models import PostStatus

        count = queryset.exclude(status=PostStatus.ACCEPTED).update(
            status=PostStatus.NEW, reject_reason="", error="", reviewed_at=None
        )
        self.message_user(request, f"{count} post(s) will be reviewed again on the next run.", messages.SUCCESS)


class ReportFilter(admin.SimpleListFilter):
    title = "reports"
    parameter_name = "reports"

    def lookups(self, request, model_admin):
        return (("scam", "Reported as a scam"), ("any", "Any report"), ("taken", "Said rented"), ("pending", "Channel edit waiting"))

    def queryset(self, request, queryset):
        value = self.value()
        if value == "scam":
            return queryset.filter(reports__reason="scam").distinct()
        if value == "any":
            return queryset.filter(reports__reason__in=["scam", "wrong", "duplicate", "other", "problem"]).distinct()
        if value == "taken":
            return queryset.filter(reports__reason="taken").distinct()
        if value == "pending":
            return queryset.filter(status_post_pending=True)
        return queryset


@admin.register(HomeArea)
class HomeAreaAdmin(ModelAdmin):
    list_display = ("canonical", "fa", "country", "city", "group", "rank", "lat", "lng")
    list_filter = ("country", "city")
    search_fields = ("canonical", "fa", "aliases")


@admin.register(HomeSaved)
class HomeSavedAdmin(ModelAdmin):
    list_display = ("user", "listing", "created_at")
    raw_id_fields = ("user", "listing")
    readonly_fields = ("created_at", "updated_at")


@admin.register(HomeListing)
class HomeListingAdmin(ModelAdmin):
    list_display = (
        "last_seen",
        "kind",
        "property_type",
        "rental_mode",
        "city",
        "area",
        "price_amount",
        "price_currency",
        "price_basis",
        "lister_type",
        "status",
        "needs_review",
    )
    list_filter = ("country", "region", "kind", "property_type", "rental_mode", "status", ReportFilter, "needs_review", "lister_type", "channel")
    search_fields = ("city", "area", "summary_fa", "contact_telegram", "contact_phone")
    ordering = ("-last_seen",)
    actions = ("approve_selected", "mark_expired", "skip_posting", "restore_reported", "take_contact_out_of_posts")
    readonly_fields = (
        "post",
        "canonical",
        "dedup_key",
        "first_seen",
        "last_seen",
        "created_at",
        "updated_at",
        "vision_at",
        "channel",
        "channel_message_id",
        "channel_message_ids",
        "published_at",
        "publish_attempts",
        "publish_error",
        "last_confirmed_at",
        "confirm_asked_at",
        "rented_at",
        "status_post",
        "status_post_pending",
        "status_post_error",
        "contact_edit_queued_at",
        "contact_edit_done_at",
    )

    @admin.action(description="Take the contact out of the old channel posts (contact gate must be on)")
    def take_contact_out_of_posts(self, request, queryset) -> None:
        result = status_posts.queue_contact_edits(queryset)
        if result.get("skipped"):
            self.message_user(request, f"Nothing queued: {result['skipped']}.", level="warning")
            return
        self.message_user(request, f"Queued {result['queued']}. {result['waiting']} listings now wait; the housing job edits them, a few per run.")

    @admin.action(description="Approve (clear the review flag)")
    def approve_selected(self, request, queryset) -> None:
        self.message_user(request, f"Approved {queryset.update(needs_review=False, review_note='')} listing(s).", messages.SUCCESS)

    @admin.action(description="Do not post to the channel")
    def skip_posting(self, request, queryset) -> None:
        from django.utils import timezone

        count = queryset.filter(published_at__isnull=True).update(
            published_at=timezone.now(), publish_error="skipped by admin"
        )
        self.message_user(request, f"{count} listing(s) will not be posted.", messages.SUCCESS)

    @admin.action(description="Reported listing is fine: show it again and restore its channel posts")
    def restore_reported(self, request, queryset) -> None:
        from home.freshness import restore

        count = 0
        for listing in queryset.filter(status=ListingStatus.REPORTED).select_related("post", "post__source"):
            restore(listing)
            count += 1
        self.message_user(request, f"Restored {count} listing(s).", messages.SUCCESS)

    @admin.action(description="Mark as expired")
    def mark_expired(self, request, queryset) -> None:
        HomeListingEdit.objects.filter(listing__in=queryset).delete()
        self.message_user(request, f"Expired {queryset.update(status=ListingStatus.EXPIRED)} listing(s).", messages.SUCCESS)


@admin.register(HomeMedia)
class HomeMediaAdmin(ModelAdmin):
    list_display = ("created_at", "source", "post", "position", "status", "width", "height", "file_size", "error")
    list_filter = ("status", "source")
    search_fields = ("error", "storage_key")
    actions = ("retry_failed",)
    readonly_fields = tuple(f.name for f in HomeMedia._meta.fields)

    def has_add_permission(self, request) -> bool:
        return False

    @admin.action(description="Try failed photos again")
    def retry_failed(self, request, queryset) -> None:
        count = queryset.filter(status=MediaStatus.FAILED).update(status=MediaStatus.PENDING, error="")
        self.message_user(request, f"{count} photo(s) will be fetched again.", messages.SUCCESS)


class HomeChannelForm(forms.ModelForm):
    class Meta:
        model = HomeChannel
        fields = ("country", "city", "aliases", "active_from", "username", "chat_id", "enabled", "group_chat_id", "group_username", "group_title", "feed_stopped_at")

    def clean_username(self) -> str:
        username = self.cleaned_data["username"].strip().lstrip("@")
        if is_courier_channel(username):
            raise forms.ValidationError("That is the courier channel. Housing never posts there.")
        return username

    def clean_chat_id(self):
        chat_id = self.cleaned_data.get("chat_id")
        if chat_id and is_courier_channel("", chat_id):
            raise forms.ValidationError("That is a courier channel. Housing never posts there.")
        return chat_id


@admin.register(HomeChannel)
class HomeChannelAdmin(ModelAdmin):
    form = HomeChannelForm
    list_display = (
        "username",
        "country",
        "city",
        "alias_list",
        "active_from",
        "enabled",
        "posts_24h",
        "posts_7d",
        "verified_at",
        "last_error",
    )
    list_display_links = ("username",)
    list_editable = ("enabled",)
    list_filter = ("country", "enabled")
    search_fields = ("username", "city", "aliases")
    actions = ("check_access", "enable_selected", "disable_selected")

    def get_queryset(self, request):
        from home.status import channels_with_recent_counts

        return channels_with_recent_counts(super().get_queryset(request))

    @admin.display(description="Aliases")
    def alias_list(self, obj) -> str:
        names = sorted(obj.names() - {obj.city.strip().casefold()}) if obj.city else []
        shown = ", ".join(names[:3])
        return f"{shown} +{len(names) - 3} more" if len(names) > 3 else shown

    @admin.display(description="Posts 24 h", ordering="posts_24h")
    def posts_24h(self, obj) -> int:
        return getattr(obj, "posts_24h", 0)

    @admin.display(description="Posts 7 d", ordering="posts_7d")
    def posts_7d(self, obj) -> int:
        return getattr(obj, "posts_7d", 0)

    @admin.action(description="Publish on (switch on selected)")
    def enable_selected(self, request, queryset) -> None:
        self.message_user(request, f"Switched on {queryset.update(enabled=True)} channel(s).", messages.SUCCESS)

    @admin.action(description="Publish off (switch off selected)")
    def disable_selected(self, request, queryset) -> None:
        self.message_user(request, f"Switched off {queryset.update(enabled=False)} channel(s).", messages.SUCCESS)

    @admin.action(description="Check that the housing bot can post here")
    def check_access(self, request, queryset) -> None:
        from home.publish import verify_channel

        for channel in queryset:
            problem = verify_channel(channel)
            if problem:
                self.message_user(request, f"@{channel.username}: {problem}", messages.ERROR)
            else:
                self.message_user(request, f"@{channel.username}: the bot is an admin and can post.", messages.SUCCESS)


@admin.register(HomePublication)
class HomePublicationAdmin(ModelAdmin):
    list_display = ("listing", "channel", "published_at", "attempts", "error")
    list_filter = ("channel",)
    raw_id_fields = ("listing",)
    ordering = ("-created_at",)


@admin.register(HomeListingEdit)
class HomeListingEditAdmin(ModelAdmin):
    """Owners' edits review held. The old version stays up until one is approved here; deleting a row refuses it."""

    list_display = ("listing", "review_note", "created_at", "updated_at")
    raw_id_fields = ("listing",)
    actions = ("approve_edits",)

    @admin.action(description="Approve: the new version goes live")
    def approve_edits(self, request, queryset) -> None:
        from home.alerts import find_user
        from home.owner_posts import FieldProblem, PostRefused, apply_edit
        from home.uploads import UploadError

        for edit in queryset.select_related("listing__post__source"):
            try:
                apply_edit(edit.listing, edit.form, edit.text, edit.photo_ids, find_user(edit.listing.post.author_id))
            except (PostRefused, UploadError) as exc:
                self.message_user(request, f"Listing {edit.listing_id} not approved: {exc.code}.", messages.ERROR)
            except FieldProblem as exc:
                self.message_user(request, f"Listing {edit.listing_id} not approved: {exc.field} {exc.code}.", messages.ERROR)


@admin.register(HomeAlert)
class HomeAlertAdmin(ModelAdmin):
    list_display = ("telegram_user_id", "country", "city", "max_price", "currency", "property_types", "term", "area", "active", "paused_until", "wanted_listing", "created_at", "last_notified_at")
    list_filter = ("active", "country", "city", "term")
    search_fields = ("telegram_user_id", "city", "area")
    raw_id_fields = ("user", "wanted_listing")


@admin.register(HomeAlertSent)
class HomeAlertSentAdmin(ModelAdmin):
    list_display = ("telegram_user_id", "listing", "alert", "status", "sent_at", "seen_at", "feedback", "feedback_reason", "error")
    list_filter = ("status", "feedback", "feedback_reason")
    search_fields = ("telegram_user_id",)
    raw_id_fields = ("listing", "alert")


from home import admin_v3  # noqa: E402,F401 - registers the Admin3 pages
from home import admin_feedposts  # noqa: E402,F401 - registers the automatic home posts
