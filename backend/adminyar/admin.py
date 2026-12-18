from django.contrib import admin

from django import forms

from adminyar.models import AdForward, AdLaneState, AdminInvite, AdminTouch, AdminUser, AuditLog, ChannelAdminEvent, ChannelDayStats, ForwardLog, ReadyPost, TargetGroup
from adminyar.posts import blocked


class ReadyPostForm(forms.ModelForm):
    class Meta:
        model = ReadyPost
        fields = ("category", "channel", "message_id", "title", "enabled")

    def clean_title(self):
        title = self.cleaned_data["title"]
        if blocked(title):
            raise forms.ValidationError("The scam-safety tips post was rejected (decisions.md 2026-11-11) and is never offered.")
        return title


@admin.register(ReadyPost)
class ReadyPostAdmin(admin.ModelAdmin):
    form = ReadyPostForm
    list_display = ("title", "category", "channel", "message_id", "enabled", "views", "views_at")
    list_filter = ("category", "enabled", "channel")
    readonly_fields = ("views", "views_at", "created_at")


@admin.register(AdminUser)
class AdminUserAdmin(admin.ModelAdmin):
    list_display = ("telegram_user_id", "name", "role", "team_account", "code", "active", "last_seen")
    list_filter = ("role", "active", "team_account")
    search_fields = ("name", "telegram_user_id")


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "telegram_user_id", "admin_user", "action", "result")
    list_filter = ("action",)
    search_fields = ("telegram_user_id", "result")
    readonly_fields = ("telegram_user_id", "admin_user", "action", "args", "result", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AdminTouch)
class AdminTouchAdmin(admin.ModelAdmin):
    list_display = ("created_at", "admin_user", "via", "telegram_user_id", "channel", "first", "new_user")
    list_filter = ("admin_user", "via", "first", "new_user")
    search_fields = ("telegram_user_id",)
    readonly_fields = ("telegram_user_id", "admin_user", "via", "start_param", "channel", "first", "new_user", "created_at")

    def has_add_permission(self, request):
        return False


@admin.register(AdminInvite)
class AdminInviteAdmin(admin.ModelAdmin):
    list_display = ("admin_user", "channel", "link", "name", "created_at")
    list_filter = ("admin_user",)
    readonly_fields = ("admin_user", "channel", "link", "name", "created_at")

    def has_add_permission(self, request):
        return False


@admin.register(TargetGroup)
class TargetGroupAdmin(admin.ModelAdmin):
    list_display = ("username", "chat_id", "title", "channel", "ad_allowed", "ad_status", "ad_stop_reason", "created_by", "created_at")
    list_filter = ("ad_allowed", "ad_status", "channel")
    search_fields = ("username", "title")
    readonly_fields = ("created_by", "created_at", "ad_source", "ad_synced_at", "ad_stopped_at")
    actions = ("stop_ad_forwards", "resume_ad_forwards")

    @admin.action(description="Ad lane: stop forwards into the selected groups")
    def stop_ad_forwards(self, request, queryset):
        from adminyar.adgroups import results

        for group in queryset.filter(ad_allowed=True):
            results.stop_group(group, f"stopped by {request.user.get_username()}")

    @admin.action(description="Ad lane: resume forwards into the selected groups")
    def resume_ad_forwards(self, request, queryset):
        from adminyar.adgroups import results

        for group in queryset.filter(ad_allowed=True):
            results.resume_group(group)


@admin.register(AdForward)
class AdForwardAdmin(admin.ModelAdmin):
    list_display = ("due_at", "group", "channel", "kind", "status", "error", "done_at")
    list_filter = ("status", "kind", "channel")
    search_fields = ("group__username",)
    readonly_fields = [f.name for f in AdForward._meta.fields]

    def has_add_permission(self, request):
        return False


@admin.register(AdLaneState)
class AdLaneStateAdmin(admin.ModelAdmin):
    list_display = ("enabled", "account", "paused_until", "account_stop_until", "stop_reason", "winner", "sheet_synced_at")
    readonly_fields = ("paused_until", "account_stop_until", "stop_reason", "stopped_since", "told_at", "winner", "winner_yield", "retest_until", "decided_at", "sheet_synced_at", "sheet_note")
    actions = ("resume_lane",)

    def has_add_permission(self, request):
        return not AdLaneState.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.action(description="Resume the lane now (clears pause and account stop)")
    def resume_lane(self, request, queryset):
        from adminyar.adgroups import results

        results.resume_lane()


@admin.register(ForwardLog)
class ForwardLogAdmin(admin.ModelAdmin):
    list_display = ("posted_at", "group", "admin_user", "channel", "channel_message_id", "views_start", "views_24h", "views_48h", "alive", "check_note")
    list_filter = ("source", "alive", "admin_user")
    search_fields = ("group__username", "group__title")
    readonly_fields = [f.name for f in ForwardLog._meta.fields]

    def has_add_permission(self, request):
        return False


@admin.register(ChannelAdminEvent)
class ChannelAdminEventAdmin(admin.ModelAdmin):
    list_display = ("date", "channel", "kind", "invite_title", "telegram_user_id")
    list_filter = ("channel", "kind")
    readonly_fields = [f.name for f in ChannelAdminEvent._meta.fields]

    def has_add_permission(self, request):
        return False


@admin.register(ChannelDayStats)
class ChannelDayStatsAdmin(admin.ModelAdmin):
    list_display = ("day", "channel", "views_by_source", "new_followers_by_source", "joined", "left")
    list_filter = ("channel",)
    readonly_fields = [f.name for f in ChannelDayStats._meta.fields]

    def has_add_permission(self, request):
        return False
