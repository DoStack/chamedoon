"""Pulse, agent history (Mohammad 2026-12-18): Activity (every agent, any date range) and Forwards (every forward into a group).

Read only, bound-parameter SQL in the Pulse role. Activity reads the `agent_activity` view (activity.view); Forwards reads
the ad lane tables directly because it shows more of each forward (view stages, stay checks, tries, the post itself).
"""

from __future__ import annotations

import json
from datetime import timedelta
from urllib.parse import urlencode

from django.http import Http404

from pulse.console_pages import _console
from pulse.db import one, rows
from pulse.views import TZ, Window, _local, staff_only

PAGE = 50
AGENTS = [
    ("dm", "Direct messages"), ("adlane", "Ad groups"), ("group_scout", "Group Scout"), ("source_scout", "Source Scout"),
    ("home_posts", "Home posts"), ("crawl", "Crawl"), ("instagram", "Instagram"), ("host_health", "Host health"),
]
AGENT_LABEL = dict(AGENTS)
OUTCOME_PILL = {
    "ok": "ok", "sent": "ok", "replied": "ok", "joined": "ok", "received": "n", "recovered": "ok", "published": "ok", "checking": "n",
    "failed": "bad", "removed": "bad", "alert": "bad", "error": "bad", "dropped": "warn", "rejected": "warn", "held": "warn",
    "skipped": "n", "expired": "n",
}
OUTCOME_GROUPS = {"ok": ("ok", "sent", "replied", "joined", "recovered", "published"), "bad": ("failed", "removed", "alert", "error"),
                  "warn": ("held", "rejected", "dropped"), "n": ("skipped", "expired", "received")}
PARTS_LABEL = {"size": "size", "activity": "activity", "persian": "Persian", "city": "city"}


def _page(request) -> int:
    try:
        return max(1, min(int(request.GET.get("page", "1")), 1000))
    except ValueError:
        return 1


def _list(value) -> list:
    """jsonb arrays come back as text from a raw cursor."""
    if isinstance(value, list):
        return value
    try:
        found = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return found if isinstance(found, list) else []


def _metrics(value) -> dict:
    if isinstance(value, dict):
        return value
    try:
        return json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}


def numbers(agent: str, m: dict) -> str:
    """One short line of the numbers that matter for this kind of row."""
    if not m:
        return ""
    if agent == "group_scout" and "score" in m:
        parts = m.get("parts") or {}
        bits = [f"score {m['score']}"]
        if m.get("iranian") is not None:
            bits.append(f"Iranian {m['iranian']}")
        bits += [f"{PARTS_LABEL.get(k, k)} {v}" for k, v in parts.items()]
        if m.get("gate"):
            bits.append(f"gate {m['gate']}")
        return " · ".join(bits)
    if agent == "adlane":
        views = m.get("views") or {}
        before, now = views.get("before"), views.get("now") or views.get("72h") or views.get("24h") or views.get("6h") or views.get("1h")
        if before is not None and now is not None:
            return f"{before:,} → {now:,} (+{max(now - before, 0):,})"
        if m.get("views_start") is not None:
            return f"views {m['views_start']:,}"
        return ""
    skip = {"text", "chat", "replied_at", "member_at", "views_at", "by", "from", "judge", "parts"}
    bits = []
    for key, val in m.items():
        if key in skip or isinstance(val, (dict, list)) or val in (None, ""):
            continue
        bits.append(f"{key.replace('_', ' ')} {val}")
    return " · ".join(bits[:5])


def _keep(request, *names) -> dict:
    return {k: v for k, v in request.GET.items() if k in {"r", "from", "to", *names} and v}


def _link(keep: dict, **kw) -> str:
    merged = {**keep, **kw}
    return "?" + urlencode({k: v for k, v in merged.items() if v not in (None, "")})


# ---------------------------------------------------------------- activity

ACTIVITY_WHERE = """
from agent_activity a
where a.ts >= %(since)s and a.ts < %(until)s
  and (%(agent)s = '' or a.agent = %(agent)s)
  and (%(actor)s = '' or a.actor = %(actor)s)
  and (cardinality(%(outcomes)s::text[]) = 0 or a.outcome = any(%(outcomes)s::text[]))
  and (%(q)s = '' or a.target_label ilike %(like)s or a.reason ilike %(like)s or a.action ilike %(like)s)
"""


