"""Pulse, Instagram engagement agent (ig-engage, 2026-12-18): /admin/pulse/instagram/engage/ with seven tabs.

The agent keeps its detail (sessions, steps, decisions, conversations, follows) in a SQLite file on VM 101 and its live frame in a
feed folder; this page reads both, read only, and serves screenshots / videos / traces behind the staff login. Compact events also
reach `agent_activity` (agent `ig_engage`), which the Activity page shows.
"""

from __future__ import annotations

import json
import mimetypes
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from django.http import FileResponse, Http404

from pulse.views import TZ, _render, staff_only

DATA = Path(os.environ.get("ENGAGE_DATA_DIR", "/opt/social/ig-engage/data"))
TABS = [("live", "Live"), ("timeline", "Timeline"), ("why", "Why"), ("replay", "Replay"), ("caps", "Caps & health"),
        ("conv", "Conversations"), ("results", "Results")]
CAP_ROWS = [("like", "Likes"), ("follow", "Follows"), ("unfollow", "Unfollows"), ("comment", "Comments"), ("story_view", "Story views"), ("dm_out", "Outbound DMs")]
CAPS = {"like": (15, 30, 50), "follow": (5, 10, 20), "unfollow": (0, 5, 15), "comment": (3, 6, 10), "story_view": (20, 40, 60), "dm_out": (0, 3, 5)}
PILL = {"ok": "ok", "dry": "n", "failed": "warn", "error": "bad", "blocked": "bad", "skipped": "n", "done": "ok", "running": "n",
        "aborted": "warn", "needs_login": "warn"}
PAGE = 60
MEDIA_ROOTS = ("shots", "videos", "traces", "pulse")


def _db():
    path = DATA / "engage.db"
    if not path.exists():
        return None
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def _q(con, sql: str, args: tuple = ()) -> list[dict]:
    if con is None:
        return []
    try:
        return [dict(r) for r in con.execute(sql, args).fetchall()]
    except sqlite3.Error:
        return []


