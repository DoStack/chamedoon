"""Admin list of the automatic home posts: what went out, what was stopped and why, and three actions.

The engine (`home.feedposts`) writes, checks and sends these posts by itself. Here a person can only:

- stop an open post (draft or approved): it never goes out;
- skip an approved post: it moves to the next slot of its channel (12:00 or 20:00 local time);
- send again a closed post (rejected, failed, expired, or one stopped here): it goes through the same checks as every
  post (`gate.check_post`, model check included) and only then waits for the next send round.

Every action is checked on the server (staff with the change permission, status of each post) and written to the log
with the name of the person. Nothing here edits the engine's own files.
"""

from __future__ import annotations

import logging

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.utils import timezone
from unfold.admin import ModelAdmin

from home.feedposts import gate, plan
from home.models import FeedPostStatus, HomeFeedPost

log = logging.getLogger(__name__)

STOP_FROM = (FeedPostStatus.DRAFT, FeedPostStatus.ASKED, FeedPostStatus.APPROVED)
SKIP_FROM = (FeedPostStatus.APPROVED,)
AGAIN_FROM = (FeedPostStatus.REJECTED, FeedPostStatus.FAILED, FeedPostStatus.EXPIRED)
STOPPED_PREFIX = "stopped by "
SKIPPED_PREFIX = "skipped by "


def _who(request) -> str:
    return request.user.get_username()


def stop_post(post: HomeFeedPost, who: str) -> bool:
    """Close an open post for good. False when it is not open any more."""
    if post.status not in STOP_FROM:
        return False
    post.status, post.error = FeedPostStatus.REJECTED, f"{STOPPED_PREFIX}{who}"[:500]
    post.save(update_fields=["status", "error"])
    log.info("feedposts: post %s stopped by %s", post.pk, who)
    return True


def skip_post(post: HomeFeedPost, who: str, now=None) -> bool:
    """Move an approved post to the next slot of its channel. False when it is not approved."""
    if post.status not in SKIP_FROM:
        return False
    now = now or timezone.now()
    post.send_after = plan.next_hour(post.channel, now, post.hour)
    post.error = f"{SKIPPED_PREFIX}{who}"[:500]
    post.save(update_fields=["send_after", "error"])
    log.info("feedposts: post %s skipped by %s to %s", post.pk, who, post.send_after)
    return True


def send_again(post: HomeFeedPost, who: str, now=None) -> str:
    """Put a closed post through the same checks. Returns "" when it is approved again, else the reason it was not."""
    now = now or timezone.now()
    if post.status not in AGAIN_FROM:
        return "not_closed"
    if not gate.switch_on():
        return "feed_posts_off"
    try:
        verdict = gate.check_post(post, now=now)
    except Exception as exc:  # noqa: BLE001 - a check that breaks counts as a failed check
        log.exception("feedposts: check crashed on post %s", post.pk)
        return f"check_error: {type(exc).__name__}"
    if not verdict.ok:
        post.error = f"auto: {verdict.text()}"[:500]
        post.save(update_fields=["error"])
        return verdict.text()
    post.status, post.approved_at, post.approved_by, post.error = FeedPostStatus.APPROVED, now, None, ""
    post.send_after = plan.next_hour(post.channel, now, post.hour)
    post.save(update_fields=["status", "approved_at", "approved_by", "error", "send_after"])
    log.info("feedposts: post %s sent again (approved by checks, asked by %s) for %s", post.pk, who, post.send_after)
    return ""


@admin.register(HomeFeedPost)
class HomeFeedPostAdmin(ModelAdmin):
    list_display = ("id", "channel", "kind", "version_shown", "status", "reason", "send_after", "sent_at", "views")
    list_display_links = ("id",)
    list_filter = ("status", "kind", "channel", "version")
    search_fields = ("channel__username", "error")
    date_hierarchy = "created_at"
    actions = ("stop_selected", "skip_selected", "send_again_selected")
    list_per_page = 50

    def has_add_permission(self, request) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False

    def has_change_permission(self, request, obj=None) -> bool:
        # The list and the detail page are read-only; the actions check the permission themselves.
        return False

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("channel")

    @admin.display(description="Text")
    def version_shown(self, obj) -> int:
        return obj.shown_version

    @admin.display(description="Reason")
    def reason(self, obj) -> str:
        return obj.error

    def _allowed(self, request) -> bool:
        user = request.user
        return bool(user.is_active and user.is_staff and (user.is_superuser or user.has_perm("home.change_homefeedpost")))

    def _guard(self, request) -> None:
        if not self._allowed(request):
            raise PermissionDenied

    def _report(self, request, done: int, skipped: int, verb: str) -> None:
        if done:
            self.message_user(request, f"{done} post(s) {verb}.", messages.SUCCESS)
        if skipped:
            self.message_user(request, f"{skipped} post(s) left as they were: wrong status.", messages.WARNING)

    @admin.action(description="Stop (never send the selected open posts)")
    def stop_selected(self, request, queryset) -> None:
        self._guard(request)
        done = skipped = 0
        for post in queryset.select_related("channel"):
            if stop_post(post, _who(request)):
                done += 1
            else:
                skipped += 1
        self._report(request, done, skipped, "stopped")

    @admin.action(description="Skip (move the selected approved posts to the next slot)")
    def skip_selected(self, request, queryset) -> None:
        self._guard(request)
        done = skipped = 0
        for post in queryset.select_related("channel"):
            if skip_post(post, _who(request)):
                done += 1
            else:
                skipped += 1
        self._report(request, done, skipped, "moved to the next slot")

    @admin.action(description="Send again (same checks, then the next slot)")
    def send_again_selected(self, request, queryset) -> None:
        self._guard(request)
        done = skipped = 0
        for post in queryset.select_related("channel"):
            why = send_again(post, _who(request))
            if not why:
                done += 1
            elif why == "not_closed":
                skipped += 1
            else:
                self.message_user(request, f"Post {post.pk} not approved: {why}", messages.ERROR)
        self._report(request, done, skipped, "approved again, waiting for their slot")