def activity_rows(w: Window, *, agent: str = "", actor: str = "", outcome: str = "", q: str = "", page: int = 1, limit: int = PAGE) -> tuple[list[dict], int]:
    params = {"since": w.start, "until": w.end, "agent": agent, "actor": actor, "outcomes": list(OUTCOME_GROUPS.get(outcome, ())),
              "q": q, "like": f"%{q}%", "limit": limit, "offset": (page - 1) * limit}
    found = rows(f"select a.* {ACTIVITY_WHERE} order by a.ts desc, a.ref desc limit %(limit)s offset %(offset)s", params)
    total = one(f"select count(*) n {ACTIVITY_WHERE}", params).get("n", 0)
    for r in found:
        r["local"] = _local(r["ts"])
        r["agent_label"] = AGENT_LABEL.get(r["agent"], r["agent"])
        m = _metrics(r["metrics"])
        r["numbers"] = numbers(r["agent"], m)
        r["pill"] = OUTCOME_PILL.get(r["outcome"], "n")
        r["detail"] = json.dumps(m, ensure_ascii=False, indent=1, default=str) if m else ""
        r["fw"] = r["ref"].split(":", 1)[1] if r["ref"].startswith("adminyar_adforward:") else ""
    return found, total


@staff_only
def activity(request):
    w = Window(request)
    agent = request.GET.get("agent", "")
    agent = agent if agent in AGENT_LABEL else ""
    outcome = request.GET.get("outcome", "")
    outcome = outcome if outcome in OUTCOME_GROUPS else ""
    q = request.GET.get("q", "").strip()[:80]
    actors = [r["actor"] for r in rows("select distinct actor from agent_activity where ts >= %s and actor is not null and actor <> '' order by 1 limit 80", [w.start])]
    actor = request.GET.get("actor", "")
    actor = actor if actor in actors else ""
    page = _page(request)
    found, total = activity_rows(w, agent=agent, actor=actor, outcome=outcome, q=q, page=page)
    per_agent = {r["agent"]: r["n"] for r in rows("select agent, count(*) n from agent_activity where ts >= %s and ts < %s group by 1", [w.start, w.end])}
    keep = _keep(request, "agent", "actor", "outcome", "q")
    tiles = [(label, per_agent.get(key, 0), _link(keep, agent=key, page=""), key == agent) for key, label in AGENTS]
    return _console(
        request, "console_activity.html", "console_activity", "Activity",
        rows=found, total=total, tiles=tiles, agents=AGENTS, agent=agent, actors=actors, actor=actor, outcome=outcome, q=q,
        outcomes=[("ok", "Done"), ("bad", "Failed or removed"), ("warn", "Held or rejected"), ("n", "Skipped")],
        pg=page, first=(page - 1) * PAGE + 1 if found else 0, last=(page - 1) * PAGE + len(found),
        newer=_link(keep, page=page - 1) if page > 1 else "", older=_link(keep, page=page + 1) if page * PAGE < total else "",
        keep=keep,
    )


# ---------------------------------------------------------------- forwards