def _json_file(name: str) -> dict:
    try:
        return json.loads((DATA / name).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def _local(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).astimezone(TZ).strftime("%b %d %H:%M:%S")
    except (TypeError, ValueError):
        return iso or ""


def _loads(text, default):
    try:
        return json.loads(text) if text else default
    except (TypeError, ValueError):
        return default


def tier_of(start: str | None, today=None) -> int | None:
    """0 = days 1-7, 1 = days 8-14, 2 = day 15+, None before outbound starts (same rule as the agent's config.tier)."""
    if not start:
        return None
    try:
        days = ((today or datetime.now(TZ).date()) - datetime.fromisoformat(start).date()).days
    except ValueError:
        return None
    return None if days < 0 else 0 if days < 7 else 1 if days < 14 else 2


def media_url(rel: str) -> str:
    return f"/admin/pulse/instagram/engage/media/?p={rel}" if rel else ""


@staff_only
def media(request):
    """Screenshots, videos, traces and the live frame. Only these folders, no path escape."""
    rel = request.GET.get("p", "")
    parts = Path(rel).parts
    if not parts or parts[0] not in MEDIA_ROOTS or ".." in parts or Path(rel).is_absolute():
        raise Http404
    full = (DATA / rel).resolve()
    if DATA.resolve() not in full.parents or not full.is_file():
        raise Http404
    resp = FileResponse(open(full, "rb"), content_type=mimetypes.guess_type(full.name)[0] or "application/octet-stream")
    resp["Cache-Control"] = "no-store" if parts[0] == "pulse" else "private, max-age=300"
    return resp


def _page(request) -> int:
    try:
        return max(1, min(int(request.GET.get("page", "1")), 1000))
    except ValueError:
        return 1


@staff_only
def engage(request):
    tab = request.GET.get("tab", "live")
    tab = tab if tab in dict(TABS) else "live"
    con = _db()
    mode = _json_file("mode.json")
    stop = _json_file("stop.json")
    ctx: dict = {"tab": tab, "tabs": TABS, "mode": mode.get("mode", "—"), "has_db": con is not None, "page_no": _page(request)}
    until = stop.get("until", "")
    ctx["stopped"] = bool(until and until > datetime.now(TZ).isoformat())
    ctx["stop_until"] = _local(until) if ctx["stopped"] else ""
    ctx["stop_reason"] = stop.get("reason", "") if ctx["stopped"] else ""
    globals()[f"_tab_{tab}"](request, con, ctx, mode)
    return _render(request, "instagram_engage.html", "ig_engage", "Instagram engagement", **ctx, range_default="1")


def _tab_live(request, con, ctx, mode):
    live = _json_file("pulse/live.json")
    ctx["live"] = live
    ctx["live_ts"] = _local(live.get("ts", ""))
    ctx["frame"] = media_url("pulse/latest.jpg") if (DATA / "pulse" / "latest.jpg").exists() else ""
    ctx["recent"] = [_step(r) for r in _q(con, "select * from steps order by id desc limit 12")]


def _step(r: dict) -> dict:
    r["local"] = _local(r["ts"])
    r["pill"] = PILL.get(r.get("outcome"), "n")
    r["before"], r["after"] = media_url(r.get("shot_before")), media_url(r.get("shot_after"))
    return r


def _tab_timeline(request, con, ctx, mode):
    day = request.GET.get("day") or datetime.now(TZ).date().isoformat()
    days = [r["d"] for r in _q(con, "select distinct substr(ts,1,10) d from steps order by d desc limit 30")]
    off = (ctx["page_no"] - 1) * PAGE
    ctx["day"], ctx["day_list"] = day, days
    ctx["steps"] = [_step(r) for r in _q(con, "select * from steps where substr(ts,1,10)=? order by id desc limit ? offset ?", (day, PAGE, off))]
    total = (_q(con, "select count(*) c from steps where substr(ts,1,10)=?", (day,)) or [{"c": 0}])[0]["c"]
    ctx["total"] = total
    ctx["newer"] = ctx["page_no"] - 1 if ctx["page_no"] > 1 else 0
    ctx["older"] = ctx["page_no"] + 1 if off + PAGE < total else 0


def _tab_why(request, con, ctx, mode):
    rows = _q(con, "select * from decisions order by id desc limit ?", (PAGE,))
    for r in rows:
        r["local"] = _local(r["ts"])
        r["verdict_o"] = _loads(r["verdict"], {})
        r["drafts_o"] = _loads(r["drafts"], [])
        r["checker_o"] = _loads(r["checker"], {})
        r["verdict_pretty"] = json.dumps(r["verdict_o"], ensure_ascii=False, indent=1) if r["verdict_o"] else ""
    ctx["decisions"] = rows
    ctx["usd_today"] = round(sum(r["usd"] or 0 for r in _q(con, "select usd from decisions where substr(ts,1,10)=?", (datetime.now(TZ).date().isoformat(),))), 3)


def _tab_replay(request, con, ctx, mode):
    rows = _q(con, "select * from sessions order by id desc limit 40")
    for r in rows:
        r["local"] = _local(r["started"])
        r["pill"] = PILL.get(r["status"], "n")
        r["video_url"], r["trace_url"] = media_url(r.get("video")), media_url(r.get("trace"))
        r["video_ok"] = bool(r.get("video")) and (DATA / r["video"]).exists()
        r["trace_ok"] = bool(r.get("trace")) and (DATA / r["trace"]).exists()
        r["steps"] = (_q(con, "select count(*) c from steps where session_id=?", (r["id"],)) or [{"c": 0}])[0]["c"]
    ctx["sessions"] = rows


def _tab_caps(request, con, ctx, mode):
    tier = tier_of(mode.get("outbound_start")) if mode.get("mode") == "outbound" else None
    today = datetime.now(TZ).date().isoformat()
    caps = []
    for key, label in CAP_ROWS:
        used = (_q(con, "select count(*) c from steps where category=? and outcome='ok' and substr(ts,1,10)=?", (key, today)) or [{"c": 0}])[0]["c"]
        cap = CAPS[key][tier] if tier is not None else 0
        caps.append({"key": key, "label": label, "used": used, "cap": cap, "pct": min(100, int(used * 100 / cap)) if cap else 0})
    ctx["caps"] = caps
    ctx["tier"] = None if tier is None else tier + 1
    ctx["outbound_start"] = mode.get("outbound_start") or ""
    ctx["stops"] = [dict(r, local=_local(r["ts"]), until_l=_local(r["until"])) for r in _q(con, "select * from stops order by id desc limit 10")]
    ctx["health"] = [dict(r, local=_local(r["ts"])) for r in _q(con, "select * from health order by id desc limit 30")]
    ctx["spend"] = _json_file("spend.json")
    ctx["plan"] = (_q(con, "select times, done from plan where day=?", (today,)) or [{}])[0]


def _tab_conv(request, con, ctx, mode):
    rows = _q(con, "select * from conversations order by id desc limit ?", (200,))
    threads: dict[str, dict] = {}
    for r in rows:
        r["local"] = _local(r["ts"])
        t = threads.setdefault(r["thread"] or r["post_url"] or str(r["id"]), {"who": r["who"], "channel": r["channel"], "msgs": [], "flagged": ""})
        t["msgs"].insert(0, r)
        t["flagged"] = t["flagged"] or r["flagged"]
    ctx["threads"] = list(threads.values())


def _tab_results(request, con, ctx, mode):
    ctx["leads"] = [dict(r, local=_local(r["ts"])) for r in _q(con, "select * from leads order by id desc limit 100")]
    ctx["metrics"] = _q(con, "select * from metrics order by day desc limit 30")
    ctx["city_pages"] = _q(con, "select handle, city, followers, last_post, status, reason, source from city_pages "
                                "order by case status when 'followed_back' then 0 when 'followed' then 1 when 'accepted' then 2 when 'found' then 3 else 4 end, city, handle limit 200")
    ctx["city_counts"] = _q(con, "select city, count(*) n, sum(status in ('followed','followed_back')) followed, sum(status='followed_back') back from city_pages "
                                 "where status!='rejected' group by city order by city")
    f = _q(con, "select count(*) n, sum(followed_back) back, sum(case when unfollowed_at is not null then 1 else 0 end) unf from follows")
    ctx["follows"] = (f or [{}])[0]
    ctx["by_day"] = _q(con, "select substr(ts,1,10) day, category, count(*) n from steps where outcome='ok' and category<>'' and ts>=? group by 1,2 order by 1 desc",
                       ((datetime.now(TZ) - timedelta(days=14)).isoformat(),))
