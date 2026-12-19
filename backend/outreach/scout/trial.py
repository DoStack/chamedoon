"""Steps 3 and 4: trial a passed candidate for a week, decide alone, switch off dead sources, recheck old offs."""

from __future__ import annotations

from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from home.models import HomeListing, HomePost, HomeSource, PostStatus, SourceKind
from outreach.models import CandidateState, OutreachSettings, SourceCandidate
from outreach.scout import caps, cities

WEEK = timedelta(days=7)


def week_stats(source: HomeSource, since: datetime, until: datetime | None = None) -> dict:
    """What a source gave in a window: posts read, accepted, rejected, unique accepted listings (not a duplicate of another) and the known share."""
    posts = HomePost.objects.filter(source=source, posted_at__gte=since)
    if until:
        posts = posts.filter(posted_at__lt=until)
    counts = posts.aggregate(
        total=Count("pk"),
        accepted=Count("pk", filter=Q(status=PostStatus.ACCEPTED)),
        rejected=Count("pk", filter=Q(status=PostStatus.REJECTED)),
    )
    listings = HomeListing.objects.filter(post__in=posts.filter(status=PostStatus.ACCEPTED))
    unique = listings.filter(canonical__isnull=True).count()
    known = listings.filter(canonical__isnull=False).count()
    reviewed = counts["accepted"] + counts["rejected"]
    return {
        **counts,
        "unique": unique,
        "known": known,
        "reject_pct": round(100 * counts["rejected"] / reviewed) if reviewed else None,
        "coverage_pct": round(100 * known / (unique + known)) if (unique + known) else None,
    }


def start(candidate: SourceCandidate, row: OutreachSettings, at: datetime | None = None) -> HomeSource | None:
    """Enable the candidate as a trial source. Caps: trial_room() decides before this is called, and it is checked again here."""
    at = at or timezone.now()
    with transaction.atomic():
        if caps.trial_room(row, at) <= 0:
            return None
        username = candidate.username or f"scout_{candidate.pk}"
        city = candidate.city
        country = cities.COUNTRY.get(city, "")
        if not city or not country:
            caps.move(candidate, CandidateState.FAILED, "city outside the six", at=at)
            return None
        source, created = HomeSource.objects.get_or_create(
            username=username[:64],
            defaults={
                "title": (candidate.title or username)[:128],
                "kind": SourceKind.GROUP,
                "country": country,
                "default_city": city,
                "default_region": cities.REGION.get(city, ""),
                "default_currency": cities.CURRENCY[country],
                "enabled": True,
                "invite_link": f"https://t.me/+{candidate.invite_hash}" if candidate.invite_hash and not candidate.username else "",
                "trial": True,
                "trial_started_at": at,
                "found_by": candidate.found_by,
            },
        )
        if not created:
            source.enabled = True
            source.trial = True
            source.trial_started_at = at
            source.off_reason = ""
            source.off_at = None
            source.found_by = candidate.found_by
            source.save(update_fields=["enabled", "trial", "trial_started_at", "off_reason", "off_at", "found_by"])
        candidate.source = source
        candidate.trial_started_at = at
        candidate.save(update_fields=["source", "trial_started_at", "updated_at"])
        caps.move(candidate, CandidateState.TRIAL, f"trial for {row.scout_trial_days} days", kind="trial_start", at=at)
        caps.bump("trials", at=at)
    return source


def start_due(row: OutreachSettings, at: datetime | None = None) -> int:
    """Passed candidates become trials, oldest first, until a cap says stop. Private ones wait until a join made them readable."""
    at = at or timezone.now()
    made = 0
    for candidate in SourceCandidate.objects.filter(state=CandidateState.PASSED, forced_off=False).order_by("updated_at"):
        if (candidate.read_data or {}).get("need_join"):
            continue
        if caps.trial_room(row, at) <= 0:
            break
        if start(candidate, row, at):
            made += 1
    return made