FORWARD_FROM = """
from adminyar_adforward f join adminyar_targetgroup g on g.id = f.group_id join home_homechannel c on c.id = f.channel_id
left join adminyar_forwardlog l on l.id = f.forward_id
left join (select ad_forward_id, jsonb_object_agg(stage, views) stages, max(taken_at) filter (where stage = 'now') now_at
           from adminyar_adforwardview where views is not null group by 1) v on v.ad_forward_id = f.id
left join lateral (select p.id, p.texts, coalesce(p.version_override, p.version) version, p.photos, p.kind
                   from home_homefeedpost p where p.channel_id = f.channel_id and p.message_id is not null
                     and (p.message_id::text = f.message_ids->>0 or p.message_ids @> jsonb_build_array((f.message_ids->>0)::bigint))
                   order by p.id desc limit 1) post on true
where f.status in ('sent', 'failed') and coalesce(f.done_at, f.due_at) >= %(since)s and coalesce(f.done_at, f.due_at) < %(until)s
  and (%(acct)s = '' or f.account = %(acct)s)
  and (%(grp)s = 0 or g.id = %(grp)s)
  and (%(chan)s = '' or c.username = %(chan)s)
  and (%(q)s = '' or g.username ilike %(like)s or g.title ilike %(like)s)
"""
FORWARD_COLS = """
f.id, f.account, f.kind, f.status, f.error, f.tries, f.skips, f.group_message_id, f.message_ids, coalesce(f.done_at, f.due_at) at,
g.id group_id, g.username group_username, g.title group_title, g.chat_id group_chat_id, c.username channel,
l.stay_1h, l.stay_24h, l.stay_72h, l.gone_at, l.alive, l.reactions, l.replies, l.views_start, v.stages, v.now_at,
post.id post_id, post.texts, post.version, post.photos
"""
CHIPS = {
    "": "true",
    "in": "f.status = 'sent' and coalesce(l.alive, true) and l.gone_at is null",
    "deleted": "f.status = 'sent' and (l.gone_at is not null or l.alive is false)",
    "failed": "f.status = 'failed'",
    "retried": "jsonb_array_length(coalesce(f.tries, '[]'::jsonb)) > 1",
}


def group_link(r: dict) -> str:
    if not r.get("group_message_id"):
        return ""
    if r.get("group_username"):
        return f"https://t.me/{r['group_username']}/{r['group_message_id']}"
    return f"https://t.me/c/{r['group_chat_id']}/{r['group_message_id']}" if r.get("group_chat_id") else ""


def _post_text(r: dict) -> str:
    texts = _metrics(r.get("texts"))
    return str(texts.get(str(r.get("version") or 1)) or next(iter(texts.values()), "") or "")


REASONS = {
    "banned": "Telegram refused the account (banned or held from posting)",
    "cannot_write": "account cannot write in the group",
    "not_member": "account is not a member",
    "muted": "account is muted in the group",
    "peer_flood": "PEER_FLOOD: account limited",
    "flood": "flood wait",
    "slow_mode": "group slow mode",
}


def _reason(error) -> str:
    """The failure of a forward in plain words: the stored error text, with the common worker codes spelled out."""
    text = str(error or "").strip()
    if not text:
        return "failed, no reason stored"
    code = text.split(":", 1)[0].strip().lower()
    return f"{REASONS[code]} [{text}]" if code in REASONS else text


def _shape(r: dict) -> dict:
    st = _metrics(r.get("stages"))
    r["stages"] = st
    r["message_ids"] = _list(r.get("message_ids"))
    r["local"] = _local(r["at"])
    r["group_label"] = f"@{r['group_username']}" if r["group_username"] else (r["group_title"] or f"c/{r['group_chat_id']}")
    r["private"] = not r["group_username"]
    r["open"] = group_link(r)
    post_id = (r.get("message_ids") or [None])[0]
    r["post_link"] = f"https://t.me/{r['channel']}/{post_id}" if post_id and r["channel"] else ""
    text = _post_text(r)
    r["first_line"] = (text.strip().splitlines() or [""])[0][:90]
    r["text"] = text
    photos = _list(r.get("photos"))
    r["photo"] = photos[0] if photos and str(photos[0]).startswith("https://") else ""
    before = st.get("before")
    now = st.get("now") or st.get("72h") or st.get("24h") or st.get("6h") or st.get("1h")
    r["before"], r["now"] = before, now
    r["gain"] = max(now - before, 0) if before is not None and now is not None else None
    r["g"] = {k: (max(st[k] - before, 0) if before is not None and st.get(k) is not None else None) for k in ("1h", "24h", "72h")}
    if r["status"] == "failed":
        r["stay"], r["stay_pill"] = "failed", "bad"
        r["reason"] = _reason(r.get("error"))
    elif r["gone_at"] or r["alive"] is False:
        r["stay"], r["stay_pill"] = "deleted", "bad"
    else:
        last = "72h" if r["stay_72h"] else "24h" if r["stay_24h"] else "1h" if r["stay_1h"] else ""
        r["stay"], r["stay_pill"] = (f"✓ {last}", "ok") if last else ("…", "n")
    r["tries"] = [t for t in _list(r.get("tries")) if isinstance(t, dict)]
    r["skips"] = [t for t in _list(r.get("skips")) if isinstance(t, dict) and t.get("status") != "ok"] if r["status"] == "failed" else []
    r["skip_text"] = "; ".join(f"{t.get('account')}: {t.get('why')}" for t in r["skips"])
    return r


