"""The automatic yes: a home post goes out only when every check passes, and stops by itself when sending goes wrong.

No owner tap. A draft becomes APPROVED when: the home-post switch is on, the channel is usable and not stopped, the
homes are still active, the rules (rules.py) find nothing, the model check (check.py) clears every home, the text facts
(place, price) still match the stored ad, and the photos are there. A check that fails closes the post as REJECTED with
the reason in `error`; a check that cannot run (model down) leaves it a DRAFT with the reason, tried again next tick.
Right before sending, `send.deliver` runs the same checks again without the model.

Stop rules: a channel that refuses a post, or fails to send twice in a row, is stopped (`feed_stopped_at`); the owner
gets one message from the adminyar bot. Clearing `feed_stopped_at` in the admin resumes it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime

from django.utils import timezone

from home.feedposts import check, copy, pick, rules
from home.models import FeedPostKind, FeedPostStatus, HomeChannel, HomeFeedPost, HomeListing, HomeSettings

log = logging.getLogger(__name__)

PENDING = (FeedPostStatus.DRAFT, FeedPostStatus.ASKED)
REFUSED = {400, 403}
MAX_FAILS_IN_A_ROW = 2


@dataclass
class Verdict:
    ok: bool = True
    reasons: list[str] = field(default_factory=list)
    retry: bool = False  # a check could not run: not sent for now, tried again

    def text(self) -> str:
        return ", ".join(self.reasons)[:480]


def switch_on() -> bool:
    return bool(HomeSettings.load().feed_posts_on)


def channel_problem(channel: HomeChannel) -> str:
    from home.guard import is_courier_channel

    if channel.feed_stopped_at:
        return "channel_stopped"
    if not channel.enabled or is_courier_channel(channel.username, channel.chat_id):
        return "channel_not_usable"
    return ""


def _facts_match(post: HomeFeedPost, listings: list[HomeListing]) -> bool:
    """The place and price in the post still come from the ad as it stands now."""
    stored = post.facts.get("listings") if post.kind == FeedPostKind.THREE else [post.facts]
    if not isinstance(stored, list) or len(stored) != len(listings):
        return False
    for item, listing in zip(stored, listings):
        now = copy.facts_of(listing)
        if not isinstance(item, dict) or any(item.get(key) != now.get(key) for key in ("place", "price")):
            return False
    return True


def check_post(post: HomeFeedPost, *, model: bool = True, now: datetime | None = None) -> Verdict:
    now = now or timezone.now()
    verdict = Verdict()
    problem = channel_problem(post.channel)
    if problem:
        return Verdict(False, [problem])
    if not (post.texts or {}).get(str(post.shown_version)):
        verdict.reasons.append("no_text")
    if post.kind == FeedPostKind.DEMAND:
        from home.content import schedule
        from home.feedposts import plan

        if pick.seekers(post.channel, now, schedule.city_channels()) < plan.MIN_SEEKERS:
            verdict.reasons.append("too_few_seekers")
        verdict.ok = not verdict.reasons
        return verdict
    ids = list(post.listing_ids or [])
    found = {item.pk: item for item in HomeListing.objects.filter(pk__in=ids).select_related("post")}
    if not ids or len(found) != len(set(ids)) or not pick.still_active(ids):
        return Verdict(False, [*verdict.reasons, "listing_gone"])
    listings = [found[i] for i in ids]
    need = pick.MIN_PHOTOS_SINGLE if post.kind == FeedPostKind.SINGLE else len(listings) * pick.MIN_PHOTOS_THREE
    if len(post.photos or []) < need:
        verdict.reasons.append("photos_missing")
    for item in listings:
        verdict.reasons += [f"{item.pk}:{reason}" for reason in rules.reasons(item)]
    for i, one in enumerate(listings):
        if any(rules.same_home(one, other) for other in listings[i + 1:]):
            verdict.reasons.append(f"{one.pk}:repost")
    if not _facts_match(post, listings):
        verdict.reasons.append("facts_differ_from_ad")
    if verdict.reasons:
        verdict.ok = False
        return verdict
    if model:
        for item in listings:
            result = check.run(item)
            if not result.checked:
                verdict.retry = True
                verdict.reasons.append(f"{item.pk}:model_unavailable")
            elif not result.ok:
                verdict.reasons.append(f"{item.pk}:{'+'.join(result.problems)}")
    verdict.ok = not verdict.reasons
    return verdict


def approve_pending(now: datetime | None = None) -> dict:
    """Run the checks on every waiting draft: approve it, close it with the reason, or leave it for the next tick."""
    now = now or timezone.now()
    done = {"approved": [], "rejected": [], "waiting": []}
    if not switch_on():
        return done
    for post in HomeFeedPost.objects.filter(status__in=PENDING).select_related("channel").order_by("id"):
        try:
            verdict = check_post(post, now=now)
        except Exception as exc:  # noqa: BLE001 - a check that breaks counts as a check that could not run
            log.exception("feedposts: gate crashed on post %s", post.pk)
            verdict = Verdict(False, [f"check_error: {type(exc).__name__}"], retry=True)
        if verdict.ok:
            post.status, post.approved_at, post.approved_by, post.error = FeedPostStatus.APPROVED, now, None, ""
            post.save(update_fields=["status", "approved_at", "approved_by", "error"])
            done["approved"].append(post.pk)
        elif verdict.retry:
            post.error = f"auto: {verdict.text()}"[:500]
            post.save(update_fields=["error"])
            done["waiting"].append(post.pk)
        else:
            post.status, post.error = FeedPostStatus.REJECTED, f"auto: {verdict.text()}"[:500]
            post.save(update_fields=["status", "error"])
            done["rejected"].append(post.pk)
            log.info("feedposts: post %s not sent: %s", post.pk, post.error)
    return done


def record_success(channel: HomeChannel) -> None:
    if channel.feed_fail_streak:
        channel.feed_fail_streak = 0
        channel.save(update_fields=["feed_fail_streak"])


def record_failure(channel: HomeChannel, code: int, description: str, retry_after: int, now: datetime) -> bool:
    """Count a failed send. True when this one stopped the channel (refused, or the second failure in a row)."""
    refused = code in REFUSED and not retry_after
    if not retry_after:
        channel.feed_fail_streak += 1
    stop = refused or channel.feed_fail_streak >= MAX_FAILS_IN_A_ROW
    fields = ["feed_fail_streak"]
    if stop and not channel.feed_stopped_at:
        channel.feed_stopped_at, channel.feed_stop_told_at = now, None
        channel.feed_stop_reason = f"{'refused' if refused else 'failed twice in a row'}: {code} {description}"[:300]
        fields += ["feed_stopped_at", "feed_stop_told_at", "feed_stop_reason"]
        log.warning("feedposts: channel %s stopped: %s", channel.username, channel.feed_stop_reason)
    channel.save(update_fields=fields)
    return stop
