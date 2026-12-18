"""The tracker sheet -> TargetGroup. Read only: nothing is ever written to the sheet.

Sheet `Chamedoon_Channels_Tracker_Professional`, tab `Telegram Groups`: column E the group link, H `Ads Connection`
(«قابل تبلیغ» = the lane may forward there), I the link of a channel post (its channel is the channel whose posts go there).
A group that stops being «قابل تبلیغ» is switched off (ad_allowed False) and its waiting forwards are cancelled.
"""

from __future__ import annotations

import csv
import io
import os
import re
import urllib.request
from datetime import datetime

from django.utils import timezone

from adminyar.adgroups.seed import SEED
from adminyar.models import AdForward, AdForwardStatus, AdLaneState, TargetGroup

MARK = "قابل تبلیغ"
LINK = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,31})", re.IGNORECASE)
HANDLE = re.compile(r"^@?([A-Za-z][A-Za-z0-9_]{3,31})$")
CITY_TZ = {
    "toronto": "America/Toronto", "montreal": "America/Toronto", "ottawa": "America/Toronto", "vancouver": "America/Vancouver",
    "calgary": "America/Edmonton", "edmonton": "America/Edmonton", "houston": "America/Chicago", "pittsburgh": "America/New_York",
    "berlin": "Europe/Berlin", "cologne": "Europe/Berlin", "koln": "Europe/Berlin", "köln": "Europe/Berlin", "hamburg": "Europe/Berlin",
}


def _name(link: str) -> str:
    link = (link or "").strip()
    if m := HANDLE.match(link):
        return m.group(1)
    if m := LINK.match(link):
        return m.group(1)
    return ""


def _norm(text: str) -> str:
    """Compare the mark ignoring Arabic/Persian letter variants and half-spaces."""
    return (text or "").replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ").replace("\u200f", "").strip()


def parse(rows: list[list[str]]) -> list[dict]:
    """Sheet rows (header first) -> [{username, channel, tz}] of the rows marked «قابل تبلیغ». Columns by header, else by letter."""
    if not rows:
        return []
    header = [_norm(h).lower() for h in rows[0]]

    def col(*names, fallback):
        for name in names:
            if name in header:
                return header.index(name)
        return fallback

    c_city, c_link, c_ads, c_post = col("city", fallback=2), col("link", fallback=4), col("ads connection", fallback=7), col("message link", fallback=8)
    out = []
    for row in rows[1:]:
        cell = lambda i: row[i] if i < len(row) else ""  # noqa: E731
        if _norm(MARK) not in _norm(cell(c_ads)):
            continue
        username, channel = _name(cell(c_link)), _name(cell(c_post))
        if not username or not channel:
            continue
        out.append({"username": username, "channel": channel, "tz": CITY_TZ.get(_norm(cell(c_city)).lower(), "")})
    return out


def fetch_rows(url: str, timeout: int = 15) -> list[list[str]]:
    """The published CSV of the tab. The URL is a secret: it comes from the environment and is never logged."""
    if not url.lower().startswith("https://"):
        raise ValueError("sheet url must be https")
    with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - https only, checked above
        return list(csv.reader(io.StringIO(response.read().decode("utf-8-sig"))))


def apply(entries: list[dict], now: datetime | None = None, *, source: str = "sheet") -> dict:
    """Make `entries` the allowed groups. Returns counts and the problems (unknown channel, courier group)."""
    from home.guard import is_courier_channel
    from home.models import HomeChannel

    now = now or timezone.now()
    out = {"added": [], "removed": [], "kept": 0, "problems": []}
    seen: set[int] = set()
    for entry in entries:
        username = entry["username"]
        channel = HomeChannel.objects.filter(username__iexact=entry["channel"]).first()
        if channel is None:
            out["problems"].append(f"{username}: no channel {entry['channel']}")
            continue
        if is_courier_channel(username):
            out["problems"].append(f"{username}: courier group, not used")
            continue
        group = TargetGroup.objects.filter(username__iexact=username).first()
        if group is None:
            group = TargetGroup.objects.create(username=username, channel=channel)
        was = group.ad_allowed
        group.channel = channel
        group.ad_allowed = True
        group.ad_source = source
        group.ad_synced_at = now
        if entry.get("tz"):
            group.ad_tz = entry["tz"]
        if not was:
            group.ad_status, group.ad_stop_reason, group.ad_stopped_at = "active", "", None
            out["added"].append(username)
        else:
            out["kept"] += 1
        group.save()
        seen.add(group.pk)
    for group in TargetGroup.objects.filter(ad_allowed=True, ad_source=source).exclude(pk__in=seen):
        group.ad_allowed = False
        group.ad_synced_at = now
        group.save(update_fields=["ad_allowed", "ad_synced_at"])
        AdForward.objects.filter(group=group, status=AdForwardStatus.PENDING).update(status=AdForwardStatus.CANCELLED, error="removed from sheet")
        out["removed"].append(group.username)
    return out


def sync(now: datetime | None = None, *, url: str | None = None) -> dict:
    """Read the sheet when AD_GROUPS_SHEET_CSV_URL is set, else the seed list (only while no group came from the sheet yet)."""
    now = now or timezone.now()
    url = os.environ.get("AD_GROUPS_SHEET_CSV_URL", "") if url is None else url
    state = AdLaneState.load()
    if url:
        entries, note = parse(fetch_rows(url)), "sheet"
        if not entries:
            state.sheet_note = "sheet read, no group marked: nothing changed"
            state.save(update_fields=["sheet_note"])
            return {"added": [], "removed": [], "kept": 0, "problems": [state.sheet_note]}
    else:
        if TargetGroup.objects.filter(ad_allowed=True, ad_source="sheet").exists():
            return {"added": [], "removed": [], "kept": 0, "problems": []}
        entries, note = SEED, "seed list of 2026-12-17"
    result = apply(entries, now)
    state.sheet_synced_at = now
    state.sheet_note = f"{note}: +{len(result['added'])} -{len(result['removed'])} problems {len(result['problems'])}"[:200]
    state.save(update_fields=["sheet_synced_at", "sheet_note"])
    return result