def forward_rows(w: Window, *, acct: str = "", grp: int = 0, chan: str = "", q: str = "", chip: str = "", page: int = 1) -> tuple[list[dict], int, dict]:
    params = {"since": w.start, "until": w.end, "acct": acct, "grp": grp, "chan": chan, "q": q, "like": f"%{q}%", "limit": PAGE, "offset": (page - 1) * PAGE}
    where = CHIPS.get(chip, "true")
    found = [_shape(r) for r in rows(f"select {FORWARD_COLS} {FORWARD_FROM} and ({where}) order by at desc, f.id desc limit %(limit)s offset %(offset)s", params)]
    counts = one("select " + ", ".join(f"count(*) filter (where {sql}) {key or 'all_'}" for key, sql in CHIPS.items()) + f" {FORWARD_FROM}", params)
    stats = one(f"""select count(distinct g.id) groups, count(distinct f.account) agents,
                   percentile_cont(0.5) within group (order by (v.stages->>'24h')::int - (v.stages->>'before')::int)
                     filter (where v.stages ? '24h' and v.stages ? 'before') median24 {FORWARD_FROM}""", params)
    counts.update(stats)
    total = counts.get(chip or "all_", 0)
    return found, total, counts


@staff_only
def forwards(request):
    w = Window(request)
    accounts = [r["account"] for r in rows("select distinct account from adminyar_adforward where account <> '' order by 1")]
    acct = request.GET.get("account", "")
    acct = acct if acct in accounts else ""
    groups = rows("select id, username, title, chat_id from adminyar_targetgroup where ad_allowed or id in (select group_id from adminyar_adforward) order by username, title")
    try:
        grp = int(request.GET.get("group", "0") or 0)
    except ValueError:
        grp = 0
    grp = grp if any(g["id"] == grp for g in groups) else 0
    channels = [r["username"] for r in rows("select distinct c.username from adminyar_adforward f join home_homechannel c on c.id = f.channel_id order by 1")]
    chan = request.GET.get("channel", "")
    chan = chan if chan in channels else ""
    chip = request.GET.get("show", "")
    chip = chip if chip in CHIPS else ""
    q = request.GET.get("q", "").strip()[:60]
    page = _page(request)
    found, total, counts = forward_rows(w, acct=acct, grp=grp, chan=chan, q=q, chip=chip, page=page)
    keep = _keep(request, "account", "group", "channel", "q", "show")
    chips = [(label, counts.get(key or "all_", 0), _link(keep, show=key, page=""), chip == key)
             for key, label in (("", "All"), ("in", "In group"), ("deleted", "Deleted"), ("failed", "Failed"), ("retried", "Retried"))]
    sent = counts.get("all_", 0) - counts.get("failed", 0)
    tiles = [("Forwards", counts.get("all_", 0)), ("Groups", counts.get("groups", 0)), ("Agents", counts.get("agents", 0)),
             ("Median gain +24 h", f"+{round(counts['median24'])}" if counts.get("median24") is not None else "—"),
             ("Deleted", f"{round(100 * counts.get('deleted', 0) / sent)}%" if sent else "—")]
    for g in groups:
        g["label"] = f"@{g['username']}" if g["username"] else (g["title"] or f"c/{g['chat_id']}")
    return _console(
        request, "console_forwards.html", "console_forwards", "Forwards",
        rows=found, total=total, tiles=tiles, chips=chips, accounts=accounts, acct=acct, groups=groups, grp=grp, channels=channels, chan=chan, q=q,
        keep=keep, pg=page, first=(page - 1) * PAGE + 1 if found else 0, last=(page - 1) * PAGE + len(found),
        newer=_link(keep, page=page - 1) if page > 1 else "", older=_link(keep, page=page + 1) if page * PAGE < total else "",
    )


