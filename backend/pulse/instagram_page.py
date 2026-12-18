"""Pulse, Instagram (@chamedoon_ww): what the autonomous social agent posted, how it did, what it spent and whether it is stopped.
Read only. The agent on the mini PC writes one JSON snapshot (`state.json`) and small thumbnails into a folder; this page only reads
them. No database access, no new port, nothing is written. If the snapshot is missing or old the page says so."""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

from django.http import FileResponse, Http404
from django.utils.dateparse import parse_datetime

from pulse.views import _render, staff_only

FEED_DIR = Path(os.environ.get("PULSE_IG_DIR", "/opt/social/pulse-feed"))
STALE_HOURS = 30
TYPES = ("story", "reel", "carousel", "post")
METRICS = ("views", "reach", "likes", "comments", "follows", "shares", "saves")
THUMB_ID = re.compile(r"^[A-Za-z0-9_-]{6,64}$")


def load_state() -> dict | None:
    try:
        return json.loads((FEED_DIR / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _stamp(value) -> datetime | None:
    dt = parse_datetime(value) if isinstance(value, str) else None
    if dt and dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _local(value) -> str:
    from pulse.views import _local as local

    dt = _stamp(value)
    return local(dt) if dt else "—"


def build(state: dict | None, now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC)
    if not state:
        return {"missing": True}
    generated = _stamp(state.get("generated_at"))
    age_h = (now - generated).total_seconds() / 3600 if generated else None
    by_day = state.get("by_day") or {}
    days = []
    for day in sorted(by_day, reverse=True)[:14]:
        row = by_day[day]
        days.append(
            {
                "day": day,
                "calls": (state.get("buffer_days") or {}).get(day),
                **{t: row.get(t, 0) for t in TYPES},
                "sent": row.get("sent", 0),
                "error": row.get("error", 0),
                "scheduled": row.get("scheduled", 0),
            }
        )
    posts = []
    for p in state.get("posts") or []:
        m = p.get("metrics") or {}
        posts.append(
            {
                "id": p.get("id"),
                "type": p.get("type") or "story",
                "status": p.get("status"),
                "when": _local(p.get("sentAt") or p.get("dueAt")),
                "text": (p.get("hook") or p.get("text") or "")[:90],
                "link": p.get("link"),
                "thumb": bool(p.get("thumb")),
                **{k: m.get(k) for k in METRICS},
            }
        )
    posts.sort(key=lambda r: r["when"], reverse=True)
    nxt = [
        {
            "id": p.get("id"),
            "type": p.get("type") or "story",
            "when": _local(p.get("dueAt")),
            "text": (p.get("hook") or p.get("text") or "")[:90],
            "thumb": bool(p.get("thumb")),
        }
        for p in state.get("next") or []
    ]
    followers = state.get("followers") or {}
    trend = [
        {
            "day": d,
            "follows": (followers[d] or {}).get("follows"),
            "views": (followers[d] or {}).get("views"),
        }
        for d in sorted(followers)
    ]
    spend_map = state.get("spend") or {}
    spend = [{"day": d, **spend_map[d]} for d in sorted(spend_map, reverse=True)[:14]]
    today = spend[0] if spend else None
    stop = state.get("stop")
    totals = {t: sum(d[t] for d in days) for t in (*TYPES, "sent", "error")}
    return {
        "missing": False,
        "generated": _local(state.get("generated_at")),
        "stale": age_h is None or age_h > STALE_HOURS,
        "age_h": None if age_h is None else round(age_h, 1),
        "stop": stop,
        "counters": state.get("stop_counters") or {},
        "days": days,
        "totals": totals,
        "posts": posts[:60],
        "next": nxt[:20],
        "trend": trend,
        "spend": spend,
        "spend_today": today,
        "spend_cap": state.get("spend_cap"),
        "buffer_days": state.get("buffer_days") or {},
        "buffer": state.get("buffer_reported") or {},
        "log": state.get("log_tail") or "",
    }


@staff_only
def instagram(request):
    data = build(load_state())
    charts = {}
    if not data["missing"]:
        days = list(reversed(data["days"]))
        charts = {
            "ig_days": {
                "type": "bars",
                "stack": True,
                "x": [d["day"] for d in days],
                "series": [{"name": t, "data": [d[t] for d in days]} for t in TYPES],
            },
            "ig_follow": {
                "type": "line",
                "x": [t["day"] for t in data["trend"]],
                "series": [
                    {
                        "name": "Follows",
                        "data": [t["follows"] or 0 for t in data["trend"]],
                    },
                    {"name": "Views", "data": [t["views"] or 0 for t in data["trend"]]},
                ],
            },
            "ig_spend": {
                "type": "bars",
                "x": [x["day"] for x in reversed(data["spend"])],
                "series": [
                    {
                        "name": "USD",
                        "data": [x.get("usd", 0) for x in reversed(data["spend"])],
                    }
                ],
            },
        }
    return _render(
        request, "instagram.html", "instagram", "Instagram", charts=charts, d=data
    )


@staff_only
def thumb(request, post_id: str):
    if not THUMB_ID.match(post_id):
        raise Http404
    path = FEED_DIR / "thumbs" / f"{post_id}.jpg"
    if not path.is_file():
        raise Http404
    return FileResponse(open(path, "rb"), content_type="image/jpeg")