def decide(candidate: SourceCandidate, row: OutreachSettings, at: datetime | None = None) -> str:
    """After the trial week the system decides alone and stores the reason: keep, or off."""
    at = at or timezone.now()
    source = candidate.source
    if not source or not candidate.trial_started_at:
        return "skip"
    days = max(1, (at - candidate.trial_started_at).days)
    stats = week_stats(source, candidate.trial_started_at, at)
    per_week = stats["unique"] * 7 / days
    candidate.coverage_pct = stats["coverage_pct"]
    candidate.save(update_fields=["coverage_pct", "updated_at"])
    reject = stats["reject_pct"]
    keep = per_week >= row.scout_keep_per_week and (reject is None or reject < row.scout_max_reject_pct)
    why = f"{stats['unique']} unique accepted in {days} days ({per_week:.1f}/week, need {row.scout_keep_per_week}); reject share {reject if reject is not None else '-'}% (limit {row.scout_max_reject_pct}%)"
    if keep:
        HomeSource.objects.filter(pk=source.pk).update(trial=False)
        caps.move(candidate, CandidateState.ACTIVE, "kept: " + why, kind="trial_keep", at=at)
        caps.bump("kept", at=at)
        return "keep"
    switch_off(candidate, "trial failed: " + why, at=at, recheck=True, row=row)
    return "off"


def switch_off(candidate: SourceCandidate, reason: str, *, at: datetime | None = None, recheck: bool = True, row: OutreachSettings | None = None, actor: str = "scout", forced: bool = False) -> None:
    at = at or timezone.now()
    if candidate.source_id:
        HomeSource.objects.filter(pk=candidate.source_id).update(enabled=False, trial=False, off_reason=reason[:300], off_at=at)
    days = (row or OutreachSettings.load()).scout_recheck_days
    candidate.recheck_at = at + timedelta(days=days) if recheck and not forced else None
    candidate.forced_off = forced
    candidate.save(update_fields=["recheck_at", "forced_off", "updated_at"])
    caps.move(candidate, CandidateState.OFF, reason, kind="force_off" if forced else "off", actor=actor, at=at)
    caps.bump("dropped", at=at)


def decide_due(row: OutreachSettings, at: datetime | None = None) -> dict:
    at = at or timezone.now()
    out = {"keep": 0, "off": 0}
    due = SourceCandidate.objects.filter(state=CandidateState.TRIAL, trial_started_at__lte=at - timedelta(days=row.scout_trial_days))
    for candidate in due:
        result = decide(candidate, row, at)
        if result in out:
            out[result] += 1
    return out


def retire_dead(row: OutreachSettings, at: datetime | None = None) -> int:
    """An active source with no post in `scout_dead_days` days goes off. Trials are judged by decide(), not here."""
    at = at or timezone.now()
    cutoff = at - timedelta(days=row.scout_dead_days)
    gone = 0
    for candidate in SourceCandidate.objects.filter(state=CandidateState.ACTIVE, source__isnull=False).select_related("source"):
        source = candidate.source
        if HomePost.objects.filter(source=source, posted_at__gte=cutoff).exists():
            continue
        kept = candidate.events.filter(kind="trial_keep").order_by("-created_at").first()
        if kept and kept.created_at > cutoff:  # kept less than the window ago: give it the full window first
            continue
        switch_off(candidate, f"no posts in {row.scout_dead_days} days", at=at, recheck=True, row=row)
        gone += 1
    return gone


def recheck_due(at: datetime | None = None) -> int:
    """Off sources come back to FOUND after the recheck delay, to be read and judged again. Force-off ones never do."""
    at = at or timezone.now()
    n = 0
    for candidate in SourceCandidate.objects.filter(state=CandidateState.OFF, forced_off=False, recheck_at__isnull=False, recheck_at__lte=at):
        candidate.read_data = {}  # an empty read means: read it again before judging
        candidate.recheck_at = None
        candidate.save(update_fields=["read_data", "recheck_at", "updated_at"])
        caps.move(candidate, CandidateState.FOUND, "recheck after off", kind="recheck", at=at)
        n += 1
    return n