@staff_only
def forward_detail(request, pk: int):
    found = rows(f"select {FORWARD_COLS} " + FORWARD_FROM.replace("and coalesce(f.done_at, f.due_at) >= %(since)s and coalesce(f.done_at, f.due_at) < %(until)s", "and f.id = %(pk)s"),
                 {"pk": pk, "acct": "", "grp": 0, "chan": "", "q": "", "like": "%%"})
    if not found:
        raise Http404("No such forward")
    r = _shape(found[0])
    order = [("before", "before"), ("1h", "+1 h"), ("6h", "+6 h"), ("24h", "+24 h"), ("72h", "+72 h"), ("now", "now")]
    top = max([v for v in r["stages"].values() if isinstance(v, int)] or [1])
    steps = [(label, r["stages"].get(key), round(100 * r["stages"][key] / top) if isinstance(r["stages"].get(key), int) else 0, key == "now") for key, label in order]
    for t in r["tries"]:
        t["local"] = _local(t.get("at")) if t.get("at") else ""
    same = rows("""select f.id, f.account, coalesce(f.done_at, f.due_at) at, g.username, g.title, g.chat_id from adminyar_adforward f join adminyar_targetgroup g on g.id = f.group_id
                   where f.id <> %s and f.channel_id = (select channel_id from adminyar_adforward where id = %s) and f.message_ids->>0 = %s
                     and f.status = 'sent' and coalesce(f.done_at, f.due_at) between %s and %s order by at""",
                [pk, pk, str((r.get("message_ids") or [""])[0]), r["at"] - timedelta(days=1), r["at"] + timedelta(days=1)])
    for s in same:
        s["local"] = _local(s["at"])
        s["label"] = f"@{s['username']}" if s["username"] else (s["title"] or f"c/{s['chat_id']}")
    return _console(request, "console_forward.html", "console_forwards", f"{r['group_label']} · {r['local']}", f=r, steps=steps, same=same,
                    now_at=_local(r["now_at"]) if r.get("now_at") else "")


# ---------------------------------------------------------------- agent page: range, day by day, timeline


def agent_history(name: str, w: Window) -> dict:
    """Day-by-day counts and the timeline of one account inside the page's date range, from agent_activity."""
    days = rows(
        """
        select (ts at time zone 'America/Toronto')::date d,
               count(*) filter (where agent = 'adlane' and action like 'forward%%' and outcome <> 'failed') forwards,
               count(*) filter (where agent = 'dm' and action like 'dm\\_%%' and action not in ('dm_reply', 'dm_inbound') and outcome in ('sent', 'replied')) dms,
               count(*) filter (where agent = 'dm' and action = 'dm_inbound') replies,
               count(*) filter (where agent = 'group_scout' and action = 'join' and outcome = 'joined') joins,
               count(*) filter (where outcome = 'held') holds,
               count(*) filter (where outcome in ('failed', 'removed')) problems
        from agent_activity where actor = %s and ts >= %s and ts < %s group by 1 order by 1 desc
        """,
        [name, w.start, w.end],
    )
    for d in days:
        d["label"] = f"{d['d']:%a %b} {d['d'].day}"
        d["link"] = f"?from={d['d'].isoformat()}&to={d['d'].isoformat()}"
    timeline = rows(
        "select * from agent_activity where actor = %s and ts >= %s and ts < %s and action not in ('read') order by ts desc limit 120",
        [name, w.start, w.end],
    )
    last_day = None
    for t in timeline:
        local = t["ts"].astimezone(TZ)
        t["time"] = f"{local:%H:%M}"
        t["day"] = f"{local:%a %b} {local.day}" if local.date() != last_day else ""
        last_day = local.date()
        t["agent_label"] = AGENT_LABEL.get(t["agent"], t["agent"])
        t["numbers"] = numbers(t["agent"], _metrics(t["metrics"]))
        t["pill"] = OUTCOME_PILL.get(t["outcome"], "n")
    totals = {k: sum(d[k] for d in days) for k in ("forwards", "dms", "replies", "joins", "holds")}
    return {"days": days, "timeline": timeline, "totals": totals}
