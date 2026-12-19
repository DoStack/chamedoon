"""Pulse pages. Every number names its source in the page footer. All reads, no writes."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from functools import wraps
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.conf import settings
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.utils import timezone

from pulse import people, posthog, telegram
from pulse.db import SYNTHETIC_TG, one, rows, value

TZ = ZoneInfo("America/Toronto")
RANGES = {"1": 1, "7": 7, "14": 14, "30": 30, "90": 90, "all": 3650}
RANGE_LABELS = {"1": "24h", "7": "7d", "14": "14d", "30": "30d", "90": "90d", "all": "All"}
FIRST_KINDS = ("C1", "C2", "C3", "S1", "S1B", "S2", "P1", "P1Q", "P6", "G1")
PAGE_SIZE = 50


# ---------------------------------------------------------------- plumbing


def _proxy_user(request):
    """The admin the main site vouched for with a signed header, or None."""
    from django.contrib.auth import get_user_model

    from config.pulse_proxy import verify

    uid = request.headers.get("X-Pulse-User", "")
    if not verify(uid, request.headers.get("X-Pulse-Ts", ""), request.headers.get("X-Pulse-Sig", "")):
        return None
    return get_user_model().objects.filter(pk=int(uid)).first()


def staff_only(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        user = request.user
        if not user.is_authenticated:
            user = _proxy_user(request)
        if not (user and user.is_authenticated and user.is_active and user.is_staff):
            nxt = request.get_full_path()
            return HttpResponseRedirect(f"{settings.PULSE_ADMIN_ORIGIN}/admin/login/?{urlencode({'next': nxt})}")
        return view(request, *args, **kwargs)

    return wrapped


MAX_RANGE_DAYS = 400


class Window:
    """The period a page counts: a preset (?r=1|7|30|90, back from now) or ?from=YYYY-MM-DD&to=YYYY-MM-DD (Toronto days, both included)."""

    def __init__(self, request, default: str = "7"):
        now = timezone.now()
        self.custom = False
        start, end = self._dates(request.GET.get("from", ""), request.GET.get("to", ""))
        if start:
            self.custom = True
            self.start = datetime.combine(start, datetime.min.time(), tzinfo=TZ)
            self.end = min(datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=TZ), now + timedelta(minutes=1))
            self.from_date, self.to_date = start.isoformat(), end.isoformat()
            same_year = start.year == end.year == now.astimezone(TZ).year
            fmt = (lambda d: f"{d:%b} {d.day}") if same_year else (lambda d: f"{d:%b} {d.day}, {d.year}")
            self.label = fmt(start) if start == end else f"{fmt(start)} – {fmt(end)}"
            self.key = ""
        else:
            self.key = request.GET.get("r", "") if request.GET.get("r", "") in RANGES else default
            self.start, self.end = now - timedelta(days=RANGES[self.key]), now + timedelta(minutes=1)
            self.label = RANGE_LABELS[self.key]
            self.to_date = now.astimezone(TZ).date().isoformat()
            self.from_date = self.start.astimezone(TZ).date().isoformat()
        self.span = (self.start, self.end)
        self.days = max(1, round((self.end - self.start).total_seconds() / 86400))

    @staticmethod
    def _dates(raw_from: str, raw_to: str):
        from datetime import date

        try:
            start = date.fromisoformat(raw_from) if raw_from else None
            end = date.fromisoformat(raw_to) if raw_to else None
        except ValueError:
            return None, None
        if not start and not end:
            return None, None
        today = timezone.now().astimezone(TZ).date()
        start, end = start or end, min(end or today, today)
        if start > end:
            start, end = end, start
        if (end - start).days > MAX_RANGE_DAYS:
            start = end - timedelta(days=MAX_RANGE_DAYS)
        return start, end

    def day_list(self, minimum: int = 7) -> list[str]:
        """Toronto dates the daily charts show: the window, never fewer than `minimum` days."""
        last = (self.end - timedelta(seconds=1)).astimezone(TZ).date()
        first = min(self.start.astimezone(TZ).date(), last - timedelta(days=minimum - 1))
        first = max(first, last - timedelta(days=MAX_RANGE_DAYS))  # "All" draws at most the last 400 days
        return [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]

    def sql_bounds(self) -> list:
        return [self.start, self.end]


def _days(request) -> int:
    return Window(request).days


def _day_start(day: str):
    return datetime.combine(datetime.fromisoformat(day).date(), datetime.min.time(), tzinfo=TZ)


def _day_list(n: int) -> list[str]:
    today = timezone.now().astimezone(TZ).date()
    return [(today - timedelta(days=i)).isoformat() for i in range(n - 1, -1, -1)]


def _series(day_list: list[str], mapping: dict) -> list:
    return [mapping.get(d, 0) for d in day_list]


def _fmt(dt) -> str:
    return f"{dt:%b} {dt.day} {dt:%H:%M}"


def _dt(value):
    """An aware datetime. PostHog's toString() gives naive text in the project's zone, which is Toronto."""
    if not value:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not hasattr(value, "astimezone"):
        return None
    return value if value.tzinfo else value.replace(tzinfo=TZ)


def _local(value) -> str:
    dt = _dt(value)
    return _fmt(dt.astimezone(TZ)) if dt else ""


def _json(value):
    """jsonb comes back as text from a raw cursor."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _pct(a, b) -> str:
    return f"{round(a * 100 / b)}%" if b else "—"


def _qs(request, **changes) -> str:
    params = request.GET.copy()
    for key, val in changes.items():
        if val in (None, ""):
            params.pop(key, None)
        else:
            params[key] = val
    params.pop("page", None) if "page" not in changes else None
    encoded = params.urlencode()
    return f"?{encoded}" if encoded else "?"


def _render(request, template: str, page: str, title: str, charts: dict | None = None, **context):
    w = Window(request, context.pop("range_default", "7"))
    keep = {k: v for k, v in request.GET.items() if k not in {"r", "from", "to", "page"}}
    context.update(
        {
            "page": page,
            "title": title,
            "days": w.days,
            "w": w,
            "range_links": [(label, _qs(request, r=key, **{"from": "", "to": ""}), (not w.custom) and w.key == key) for key, label in RANGE_LABELS.items()],
            "range_keep": keep.items(),
            "range_param": f"from={w.from_date}&to={w.to_date}" if w.custom else f"r={w.key}",
            "charts": json.loads(json.dumps(charts or {}, default=str)),
            "now": _fmt(timezone.now().astimezone(TZ)),
            "admin_origin": settings.PULSE_ADMIN_ORIGIN,
            "ph": posthog.project_url(),
            "waiting_badge": _waiting_count(),
            "doubt_badge": value("select count(*) from home_homelisting where needs_review and status='active'"),
            "auto_refresh": page not in {"posts", "post", "user", "users", "console_agent", "console_agents", "console_messages", "console_groups", "console_posts", "console_sources", "console", "console_activity", "console_forwards", "console_evaluator", "ig_engage"},
        }
    )
    return render(request, f"pulse/{template}", context)


def _waiting_count() -> int:
    return value(
        "select count(*) from outreach_outreachconversation where state <> 'stopped' and last_inbound_at is not null "
        "and (last_outbound_at is null or last_inbound_at > last_outbound_at)"
    )


def _team_sql(alias: str = "u") -> tuple[str, list]:
    return people.team_sql(alias)


# ---------------------------------------------------------------- overview


@staff_only
def overview(request):
    w = Window(request)
    days = w.days
    team = people.team_ids()
    members = one(
        "select count(distinct m.user_id) filter (where m.chat='channel') ch, count(distinct m.user_id) filter (where m.chat='group') gr "
        "from home_channelmembership m join users_user u on u.id=m.user_id where m.status='member' " + _team_sql()[0],
        _team_sql()[1],
    )
    channels = rows("select city, country, username, chat_id from home_homechannel where enabled order by country, city")
    tg_total = sum(c for c in (telegram.member_count(ch["chat_id"] or "@" + ch["username"]) for ch in channels) if c)
    acquired = people.acquired()
    new_users = sum(1 for u in acquired if w.start <= u["created_at"] < w.end)
    active = posthog.active_counts(team)
    pipe = one(
        "select count(*) read, count(*) filter (where status='accepted') acc, count(*) filter (where status='new') queue, count(*) filter (where status='error') err "
        "from home_homepost where ingested_at >= %s and ingested_at < %s",
        w.sql_bounds(),
    )
    listings = one(
        "select count(*) filter (where status='active') live, count(*) filter (where created_at >= %s and created_at < %s and status<>'duplicate') new_r, "
        "count(*) filter (where created_at >= (date_trunc('day', now() at time zone 'America/Toronto') at time zone 'America/Toronto') and status<>'duplicate') today "
        "from home_homelisting",
        w.sql_bounds(),
    )
    out = one(
        "select count(*) filter (where status='SENT') sent, count(replied_at) replied, count(opened_at) opened, count(member_at) member, count(bot_started_at) bot, count(active_at) active "
        "from outreach_outreachmessage where kind = any(%s)",
        [list(FIRST_KINDS)],
    )
    d30 = w.day_list(14)
    dau = posthog.active_per_day((_day_start(d30[0]), w.end), team)
    by_day_src = defaultdict(Counter)
    for u in acquired:
        by_day_src[u["created_at"].astimezone(TZ).date().isoformat()][u["source"]] += 1
    d14 = w.day_list(14)
    charts = {
        "active": {
            "type": "line", "x": d30, "series": [{"name": "Active people", "data": [dau.get(d) if dau else None for d in d30]}],
            "missing": dau is None,
        },
        "growth": {
            "type": "funnel", "color": "--s2",
            "steps": [["Sent", out["sent"]], ["Replied", out["replied"]], ["Opened link", out["opened"]], ["Member", out["member"]], ["Bot start", out["bot"]], ["Active", out["active"]]],
            "links": ["/admin/pulse/outreach/"] * 6,
        },
        "newusers": {
            "type": "bars", "x": d14, "stack": True,
            "series": [{"name": s, "data": [by_day_src[d][s] for d in d14]} for s in people.SOURCES],
            "links": [f"/admin/pulse/users/?joined={d}" for d in d14],
        },
    }
    return _render(
        request, "overview.html", "overview", "Overview", charts,
        members=members, tg_total=tg_total, users_total=len(acquired), new_users=new_users, active=active,
        pipe=pipe, listings=listings, out=out, reply_rate=_pct(out["replied"], out["sent"]), jobs=_jobs(),
    )


def _jobs() -> list[dict]:
    src = one("select max(last_run_at) last, count(*) filter (where enabled) en, count(*) filter (where enabled and (last_run_at is null or last_run_at < now() - interval '2 hour')) stale from home_homesource")
    hb = one("select max(last_heartbeat_at) hb from outreach_outreachaccount")
    rep = one("select max(created_at) at from outreach_outreachhealthevent where key='daily_report'")
    queue = value("select count(*) from home_homepost where status='new'")
    accts = rows("select name, enabled, paused_until, session_ok from outreach_outreachaccount order by name")
    now = timezone.now()
    sending = sum(1 for a in accts if a["enabled"] and a["session_ok"] and not (a["paused_until"] and a["paused_until"] > now))
    ph = posthog.last_job_runs() or {}

    def age(dt, warn_minutes):
        if not dt:
            return "bad"
        dt = _dt(dt)
        return "ok" if now - dt < timedelta(minutes=warn_minutes) else "warn"

    return [
        {"name": "Source reading", "value": _local(src["last"]), "state": age(src["last"], 90), "note": f"{src['en']} sources, {src['stale']} stale"},
        {"name": "AI review", "value": _local(ph.get("review_cycle")) or "—", "state": age(ph.get("review_cycle"), 90) if ph else "n", "note": f"queue {queue}"},
        {"name": "Channel publish", "value": _local(ph.get("publish_cycle")) or "—", "state": age(ph.get("publish_cycle"), 180) if ph else "n", "note": "publish_cycle"},
        {"name": "Outreach worker", "value": _local(hb["hb"]), "state": age(hb["hb"], 15), "note": "heartbeat"},
        {"name": "Daily outreach report", "value": _local(rep["at"]), "state": age(rep["at"], 60 * 26), "note": "daily_report"},
        {"name": "Outreach accounts", "value": f"{sending} of {len(accts)} sending", "state": "ok" if sending == len(accts) else ("warn" if sending else "bad"), "note": "paused or off: see Outreach"},
    ]


# ---------------------------------------------------------------- acquisition and users


def _channels() -> list[dict]:
    chans = rows("select id, city, country, username, chat_id, group_chat_id from home_homechannel where enabled and city<>'' order by country, city")
    for ch in chans:
        ch["tg_count"] = telegram.member_count(ch["chat_id"] or "@" + ch["username"])
        ver = one(
            "select count(distinct m.user_id) filter (where m.chat='channel') ch, count(distinct m.user_id) filter (where m.chat='group') gr "
            "from home_channelmembership m join users_user u on u.id=m.user_id where m.status='member' and m.channel_id=%s " + _team_sql()[0],
            [ch["id"], *_team_sql()[1]],
        )
        ch["ver_ch"], ch["ver_gr"] = ver["ch"], ver["gr"]
    return chans


@staff_only
def acquisition(request):
    w = Window(request, default="all")
    acquired = [u for u in people.acquired() if w.start <= u["created_at"] < w.end]
    chans = _channels()
    names = [c["city"] for c in chans]
    table = []
    for ch in chans:
        counts = Counter(u["source"] for u in acquired if u["city"] == ch["city"])
        table.append({**ch, "counts": [counts[s] for s in people.SOURCES[:-1]], "total": sum(counts[s] for s in people.SOURCES[:-1])})
    src_counts = Counter(u["source"] for u in acquired)
    out_by_acct = Counter(u["detail"] for u in acquired if u["source"] == "Outreach")
    d30 = w.day_list(30)
    by_day = defaultdict(Counter)
    for u in acquired:
        by_day[u["created_at"].astimezone(TZ).date().isoformat()][u["source"]] += 1
    charts = {
        "bycity": {
            "type": "hbars", "y": names, "stack": True,
            "series": [{"name": s, "data": [Counter(u["source"] for u in acquired if u["city"] == c)[s] for c in names]} for s in people.SOURCES[:-1]],
            "links": [f"/admin/pulse/acquisition/{c}/" for c in names],
        },
        "byday": {
            "type": "bars", "x": d30, "stack": True,
            "series": [{"name": s, "data": [by_day[d][s] for d in d30]} for s in people.SOURCES],
            "links": [f"/admin/pulse/users/?joined={d}" for d in d30],
        },
    }
    verified = sum(1 for u in acquired if u["ver_channel"])
    verified_gr = sum(1 for u in acquired if u["ver_group"])
    return _render(
        request, "acquisition.html", "acquisition", "Acquisition", charts,
        total=len(acquired), known=len(acquired) - src_counts["Unknown"], src_counts=src_counts, out_by_acct=out_by_acct.most_common(),
        verified=verified, verified_gr=verified_gr, table=table, sources=people.SOURCES[:-1],
        unknown=src_counts["Unknown"], team=sum(1 for u in people.users() if u["team"]),
        via_posts=src_counts["Post link"] + src_counts["Landing"], post_link=src_counts["Post link"], landing=src_counts["Landing"],
        range_default="all",
    )


@staff_only
def acquisition_city(request, city: str):
    acquired = [u for u in people.acquired() if u["city"].lower() == city.lower()]
    ch = next((c for c in _channels() if c["city"].lower() == city.lower()), None)
    return _render(request, "users_list.html", "acquisition", f"Acquisition · {city}", None, users=acquired, channel=ch, heading=f"People from {city}")


@staff_only
def users_page(request):
    everyone = people.users()
    src, detail, city, joined, q = (request.GET.get(k, "").strip() for k in ("source", "detail", "city", "joined", "q"))
    shown = [
        u for u in everyone
        if (not src or u["source"] == src) and (not detail or u["detail"] == detail) and (not city or u["city"].lower() == city.lower())
        and (not joined or u["created_at"].astimezone(TZ).date().isoformat() == joined)
        and (not q or q.lower() in f"{u['username']} {u['name']} {u['id']} {u['tg']}".lower())
    ]
    acquired = people.acquired()
    sticky = posthog.stickiness(people.team_ids())
    src_counts = Counter(u["source"] for u in acquired)
    charts = {
        "sticky": {"type": "bars", "x": [str(i) for i in range(1, 8)], "series": [{"name": "People", "data": [(sticky or {}).get(i, 0) for i in range(1, 8)]}], "color": "--s3", "missing": sticky is None, "xname": "days"},
        "sources": {"type": "donut", "data": [{"name": s, "value": src_counts[s], "link": f"/admin/pulse/users/?source={s}"} for s in people.SOURCES]},
    }
    filters = [(k, v) for k, v in (("source", src), ("detail", detail), ("city", city), ("joined", joined), ("q", q)) if v]
    return _render(
        request, "users.html", "users", "Users", charts,
        users=shown, total=len(acquired), with_username=sum(1 for u in acquired if u["username"]),
        picked=sum(1 for u in acquired if u["picked"]), revealers=sum(1 for u in acquired if u["reveals"]),
        filters=filters, q=q,
    )


@staff_only
def user_detail(request, user_id: int):
    user = next((u for u in people.users() if u["id"] == user_id), None)
    if not user:
        raise Http404
    reveals = rows(
        "select r.created_at, l.id lid, l.city, l.kind, l.price_amount, l.price_currency, l.post_id from home_contactreveal r join home_homelisting l on l.id=r.listing_id where r.user_id=%s order by r.created_at desc limit 50",
        [user_id],
    )
    alerts = rows("select id, city, country, created_at from home_homealert where user_id=%s order by created_at desc", [user_id])
    saved = rows("select s.created_at, l.id lid, l.city, l.post_id from home_homesaved s join home_homelisting l on l.id=s.listing_id where s.user_id=%s order by s.created_at desc", [user_id])
    messages = rows(
        "select m.id, m.kind, m.status, a.name account, m.city, m.sent_at, m.replied_at, m.member_at, m.bot_started_at, m.active_at, m.stopped_at from outreach_outreachmessage m "
        "left join outreach_outreachaccount a on a.id=m.account_id where m.recipient_telegram_id=%s order by m.created_at",
        [user["tg"]],
    )
    conv = one("select id, state, last_inbound_at, last_outbound_at, (select count(*) from outreach_outreachturn t where t.conversation_id=c.id) turns from outreach_outreachconversation c where telegram_user_id=%s", [user["tg"]])
    events = posthog.person_events(user["tg"])
    timeline = []
    for e in events or []:
        timeline.append({"at": _dt(e["at"]), "what": e["event"], "note": " · ".join(x for x in (e["source"], e["kind"], e["city"]) if x), "session": e["session"], "side": e.get("side", ""), "db": False})
    for r in reveals:
        timeline.append({"at": r["created_at"], "what": f"Contact revealed · listing {r['lid']} · {r['city']}", "note": "home_contactreveal", "post": r["post_id"], "side": "housing", "db": True})
    for a in alerts:
        timeline.append({"at": a["created_at"], "what": f"Alert saved · {a['city'] or a['country']}", "note": "home_homealert", "side": "housing", "db": True})
    timeline += _user_v2_rows(user_id, user["tg"])
    bots = {r["bot"]: r for r in rows("select bot, status, changed_at, via from users_botmembership where telegram_user_id=%s", [user["tg"]])}
    started = {r["bot"] for r in rows("select distinct bot from users_botstart where user_id=%s", [user_id])}
    bot_status = [
        {"label": label, "status": bots.get(key, {}).get("status", ""), "at": bots.get(key, {}).get("changed_at"), "started": key in started}
        for key, label, _t in BOTS
    ]
    for m in messages:
        if m["sent_at"]:
            timeline.append({"at": m["sent_at"], "what": f"Outreach {m['kind']} from {people.account_label(m['account'] or '')}", "note": "outreach_outreachmessage", "db": True})
        if m["replied_at"]:
            timeline.append({"at": m["replied_at"], "what": "Replied to our outreach", "note": "outreach_outreachmessage.replied_at", "db": True})
    timeline = [t for t in timeline if t["at"]]
    timeline.sort(key=lambda t: t["at"], reverse=True)
    for t in timeline:
        t["local"] = _local(t["at"])
    sessions = []  # newest first, each once
    for t in timeline:
        if t.get("session") and t["session"] not in sessions:
            sessions.append(t["session"])
    sides = {t.get("side") for t in timeline} & {"housing", "courier"}
    return _render(
        request, "user.html", "user", f"User #{user_id}", None,
        u=user, reveals=reveals, alerts=alerts, saved=saved, messages=messages, conv=conv, timeline=timeline[:200],
        ph_missing=events is None, person_url=posthog.person_url(user["tg"]), sessions=[(s, posthog.replay_url(s)) for s in sessions][:10],
        session_count=len(sessions), bot_status=bot_status, sides=sorted(sides), account_label=people.account_label,
    )


def _user_v2_rows(user_id: int, tg: int) -> list[dict]:
    """Pulse v2 DB rows of one person across both sides: bot starts and blocks, app opens, housing alerts, courier requests, contacts and intros."""
    out = []
    for r in rows("select bot, source, started_at from users_botstart where user_id=%s order by started_at desc limit 50", [user_id]):
        out.append({"at": r["started_at"], "what": f"Started the {r['bot']} bot", "note": f"users_botstart · source {r['source'] or 'unknown'}", "side": r["bot"], "db": True})
    for r in rows("select bot, status, changed_at, via from users_botmembership where telegram_user_id=%s", [tg]):
        verb = "Blocked" if r["status"] == "blocked" else "Unblocked"
        out.append({"at": r["changed_at"], "what": f"{verb} the {r['bot']} bot", "note": f"users_botmembership · {r['via']}", "side": r["bot"], "db": True})
    for r in rows("select source, first_open, created_at from home_homeentry where telegram_user_id=%s order by created_at desc limit 100", [tg]):
        out.append({"at": r["created_at"], "what": "Opened the housing app" + (" (first time)" if r["first_open"] else ""), "note": f"home_homeentry · {r['source']}", "side": "housing", "db": True})
    for r in rows("select source, surface, first_open, created_at from courier_courierentry where telegram_user_id=%s order by created_at desc limit 100", [tg]):
        out.append({"at": r["created_at"], "what": "Opened the courier app" + (" (first time)" if r["first_open"] else ""), "note": f"courier_courierentry · {r['source']} · {r['surface']}", "side": "courier", "db": True})
    for r in rows("select status, sent_at, listing_id from home_homealertsent where telegram_user_id=%s order by sent_at desc limit 50", [tg]):
        out.append({"at": r["sent_at"], "what": f"Housing alert {r['status']} · listing {r['listing_id']}", "note": "home_homealertsent", "side": "housing", "db": True})
    for r in rows(
        "select id, type, imported, origin_country, origin_city, destination_country, destination_city, created_at from item_requests_itemrequest where user_id=%s order by created_at desc limit 50",
        [user_id],
    ):
        kind = "package" if r["type"] == "DEMAND" else "trip"
        route = f"{r['origin_country']}:{r['origin_city']} → {r['destination_country']}:{r['destination_city']}"
        out.append({"at": r["created_at"], "what": f"Posted a {kind}{' (imported)' if r['imported'] else ''} · {route}", "note": f"item_requests_itemrequest #{r['id']}", "side": "courier", "db": True})
    for r in rows("select request_id, via, created_at from courier_couriercontactreveal where user_id=%s order by created_at desc limit 50", [user_id]):
        out.append({"at": r["created_at"], "what": f"Got a courier contact · request {r['request_id']}", "note": f"courier_couriercontactreveal · {r['via']}", "side": "courier", "db": True})
    for r in rows("select target_request_id, status, created_at from courier_courierintro where requester_id=%s order by created_at desc limit 50", [user_id]):
        out.append({"at": r["created_at"], "what": f"Asked for a courier intro · request {r['target_request_id']} · {r['status']}", "note": "courier_courierintro", "side": "courier", "db": True})
    return out


# ---------------------------------------------------------------- flows


@staff_only
def flows(request):
    w = Window(request)
    days = w.span
    team = people.team_ids()
    browse_steps = ["app_opened", "feed_view", "listing_open", "contact_tap", "contact_revealed"]
    browse = posthog.funnel(browse_steps, days, team)
    post = posthog.funnel(["post_choose", "post_step", "post_submitted"], days, team)
    gate = posthog.people_per_event(["contact_tap", "contact_revealed", "gate_denied"], days, team) or {}
    entry = posthog.entry_kinds(days, team) or []
    top = posthog.top_events(days, team) or []
    labels = ["Opened app", "Saw feed", "Opened a listing", "Tapped contact", "Got contact"]
    ph = posthog.project_url("insights/new")
    charts = {
        "browse": {"type": "funnel", "steps": [[labels[i], (browse or [0] * 5)[i]] for i in range(5)], "missing": browse is None, "links": [ph] * 5},
        "post": {"type": "funnel", "color": "--s4", "steps": [["Chose to post", (post or [0, 0, 0])[0]], ["Filled a step", (post or [0, 0, 0])[1]], ["Submitted", (post or [0, 0, 0])[2]]], "missing": post is None},
        "gate": {"type": "funnel", "color": "--s3", "steps": [["Tapped contact", gate.get("contact_tap", 0)], ["Got contact", gate.get("contact_revealed", 0)], ["Denied by join gate", gate.get("gate_denied", 0)]]},
        "entry": {"type": "donut", "data": [{"name": k, "value": v} for k, v in entry]},
        "events": {"type": "hbars", "y": [e[0] for e in top], "series": [{"name": "People", "data": [e[1] for e in top]}], "mono": True},
    }
    return _render(request, "flows.html", "flows", "Flows", charts, flow_days=w.label)


# ---------------------------------------------------------------- outreach


@staff_only
def outreach(request):
    now = timezone.now()
    accts = rows(
        """
        select a.id, a.name, a.enabled, a.session_ok, a.paused_until, a.pause_reason, a.last_sent_at, a.last_heartbeat_at,
          count(m.*) filter (where m.status='SENT' and m.sent_at >= (date_trunc('day', now() at time zone 'America/Toronto') at time zone 'America/Toronto')) today,
          count(m.*) filter (where m.status='SENT') sent, count(m.replied_at) replied, count(m.member_at) members,
          (select count(*) from outreach_outreachaccountevent e where e.account_id=a.id and e.code='PEER_FLOOD' and e.created_at > now() - interval '7 day') floods,
          (select count(*) from outreach_outreachconversation c where c.account_id=a.id and c.state<>'stopped') chats,
          (select count(*) from outreach_outreachconversation c where c.account_id=a.id and c.state<>'stopped' and c.last_inbound_at is not null and (c.last_outbound_at is null or c.last_inbound_at > c.last_outbound_at)) waiting
        from outreach_outreachaccount a left join outreach_outreachmessage m on m.account_id=a.id
        group by a.id order by a.name
        """
    )
    for a in accts:
        a["label"] = people.account_label(a["name"])
        paused = a["paused_until"] and a["paused_until"] > now
        if not a["session_ok"]:
            a["state"], a["pill"] = "bad", "Logged out"
        elif not a["enabled"]:
            a["state"], a["pill"] = "bad", f"Off · {a['pause_reason'] or 'disabled'}"
        elif paused:
            a["state"], a["pill"] = "warn", a["pause_reason"] or "Paused"
        else:
            a["state"], a["pill"] = "ok", "Sending"
        a["until"] = _local(a["paused_until"]) if paused else ""
        a["rate"] = _pct(a["replied"], a["sent"])
    w = Window(request)
    d30 = w.day_list(30)
    daily = rows(
        "select to_char((sent_at at time zone 'America/Toronto')::date,'YYYY-MM-DD') d, count(*) filter (where status='SENT') sent from outreach_outreachmessage where sent_at >= %s and sent_at < %s group by 1",
        [_day_start(d30[0]), w.end],
    )
    rdaily = rows("select to_char((replied_at at time zone 'America/Toronto')::date,'YYYY-MM-DD') d, count(*) n from outreach_outreachmessage where replied_at >= %s and replied_at < %s group by 1", [_day_start(d30[0]), w.end])
    queue = rows("select status, count(*) n from outreach_outreachmessage group by 1 order by 2 desc")
    waiting = rows(
        """
        select c.id, c.username, c.telegram_user_id tg, c.state, a.name account, c.last_inbound_at,
          (select left(t.text, 160) from outreach_outreachturn t where t.conversation_id=c.id and t.direction='in' order by t.created_at desc limit 1) last_text
        from outreach_outreachconversation c join outreach_outreachaccount a on a.id=c.account_id
        where c.state<>'stopped' and c.last_inbound_at is not null and (c.last_outbound_at is null or c.last_inbound_at > c.last_outbound_at)
        order by c.last_inbound_at desc limit 50
        """
    )
    for w in waiting:
        w["label"] = people.account_label(w["account"])
        w["local"] = _local(w["last_inbound_at"])
    charts = {
        "daily": {"type": "bars", "x": d30, "series": [{"name": "Sent", "data": _series(d30, {r["d"]: r["sent"] for r in daily})}, {"name": "Replied", "data": _series(d30, {r["d"]: r["n"] for r in rdaily})}]},
        "queue": {"type": "donut", "data": [{"name": q["status"].title(), "value": q["n"]} for q in queue]},
        "byacct": {
            "type": "bars", "x": [a["label"] for a in accts],
            "series": [{"name": "Sent", "data": [a["sent"] for a in accts]}, {"name": "Replied", "data": [a["replied"] for a in accts]}, {"name": "Member", "data": [a["members"] for a in accts]}],
            "links": [f"/admin/pulse/users/?source=Outreach&detail={a['label']}" for a in accts], "category": True,
        },
    }
    return _render(request, "outreach.html", "outreach", "Outreach", charts, accts=accts, waiting=waiting)


# ---------------------------------------------------------------- crawler and AI


OUTCOME_SQL = """
  case when p.status='new' then 'queue' when p.status='error' then 'error'
       when p.status='rejected' and p.model='rule' then 'rule'
       when p.status='rejected' then 'ai'
       when l.id is null then 'accepted'
       when l.status='duplicate' then 'dup'
       when exists (select 1 from home_homepublication hp where hp.listing_id=l.id and hp.published_at is not null) then 'posted'
       when l.needs_review then 'review'
       else 'accepted' end
"""
OUTCOMES = {
    "posted": ("Accepted · posted", "ok"),
    "accepted": ("Accepted · not posted", "n"),
    "review": ("Accepted · flagged", "warn"),
    "dup": ("Duplicate", "n"),
    "ai": ("AI rejected", "bad"),
    "rule": ("Rule dropped", "n"),
    "queue": ("In queue", "warn"),
    "error": ("AI error", "bad"),
}


@staff_only
def pipeline(request):
    w = Window(request)
    days = w.days
    totals = one(
        """
        select count(*) read, count(*) filter (where status='new') queue, count(*) filter (where status='error') err,
          count(*) filter (where status='rejected' and model='rule') rule, count(*) filter (where model not in ('rule','app','')) ai_reviewed,
          count(*) filter (where status='accepted' and model not in ('rule','app','')) ai_acc, count(*) filter (where status='accepted' and model='app') app,
          count(*) filter (where status='accepted') acc
        from home_homepost where ingested_at >= %s and ingested_at < %s
        """,
        w.sql_bounds(),
    )
    reasons = rows(
        "select (model='rule') is_rule, coalesce(nullif(reject_reason,''),'(none)') r, count(*) n from home_homepost where status='rejected' and ingested_at >= %s and ingested_at < %s group by 1,2 order by 3 desc",
        w.sql_bounds(),
    )
    after = one(
        """
        select count(l.id) made, count(l.id) filter (where l.status<>'duplicate') uniq,
          count(distinct hp.listing_id) posted
        from home_homepost p join home_homelisting l on l.post_id=p.id
        left join home_homepublication hp on hp.listing_id=l.id and hp.published_at is not null
        where p.ingested_at >= %s and p.ingested_at < %s
        """,
        w.sql_bounds(),
    )
    latency = one(
        "select percentile_cont(0.5) within group (order by extract(epoch from reviewed_at-ingested_at)/60) p50, percentile_cont(0.9) within group (order by extract(epoch from reviewed_at-ingested_at)/60) p90 "
        "from home_homepost where reviewed_at is not null and ingested_at >= %s and ingested_at < %s",
        w.sql_bounds(),
    )
    pub_lat = one(
        "select percentile_cont(0.5) within group (order by extract(epoch from hp.published_at-p.reviewed_at)/3600) p50, percentile_cont(0.9) within group (order by extract(epoch from hp.published_at-p.reviewed_at)/3600) p90 "
        "from home_homepublication hp join home_homelisting l on l.id=hp.listing_id join home_homepost p on p.id=l.post_id where hp.published_at >= %s and hp.published_at < %s and p.reviewed_at is not null",
        w.sql_bounds(),
    )
    models = rows(
        "select model, count(*) n, count(*) filter (where status='accepted') acc from home_homepost where model not in ('rule','app','') and ingested_at >= %s and ingested_at < %s group by 1 order by 2 desc",
        w.sql_bounds(),
    )
    src = one("select count(*) filter (where enabled) en, count(*) filter (where enabled and (last_run_at is null or last_run_at < now() - interval '2 hour')) stale from home_homesource")
    sources = rows(
        """
        select s.id, s.username, s.kind, count(p.*) read, count(*) filter (where p.status='accepted') acc, count(*) filter (where p.status='rejected') rej,
          count(*) filter (where p.status='new') queue, count(l.id) filter (where l.status<>'duplicate') listings, count(l.id) filter (where l.status='duplicate') dup,
          count(distinct hp.listing_id) posted
        from home_homesource s join home_homepost p on p.source_id=s.id and p.ingested_at >= %s and p.ingested_at < %s
        left join home_homelisting l on l.post_id=p.id left join home_homepublication hp on hp.listing_id=l.id and hp.published_at is not null
        group by s.id order by read desc limit 40
        """,
        w.sql_bounds(),
    )
    d15 = w.day_list(15)
    per_day = rows(
        "select to_char((ingested_at at time zone 'America/Toronto')::date,'YYYY-MM-DD') d, count(*) filter (where status='accepted') acc, count(*) filter (where status='rejected' and model='rule') rule, "
        "count(*) filter (where status='rejected' and model<>'rule') ai, count(*) filter (where status in ('new','error')) other from home_homepost where ingested_at >= %s and ingested_at < %s group by 1",
        [_day_start(d15[0]), w.end],
    )
    pubs = rows("select to_char((published_at at time zone 'America/Toronto')::date,'YYYY-MM-DD') d, count(*) n from home_homepublication where published_at >= %s and published_at < %s group by 1", [_day_start(d15[0]), w.end])
    pd = {r["d"]: r for r in per_day}
    rule_r = [r for r in reasons if r["is_rule"]]
    ai_r = [r for r in reasons if not r["is_rule"]]
    nodes = [{"name": "Posts read"}, {"name": "Rules"}, {"name": "AI review"}, {"name": "Accepted"}]
    links = [
        {"source": "Posts read", "target": "Rules", "value": totals["rule"]},
        {"source": "Posts read", "target": "AI review", "value": totals["ai_reviewed"]},
        {"source": "AI review", "target": "Accepted", "value": totals["ai_acc"]},
    ]
    node_links = {"Posts read": "/admin/pulse/posts/", "Rules": "/admin/pulse/posts/?o=rule", "AI review": "/admin/pulse/posts/?o=ai", "Accepted": "/admin/pulse/posts/?o=posted"}
    if totals["app"]:
        nodes.append({"name": "Mini App posts"})
        links += [{"source": "Posts read", "target": "Mini App posts", "value": totals["app"]}, {"source": "Mini App posts", "target": "Accepted", "value": totals["app"]}]
    if totals["queue"] or totals["err"]:
        nodes.append({"name": "Waiting / error"})
        links.append({"source": "Posts read", "target": "Waiting / error", "value": totals["queue"] + totals["err"]})
        node_links["Waiting / error"] = "/admin/pulse/posts/?o=queue"
    for r in rule_r:
        name = f"Rule: {r['r']}"
        nodes.append({"name": name})
        links.append({"source": "Rules", "target": name, "value": r["n"]})
        node_links[name] = f"/admin/pulse/posts/?o=rule&reason={r['r']}"
    for r in ai_r[:5]:
        name = f"AI: {r['r']}"
        nodes.append({"name": name})
        links.append({"source": "AI review", "target": name, "value": r["n"]})
        node_links[name] = f"/admin/pulse/posts/?o=ai&reason={r['r']}"
    rest = sum(r["n"] for r in ai_r[5:])
    if rest:
        nodes.append({"name": "AI: other reasons"})
        links.append({"source": "AI review", "target": "AI: other reasons", "value": rest})
        node_links["AI: other reasons"] = "/admin/pulse/posts/?o=ai"
    charts = {
        "sankey": {"type": "sankey", "nodes": nodes, "links": [l for l in links if l["value"]], "nodeLinks": node_links},
        "after": {"type": "funnel", "color": "--s3", "steps": [["Listings made", after["made"]], ["Unique (not duplicate)", after["uniq"]], ["Posted to a city channel", after["posted"]]],
                  "links": ["/admin/pulse/posts/?o=dup", "/admin/pulse/posts/?o=accepted", "/admin/pulse/posts/?o=posted"]},
        "perday": {
            "type": "bars", "x": d15, "stack": True,
            "series": [{"name": "Rule dropped", "data": [pd.get(d, {}).get("rule", 0) for d in d15], "color": "--s6"}, {"name": "AI rejected", "data": [pd.get(d, {}).get("ai", 0) for d in d15], "color": "--s5"},
                       {"name": "Accepted", "data": [pd.get(d, {}).get("acc", 0) for d in d15], "color": "--s3"}, {"name": "Queue / error", "data": [pd.get(d, {}).get("other", 0) for d in d15], "color": "--s2"}],
            "links": [f"/admin/pulse/posts/?day={d}" for d in d15],
        },
        "reasons": {
            "type": "hbars", "y": [f"{'rule' if r['is_rule'] else 'AI'} · {r['r']}" for r in reasons], "series": [{"name": "Posts", "data": [r["n"] for r in reasons]}], "mono": True, "log": True,
            "links": [f"/admin/pulse/posts/?o={'rule' if r['is_rule'] else 'ai'}&reason={r['r']}" for r in reasons],
        },
        "pubs": {"type": "bars", "x": d15, "series": [{"name": "Channel posts", "data": _series(d15, {r["d"]: r["n"] for r in pubs})}], "links": [f"/admin/pulse/posts/?o=posted&day={d}" for d in d15]},
    }
    for m in models:
        m["rate"] = _pct(m["acc"], m["n"])
        m["w"] = round(m["acc"] * 100 / m["n"]) if m["n"] else 0
    for s in sources:
        s["rate"] = f"{s['acc'] * 100 / s['read']:.1f}%" if s["read"] else "—"
        s["w"] = min(100, round(s["acc"] * 1000 / s["read"])) if s["read"] else 0
    return _render(
        request, "pipeline.html", "pipeline", "Crawler & AI", charts,
        t=totals, after=after, src=src, models=models, sources=sources,
        rule_pct=_pct(totals["rule"], totals["read"]), ai_pct=_pct(totals["ai_acc"], totals["ai_reviewed"]), posted_pct=_pct(after["posted"], after["uniq"]),
        lat=latency, pub_lat=pub_lat, rule_parts=" · ".join(f"{r['r']} {r['n']:,}" for r in rule_r),
    )


@staff_only
def posts(request):
    w = Window(request)
    days = w.days
    outcome = request.GET.get("o", "")
    src = request.GET.get("src", "")
    city = request.GET.get("city", "")
    model = request.GET.get("model", "")
    reason = request.GET.get("reason", "")
    day = request.GET.get("day", "")
    q = request.GET.get("q", "").strip()
    try:
        page = max(1, int(request.GET.get("page", "1")))
    except ValueError:
        page = 1
    where = ["p.ingested_at >= %s and p.ingested_at < %s"] if not day else ["(p.ingested_at at time zone 'America/Toronto')::date = %s::date"]
    params: list = w.sql_bounds() if not day else [day]
    if src:
        where.append("s.username = %s")
        params.append(src)
    if city:
        where.append("l.city ilike %s")
        params.append(city)
    if model:
        where.append("p.model ilike %s")
        params.append(f"%{model}%")
    if reason:
        where.append("p.reject_reason = %s")
        params.append(reason)
    if q:
        if q.isdigit():
            where.append("(p.id = %s or l.id = %s or p.telegram_message_id = %s)")
            params += [int(q)] * 3
        else:
            where.append("(p.text ilike %s or s.username ilike %s)")
            params += [f"%{q}%", f"%{q}%"]
    base = f"from home_homepost p join home_homesource s on s.id=p.source_id left join home_homelisting l on l.post_id=p.id where {' and '.join(where)}"
    counts = {r["o"]: r["n"] for r in rows(f"select {OUTCOME_SQL} o, count(*) n {base} group by 1", params)}
    filtered = f"select * from (select p.id, p.ingested_at, p.posted_at, s.username src, s.kind src_kind, p.telegram_message_id mid, p.model, p.reject_reason, left(p.text, 300) text, " \
               f"l.id lid, l.city, l.price_amount, l.price_currency, l.review_note, {OUTCOME_SQL} o {base}) x"
    fparams = list(params)
    if outcome:
        filtered += " where x.o = %s"
        fparams.append(outcome)
    found = rows(filtered + " order by x.ingested_at desc, x.id desc limit %s offset %s", [*fparams, PAGE_SIZE + 1, (page - 1) * PAGE_SIZE])
    more = len(found) > PAGE_SIZE
    found = found[:PAGE_SIZE]
    for p in found:
        p["label"], p["state"] = OUTCOMES.get(p["o"], (p["o"], "n"))
        p["local"] = _local(p["ingested_at"])
    chips = [("", "All read", sum(counts.values()))] + [(k, OUTCOMES[k][0], counts.get(k, 0)) for k in ("posted", "accepted", "review", "dup", "ai", "rule", "queue", "error") if counts.get(k)]
    sources_list = [r["username"] for r in rows("select username from home_homesource where enabled order by username")]
    return _render(
        request, "posts.html", "posts", "Posts", None,
        posts=found, chips=[(k, label, n, _qs(request, o=k), k == outcome) for k, label, n in chips],
        sources_list=sources_list, f={"src": src, "city": city, "model": model, "reason": reason, "day": day, "q": q, "o": outcome},
        page_no=page, prev_link=_qs(request, page=str(page - 1)) if page > 1 else "", next_link=_qs(request, page=str(page + 1)) if more else "",
    )


_NUM = re.compile(r"(?<![\d.])(\d{3,5})(?![\d.])")
_FA = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def price_doubt(text: str, listings: int) -> list[int]:
    """Distinct amounts between 200 and 20,000 in the text. Several of them with one listing may mean offers were missed."""
    found = sorted({int(n) for n in _NUM.findall((text or "").translate(_FA).replace(",", "")) if 200 <= int(n) <= 20000})
    return found if len(found) > max(1, listings) else []


@staff_only
def post_detail(request, post_id: int):
    p = one(
        "select p.*, s.username src, s.kind src_kind, s.title src_title, s.default_city src_city from home_homepost p join home_homesource s on s.id=p.source_id where p.id=%s",
        [post_id],
    )
    if not p:
        raise Http404
    listings = rows("select * from home_homelisting where post_id=%s", [post_id])
    l = listings[0] if listings else None
    pubs, stats, reveals, reports, canonical = [], {}, [], [], None
    if l:
        pubs = rows(
            "select c.username, c.city, hp.message_ids, hp.published_at, hp.error from home_homepublication hp join home_homechannel c on c.id=hp.channel_id where hp.listing_id=%s order by hp.published_at",
            [l["id"]],
        )
        for pub in pubs:
            ids = _json(pub["message_ids"]) or []
            pub["url"] = f"https://t.me/{pub['username']}/{ids[0]}" if ids else ""
            pub["local"] = _local(pub["published_at"])
        if l.get("channel_message_id") and l.get("channel_id"):
            ch = one("select username from home_homechannel where id=%s", [l["channel_id"]])
            if ch:
                pubs.insert(0, {"username": ch["username"], "city": "country", "url": f"https://t.me/{ch['username']}/{l['channel_message_id']}", "local": _local(l["published_at"]), "error": ""})
        stats = {r["kind"]: r["n"] for r in rows("select kind, count(*) n from home_homelistingstat where listing_id=%s group by 1", [l["id"]])}
        reveals = rows(
            "select r.created_at, u.id uid, coalesce(u.telegram_username,'') username, u.first_name from home_contactreveal r join users_user u on u.id=r.user_id where r.listing_id=%s order by r.created_at",
            [l["id"]],
        )
        reports = rows("select reason, created_at from home_homereport where listing_id=%s order by created_at", [l["id"]])
        if l.get("canonical_id"):
            canonical = one("select id, post_id from home_homelisting where id=%s", [l["canonical_id"]])
        conf = _json(l.get("confidence")) or {}
        l["conf_rows"] = [(k, v, round(float(v) * 100)) for k, v in conf.items() if isinstance(v, (int, float))]
        l["app_link"] = telegram.mini_app_link(l["id"])
    fields = []
    if l:
        for name in ("kind", "property_type", "rental_mode", "country", "city", "area", "price_amount", "price_currency", "price_period", "price_basis", "deposit_amount", "rooms", "size_m2",
                     "furnished", "bills_included", "available_from", "available_to", "min_term_months", "roommate_gender", "lister_type", "contact_phone", "contact_telegram", "status", "needs_review", "review_note"):
            v = l.get(name)
            if v not in (None, "", "unknown"):
                fields.append((name.replace("_", " "), v))
    review = _json(p.get("review_json"))
    journey = [("Posted in source", p["posted_at"]), ("Read by crawler", p["ingested_at"]), ("Reviewed", p["reviewed_at"])]
    if l:
        journey.append(("Listing made", l["created_at"]))
    for pub in pubs:
        if pub.get("published_at"):
            journey.append((f"Posted to @{pub['username']}", pub["published_at"]))
    journey = [(name, _local(at), at) for name, at in journey if at]
    for i in range(1, len(journey)):
        gap = journey[i][2] - journey[i - 1][2]
        journey[i] = (*journey[i], gap)
    journey = [j if len(j) == 4 else (*j, None) for j in journey]
    journey = [(n, loc, ("" if g is None else (f"{g.total_seconds() / 3600:.0f} h later" if g > timedelta(hours=3) else f"{max(0, g.total_seconds()) / 60:.0f} min later"))) for n, loc, _at, g in journey]
    label, state = OUTCOMES.get(
        "queue" if p["status"] == "new" else "error" if p["status"] == "error" else ("rule" if p["model"] == "rule" else "ai") if p["status"] == "rejected"
        else "accepted" if not l else "dup" if l["status"] == "duplicate" else "posted" if pubs else "review" if l["needs_review"] else "accepted",
        ("", "n"),
    )
    return _render(
        request, "post.html", "post", f"Post {post_id}", None,
        p=p, l=l, pubs=pubs, stats=stats, reveals=reveals, reports=reports, canonical=canonical, fields=fields,
        review_pretty=json.dumps(review, ensure_ascii=False, indent=2) if review else "", journey=journey, label=label, state=state,
        doubt=price_doubt(p["text"], len(listings)) if p["status"] == "accepted" else [],
        src_url=f"https://t.me/{p['src']}/{p['telegram_message_id']}",
    )


@staff_only
def doubts(request):
    notes = rows(
        "select regexp_replace(review_note, '[0-9.]+$', '') note_kind, review_note, count(*) n from home_homelisting where needs_review and status='active' group by 1,2 order by 3 desc limit 12"
    )
    flagged = value("select count(*) from home_homelisting where needs_review and status='active'")
    conf = rows(
        "select width_bucket((confidence->>'overall')::numeric, 0, 1.0001, 10) b, count(*) n from home_homelisting where created_at > now() - interval '7 day' "
        "and jsonb_typeof(confidence)='object' and (confidence->>'overall') ~ '^[0-9.]+$' group by 1 order by 1"
    )
    low = sum(r["n"] for r in conf if r["b"] <= 8)
    reports = rows("select reason, count(*) n from home_homereport group by 1 order by 2 desc")
    gate = one("select count(*) total, count(*) filter (where missed) missed, max(created_at) last from home_homegatesample where created_at > now() - interval '7 day'")
    items = rows(
        """
        (select l.id lid, l.post_id pid, 'Flagged: ' || l.review_note why, l.city, s.username src, left(p.text, 200) text, l.updated_at at
         from home_homelisting l join home_homepost p on p.id=l.post_id join home_homesource s on s.id=p.source_id
         where l.needs_review and l.status='active' order by l.updated_at desc limit 60)
        union all
        (select l.id, l.post_id, 'User report: ' || r.reason, l.city, s.username, left(p.text, 200), r.created_at
         from home_homereport r join home_homelisting l on l.id=r.listing_id join home_homepost p on p.id=l.post_id join home_homesource s on s.id=p.source_id
         order by r.created_at desc limit 30)
        union all
        (select null, g.post_id, 'Rule drop the AI would accept', null, s.username, left(p.text, 200), g.created_at
         from home_homegatesample g join home_homepost p on p.id=g.post_id join home_homesource s on s.id=p.source_id where g.missed order by g.created_at desc limit 30)
        order by at desc
        """
    )
    for it in items:
        it["local"] = _local(it["at"])
    buckets = [f"{i / 10:.1f}–{(i + 1) / 10:.1f}" for i in range(10)]
    by_b = {r["b"]: r["n"] for r in conf}
    charts = {
        "notes": {"type": "hbars", "y": [r["review_note"] for r in notes], "series": [{"name": "Listings", "data": [r["n"] for r in notes]}], "color": "--warn"},
        "conf": {"type": "bars", "x": buckets, "series": [{"name": "Listings", "data": [by_b.get(i + 1, 0) for i in range(10)]}], "category": True, "warnBelow": 8},
    }
    return _render(request, "doubts.html", "doubts", "AI doubts", charts, flagged=flagged, low=low, reports=reports, report_total=sum(r["n"] for r in reports), gate=gate, items=items)


# ---------------------------------------------------------------- listings and health


@staff_only
def listings(request):
    w = Window(request)
    days = w.days
    k = one(
        "select count(*) filter (where status='active') live, count(*) filter (where status='active' and kind='offer') offer, count(*) filter (where status='active' and kind='wanted') wanted, "
        "count(*) filter (where created_at >= %s and created_at < %s and status<>'duplicate') new_r, count(*) filter (where owner_claimed_at is not null) owner from home_homelisting",
        w.sql_bounds(),
    )
    alerts = value("select count(*) from home_homealert")
    d30 = w.day_list(30)
    per_day = rows("select to_char((created_at at time zone 'America/Toronto')::date,'YYYY-MM-DD') d, count(*) n from home_homelisting where status<>'duplicate' and created_at >= %s and created_at < %s group by 1", [_day_start(d30[0]), w.end])
    cities = rows(
        """
        select l.city, count(*) filter (where l.status='active') live, count(*) filter (where l.created_at >= %s and l.created_at < %s and l.status<>'duplicate') new_r,
          (select count(*) from home_contactreveal r join home_homelisting l2 on l2.id=r.listing_id where l2.city=l.city) reveals,
          (select count(*) from home_homealert a where a.city=l.city) alerts,
          (select count(*) from outreach_outreachmessage m where m.city=l.city and m.status='SENT') out_sent,
          (select count(*) from outreach_outreachmessage m where m.city=l.city and m.replied_at is not null) out_rep
        from home_homelisting l where l.city<>'' group by l.city having count(*) filter (where l.status='active') > 0 order by live desc limit 20
        """,
        w.sql_bounds(),
    )
    users_by_city = Counter(u["city"] for u in people.acquired())
    for c in cities:
        c["users"] = users_by_city.get(c["city"], 0)
    top = cities[:12]
    charts = {
        "perday": {"type": "bars", "x": d30, "series": [{"name": "New listings", "data": _series(d30, {r["d"]: r["n"] for r in per_day})}], "color": "--s2", "links": [f"/admin/pulse/posts/?day={d}" for d in d30]},
        "bycity": {"type": "hbars", "y": [c["city"] for c in top], "series": [{"name": "Live", "data": [c["live"] for c in top]}], "links": [f"/admin/pulse/posts/?city={c['city']}&o=posted" for c in top]},
    }
    return _render(request, "listings.html", "listings", "Listings & cities", charts, k=k, alerts=alerts, cities=cities)


@staff_only
def health(request):
    events = rows("select key, count(*) n from outreach_outreachhealthevent where created_at > now() - interval '7 day' group by 1 order by 2 desc limit 15")
    recent = rows("select key, left(detail, 220) detail, created_at from outreach_outreachhealthevent where created_at > now() - interval '3 day' order by created_at desc limit 25")
    for r in recent:
        r["local"] = _local(r["created_at"])
    gaps = {
        "botstart": value("select count(*) from users_botstart"),
        "gate7": value("select count(*) from home_homegatesample where created_at > now() - interval '7 day'"),
        "botmsg_first": _local(value("select min(created_at) from home_homebotmessage", default=None)),
    }
    charts = {"events": {"type": "hbars", "y": [e["key"] for e in events], "series": [{"name": "Events", "data": [e["n"] for e in events]}], "mono": True, "color": "--s5"}}
    return _render(request, "health.html", "health", "Health", charts, jobs=_jobs(), recent=recent, gaps=gaps)


# ---------------------------------------------------------------- promo: forwards into groups, admins, channel posts


def _int(raw) -> int | None:
    try:
        return int(raw) if raw else None
    except ValueError:
        return None


def _fmt_year(dt) -> str:
    """Dec 1, 2026 14:05 (Toronto)."""
    dt = dt.astimezone(TZ)
    return f"{dt:%b} {dt.day}, {dt.year} {dt:%H:%M}"


@staff_only
def promo(request):
    from pulse import promo as p

    w = Window(request)
    admin_id, channel_id = _int(request.GET.get("admin")), _int(request.GET.get("city"))
    post_channel = p.default_post_channel(_int(request.GET.get("pch")) or channel_id)
    days = w.day_list(7)
    groups = p.group_table(w.start, w.end, admin_id, channel_id)
    team = p.admin_table(w.start, w.end, admin_id)
    views_chart, follows_chart, src_totals = p.channel_sources(days, w.start, w.end, channel_id)
    post_chart, post_rows = p.post_views(days, w.start, w.end, TZ, post_channel)
    feed = p.feed(w.start, w.end, admin_id, channel_id)
    for row in feed:
        row["local"] = _fmt_year(row["at"])
    for row in groups:
        row["last_local"] = _fmt_year(row["last"]) if row["last"] else ""
    chans = p.channels()
    charts = {
        "fwd-day": p.forwards_by_day(days, w.start, w.end, TZ, admin_id, channel_id),
        "src-views": views_chart,
        "src-follows": follows_chart,
        "post-views": post_chart,
    }
    totals = {
        "forwards": sum(g["forwards"] for g in groups),
        "gone": sum(g["gone"] for g in groups),
        "views": sum(g["views"] or 0 for g in groups),
        "joins": round(sum(g["joins"] for g in groups), 1),
        "starts": round(sum(g["starts"] for g in groups), 1),
        "opens": round(sum(g["opens"] for g in groups), 1),
    }
    from pulse import group_agent as ga

    agent_on = ga.has_tables()
    gstate = request.GET.get("gstate", "")
    agent_groups = ga.group_rows(w.start, w.end, gstate) if agent_on else []
    agent_events = ga.event_rows(w.start, w.end, _int(request.GET.get("ggroup")) or 0) if agent_on else []
    return _render(
        request, "promo.html", "promo", "Promo & admins", charts,
        agent_on=agent_on, agent_groups=agent_groups, agent_events=agent_events, agent_totals=ga.totals(agent_groups),
        agent_states=ga.state_counts() if agent_on else {}, agent_switch=ga.switch_state() if agent_on else "",
        sel_gstate=gstate, sel_ggroup=_int(request.GET.get("ggroup")) or 0,
        groups=groups, team=team, feed=feed, totals=totals, src=src_totals, posts=post_rows,
        chans=[(c.pk, p.channel_name(c), c.username) for c in chans], admins=[(a.pk, a.name or a.telegram_user_id) for a in p.admins()],
        sel_admin=admin_id, sel_city=channel_id, post_channel=post_channel,
        post_channel_name=next((p.channel_name(c) for c in chans if c.pk == post_channel), ""),
        fake_members=p.FAKE_SPONSOR_MEMBERS, last_forward=p.last_forward_at(),
    )


# ---------------------------------------------------------------- engagement and bot audience (Pulse v2, 2026-12-10)

SIDE_LABELS = (("all", "All"), ("housing", "Housing"), ("courier", "Courier"))


def _stick(a: dict | None) -> str:
    return _pct(a["d1"], a["d30"]) if a else "—"


def _ctr(steps: list[int] | None, i: int) -> dict:
    """Step i → i+1 of a people funnel: {"a", "b", "pct"}."""
    if not steps:
        return {"a": None, "b": None, "pct": "—"}
    return {"a": steps[i], "b": steps[i + 1], "pct": _pct(steps[i + 1], steps[i])}


def _alert_ctr(w: Window) -> dict:
    """People sent a housing alert in the window who opened the Mini App within 24 h after one."""
    sql, params = _team_sql("u")
    r = one(
        "select count(distinct s.telegram_user_id) a, count(distinct s.telegram_user_id) filter (where exists ("
        "select 1 from home_homeentry e where e.telegram_user_id = s.telegram_user_id and e.created_at >= s.sent_at and e.created_at < s.sent_at + interval '1 day')) b "
        "from home_homealertsent s left join users_user u on u.telegram_user_id = s.telegram_user_id "
        f"where s.status = 'sent' and s.sent_at >= %s and s.sent_at < %s and s.telegram_user_id < %s {sql}",
        [*w.sql_bounds(), SYNTHETIC_TG, *params],
    )
    return {"a": r["a"], "b": r["b"], "pct": _pct(r["b"], r["a"])}


def _channel_ctr(w: Window) -> dict:
    """Channel post views in the window (last snapshot of each post) against Mini App opens from a channel link (`ch*`)."""
    views = value(
        "select coalesce(sum(v), 0) from (select distinct on (channel_id, message_id) views v from adminyar_postviewsnapshot "
        "where at >= %s and at < %s order by channel_id, message_id, at desc) x",
        w.sql_bounds(),
    ) or 0
    sql, params = _team_sql("u")
    opens = value(
        "select count(*) from home_homeentry e left join users_user u on u.telegram_user_id = e.telegram_user_id "
        f"where e.source like 'ch%%' and e.created_at >= %s and e.created_at < %s and coalesce(e.telegram_user_id, 0) < %s {sql}",
        [*w.sql_bounds(), SYNTHETIC_TG, *params],
    ) or 0
    return {"a": views, "b": opens, "pct": _pct(opens, views)}


def _new_users(w: Window) -> dict:
    """Real sign-ups per Toronto day (no market imports, no `is_team`), days without a sign-up as 0.

    A preset shows exactly its last N days (24h: today); All starts at the first sign-up.
    """
    days = w.day_list(1)
    if not w.custom and w.key != "all":
        days = days[-RANGES[w.key]:]
    found = rows(
        "select to_char((u.created_at at time zone 'America/Toronto')::date,'YYYY-MM-DD') d, count(*) n "
        "from users_user u where u.created_at >= %s and u.created_at < %s and not u.from_market and not u.is_team group by 1",
        [_day_start(days[0]), w.end],
    )
    per_day = {r["d"]: r["n"] for r in found}
    if not w.custom and w.key == "all":
        days = days[next((i for i, d in enumerate(days) if d in per_day), len(days) - 1):]
    data = _series(days, per_day)
    return {"x": days, "data": data, "total": sum(data)}


@staff_only
def engagement(request):
    w = Window(request, default="30")
    team = people.team_ids()
    active = posthog.active_by_side(team)
    d30 = w.day_list(30)
    trend = posthog.active_per_day_by_side((_day_start(d30[0]), w.end), team)
    sess = posthog.sessions(w.span, team)
    cohorts = posthog.retention(team)
    browse = posthog.funnel(["feed_view", "listing_open", "contact_tap", "contact_revealed"], w.span, team)
    ctrs = [
        ("Feed → listing", _ctr(browse, 0), "posthog feed_view → listing_open · people"),
        ("Listing → contact tap", _ctr(browse, 1), "posthog listing_open → contact_tap · people"),
        ("Tap → contact got", _ctr(browse, 2), "posthog contact_tap → contact_revealed · people"),
        ("Alert sent → app open", _alert_ctr(w), "home_homealertsent sent → home_homeentry within 24 h · people"),
        ("Channel post → app open", _channel_ctr(w), "adminyar_postviewsnapshot views → home_homeentry source ch* · opens"),
    ]
    sides = [{"key": k, "label": label, "a": (active or {}).get(k), "stick": _stick((active or {}).get(k))} for k, label in SIDE_LABELS]
    ds = w.day_list(14)
    new_users = _new_users(w)
    charts = {
        "newusers": {"type": "bars", "x": new_users["x"], "series": [{"name": "New users", "data": new_users["data"]}]},
        "trend": {
            "type": "line", "x": d30, "missing": trend is None,
            "series": [{"name": label, "data": [(trend or {}).get(d, {}).get(k) if trend else None for d in d30]} for k, label in SIDE_LABELS],
        },
        "sessions": {
            "type": "bars", "x": ds, "missing": sess is None,
            "series": [{"name": "Sessions", "data": [(sess or {}).get("per_day", {}).get(d, 0) for d in ds]}],
        },
    }
    return _render(
        request, "engagement.html", "engagement", "Engagement", charts,
        sides=sides, active=active, sess=sess, cohorts=cohorts, weeks=range(7), ctrs=ctrs, new_total=new_users["total"],
        range_default="30",
    )


BOTS = (("housing", "Housing bot", "home_homeentry"), ("courier", "Courier bot", "courier_courierentry"))
LAPSED_DAYS = 14


def _bot_audience(bot: str, entry_table: str) -> dict:
    """Started / opened app / bot-only / app-only / reachable / blocked / unknown for one bot. Team and shadow users left out."""
    sql, params = _team_sql("u")
    send_ok = (
        "exists (select 1 from home_homealertsent s where s.telegram_user_id = b.tg and s.status = 'sent' "
        "and s.sent_at = (select max(sent_at) from home_homealertsent s2 where s2.telegram_user_id = b.tg))"
        if bot == "housing" else "false"
    )
    r = one(
        "with b as (select distinct bs.telegram_user_id tg from users_botstart bs join users_user u on u.id = bs.user_id "
        f"where bs.bot = %s and bs.telegram_user_id < %s {sql}), "
        f"e as (select distinct x.telegram_user_id tg from {entry_table} x left join users_user u on u.telegram_user_id = x.telegram_user_id "
        f"where x.telegram_user_id is not null and x.telegram_user_id < %s {sql}), "
        "m as (select telegram_user_id tg, status from users_botmembership where bot = %s) "
        "select (select count(*) from b) started, (select count(*) from b where tg in (select tg from e)) opened, "
        "(select count(*) from b where tg not in (select tg from e)) bot_only, (select count(*) from e where tg not in (select tg from b)) app_only, "
        "(select count(*) from b left join m on m.tg = b.tg where m.status = 'blocked') blocked, "
        f"(select count(*) from b left join m on m.tg = b.tg where coalesce(m.status, '') <> 'blocked' and (m.status = 'member' or {send_ok})) reachable",
        [bot, SYNTHETIC_TG, *params, SYNTHETIC_TG, *params, bot],
    )
    r["unknown"] = r["started"] - r["blocked"] - r["reachable"]
    r["sources"] = rows(
        "select coalesce(nullif(first.source, ''), 'unknown') source, count(*) n from (select distinct on (bs.telegram_user_id) bs.source "
        f"from users_botstart bs join users_user u on u.id = bs.user_id where bs.bot = %s and bs.telegram_user_id < %s {sql} "
        "order by bs.telegram_user_id, bs.started_at) first group by 1 order by n desc",
        [bot, SYNTHETIC_TG, *params],
    )
    return r


def _audience_list(kind: str, limit: int = 100) -> list[dict]:
    """Bot-only people (started a bot, never opened its Mini App) or lapsed people (active before, nothing in LAPSED_DAYS)."""
    sql, params = _team_sql("u")
    if kind == "bot_only":
        found = rows(
            "select u.id, bs.telegram_user_id tg, bs.bot, max(bs.started_at) last_at, (array_agg(bs.source order by bs.started_at))[1] source "
            "from users_botstart bs join users_user u on u.id = bs.user_id "
            f"where bs.telegram_user_id < %s {sql} and not exists (select 1 from home_homeentry e where e.telegram_user_id = bs.telegram_user_id) "
            "and not exists (select 1 from courier_courierentry c where c.telegram_user_id = bs.telegram_user_id) "
            "group by u.id, bs.telegram_user_id, bs.bot order by last_at desc limit %s",
            [SYNTHETIC_TG, *params, limit],
        )
    else:
        found = rows(
            "select u.id, x.tg, x.bot, x.last_at, x.source from (select telegram_user_id tg, 'housing' bot, max(created_at) last_at, "
            "(array_agg(source order by created_at))[1] source from home_homeentry where telegram_user_id is not null group by 1 "
            "union all select telegram_user_id, 'courier', max(created_at), (array_agg(source order by created_at))[1] from courier_courierentry "
            "where telegram_user_id is not null group by 1) x join users_user u on u.telegram_user_id = x.tg "
            f"where x.tg < %s {sql} and x.last_at < now() - make_interval(days => %s) "
            "and not exists (select 1 from home_homeentry e where e.telegram_user_id = x.tg and e.created_at >= now() - make_interval(days => %s)) "
            "and not exists (select 1 from courier_courierentry c where c.telegram_user_id = x.tg and c.created_at >= now() - make_interval(days => %s)) "
            "order by x.last_at desc limit %s",
            [SYNTHETIC_TG, *params, LAPSED_DAYS, LAPSED_DAYS, LAPSED_DAYS, limit],
        )
    by_tg = {u["tg"]: u for u in people.users()}
    out = []
    for r in found:
        u = by_tg.get(r["tg"], {})
        out.append({**r, "name": u.get("name") or f"#{r['id']}", "username": u.get("username"), "link": u.get("link"), "status": None})
    status = {(m["telegram_user_id"], m["bot"]): m["status"] for m in rows(
        "select telegram_user_id, bot, status from users_botmembership where telegram_user_id = any(%s)", [[r["tg"] for r in out]],
    )} if out else {}
    for r in out:
        r["status"] = status.get((r["tg"], r["bot"]))
    return out


@staff_only
def audience(request):
    bots = []
    charts = {}
    for key, label, table in BOTS:
        a = _bot_audience(key, table)
        bots.append({"key": key, "label": label, **a})
        charts[f"reach_{key}"] = {
            "type": "donut",
            "data": [{"name": "Reachable", "value": a["reachable"]}, {"name": "Blocked", "value": a["blocked"]}, {"name": "Unknown", "value": a["unknown"]}],
        }
        charts[f"src_{key}"] = {"type": "hbars", "y": [s["source"] for s in a["sources"][:15]], "series": [{"name": "People", "data": [s["n"] for s in a["sources"][:15]]}], "mono": True}
    return _render(
        request, "audience.html", "audience", "Bot audience", charts,
        bots=bots, bot_only=_audience_list("bot_only"), lapsed=_audience_list("lapsed"), lapsed_days=LAPSED_DAYS,
    )


# ---------------------------------------------------------------- courier pulse (Pulse v2, 2026-12-10)


def _courier_funnel(w: Window) -> list[list]:
    """People at each courier step inside the window. Each step is counted on its own, not as the same people moving on."""
    sql, params = _team_sql("u")
    b = w.sql_bounds()
    r = one(
        "select "
        f"(select count(distinct bs.telegram_user_id) from users_botstart bs join users_user u on u.id = bs.user_id where bs.bot = 'courier' and bs.started_at >= %s and bs.started_at < %s and bs.telegram_user_id < %s {sql}) started, "
        f"(select count(distinct e.telegram_user_id) from courier_courierentry e left join users_user u on u.telegram_user_id = e.telegram_user_id where e.created_at >= %s and e.created_at < %s and coalesce(e.telegram_user_id, 0) < %s {sql}) opened, "
        f"(select count(distinct r.user_id) from item_requests_itemrequest r join users_user u on u.id = r.user_id where not r.imported and r.type = 'DEMAND' and r.created_at >= %s and r.created_at < %s {sql}) demand, "
        f"(select count(distinct r.user_id) from item_requests_itemrequest r join users_user u on u.id = r.user_id where not r.imported and r.type = 'SUPPLY' and r.created_at >= %s and r.created_at < %s {sql}) supply, "
        "(select count(*) from matching_match m where m.created_at >= %s and m.created_at < %s) matches, "
        f"(select count(distinct x.user_id) from courier_couriercontactreveal x join users_user u on u.id = x.user_id where x.created_at >= %s and x.created_at < %s {sql}) revealed, "
        f"(select count(distinct i.requester_id) from courier_courierintro i join users_user u on u.id = i.requester_id where i.created_at >= %s and i.created_at < %s {sql}) intro, "
        f"(select count(distinct g.rater_id) from matching_matchrating g join users_user u on u.id = g.rater_id where g.created_at >= %s and g.created_at < %s {sql}) rated",
        [*b, SYNTHETIC_TG, *params, *b, SYNTHETIC_TG, *params, *b, *params, *b, *params, *b, *b, *params, *b, *params, *b, *params],
    )
    return [
        ["Started the bot", r["started"]], ["Opened the app", r["opened"]], ["Posted a package", r["demand"]], ["Posted a trip", r["supply"]],
        ["Matches made", r["matches"]], ["Got a contact", r["revealed"]], ["Asked for an intro", r["intro"]], ["Rated a match", r["rated"]],
    ]


def _courier_users(limit: int = 200) -> list[dict]:
    """Everyone who touched the courier side (bot start, app open, a real request), newest activity first."""
    sql, params = _team_sql("u")
    return rows(
        "with t as (select bs.user_id uid, bs.started_at at from users_botstart bs where bs.bot = 'courier' "
        "union all select u.id, e.created_at from courier_courierentry e join users_user u on u.telegram_user_id = e.telegram_user_id "
        "union all select r.user_id, r.created_at from item_requests_itemrequest r where not r.imported) "
        "select u.id, u.telegram_user_id tg, u.telegram_username username, trim(coalesce(u.first_name,'') || ' ' || coalesce(u.last_name,'')) name, "
        "min(t.at) first_at, max(t.at) last_at, "
        "(select count(*) from item_requests_itemrequest r where r.user_id = u.id and not r.imported) requests, "
        "(select count(*) from courier_couriercontactreveal x where x.user_id = u.id) reveals, "
        "(select status from users_botmembership m where m.telegram_user_id = u.telegram_user_id and m.bot = 'courier') status "
        f"from t join users_user u on u.id = t.uid where u.telegram_user_id < %s {sql} group by u.id order by last_at desc limit %s",
        [SYNTHETIC_TG, *params, limit],
    )


@staff_only
def courier(request):
    w = Window(request)
    team = people.team_ids()
    b = w.sql_bounds()
    sql, params = _team_sql("u")
    active = (posthog.active_by_side(team) or {}).get("courier")
    opens = one(
        "select count(distinct e.telegram_user_id) filter (where e.created_at >= now() - interval '1 day') d1, "
        "count(distinct e.telegram_user_id) filter (where e.created_at >= now() - interval '7 day') d7, count(distinct e.telegram_user_id) d30 "
        f"from courier_courierentry e left join users_user u on u.telegram_user_id = e.telegram_user_id where e.created_at >= now() - interval '30 day' and coalesce(e.telegram_user_id, 0) < %s {sql}",
        [SYNTHETIC_TG, *params],
    )
    reqs = one(
        "select count(*) filter (where not imported) real_n, count(*) filter (where imported) imported_n, "
        "count(*) filter (where not imported and type = 'DEMAND') real_demand, count(*) filter (where not imported and type = 'SUPPLY') real_supply, "
        "count(*) filter (where status = 'ACTIVE' and expires_at > now()) live "
        "from item_requests_itemrequest r join users_user u on u.id = r.user_id "
        f"where r.created_at >= %s and r.created_at < %s and (r.imported or (true {sql}))",
        [*b, *params],
    )
    routes = rows(
        "select r.origin_country || ':' || r.origin_city || ' → ' || r.destination_country || ':' || r.destination_city route, "
        "count(*) filter (where not r.imported) real_n, count(*) filter (where r.imported) imported_n, count(*) n "
        "from item_requests_itemrequest r join users_user u on u.id = r.user_id "
        f"where r.created_at >= %s and r.created_at < %s and (r.imported or (true {sql})) group by 1 order by n desc limit 15",
        [*b, *params],
    )
    alerts = one(
        "select (select count(*) from courier_courieralertsent s where s.sent_at >= %s and s.sent_at < %s) sent, "
        "(select count(*) from courier_courierroutealert a where a.active) active_alerts, "
        "(select count(*) from courier_courierroutealert a join users_botmembership m on m.telegram_user_id = a.telegram_user_id and m.bot = 'courier' "
        "where a.active and m.status = 'blocked') blocked_owners",
        b,
    )
    ph_alerts = posthog.event_counts(["courier_alert_sent", "courier_alert_blocked"], w.span, team)
    per_day = {r["d"]: r for r in rows(
        "select to_char(r.created_at at time zone 'America/Toronto', 'YYYY-MM-DD') d, count(*) filter (where not r.imported) real_n, count(*) filter (where r.imported) imported_n "
        "from item_requests_itemrequest r join users_user u on u.id = r.user_id "
        f"where r.created_at >= %s and (r.imported or (true {sql})) group by 1",
        [_day_start(w.day_list(14)[0]), *params],
    )}
    d14 = w.day_list(14)
    funnel = _courier_funnel(w)
    charts = {
        "funnel": {"type": "funnel", "color": "--s3", "steps": funnel},
        "requests": {
            "type": "bars", "x": d14, "stack": True,
            "series": [{"name": "Real", "data": [per_day.get(d, {}).get("real_n", 0) for d in d14]}, {"name": "Imported", "data": [per_day.get(d, {}).get("imported_n", 0) for d in d14]}],
        },
        "routes": {
            "type": "hbars", "y": [r["route"] for r in routes], "mono": True,
            "series": [{"name": "Real", "data": [r["real_n"] for r in routes]}, {"name": "Imported", "data": [r["imported_n"] for r in routes]}],
        },
    }
    return _render(
        request, "courier.html", "courier", "Courier", charts,
        active=active, opens=opens, reqs=reqs, alerts=alerts, ph_alerts=ph_alerts, users=_courier_users(),
    )


# ---------------------------------------------------------------- website (Pulse v2, 2026-12-10)


def _site_conversions(w: Window) -> dict:
    """People whose bot start or app open in the window carried a website payload (`site` / `site-<page>`), and the page they came from."""
    sql, params = _team_sql("u")
    b = w.sql_bounds()
    found = rows(
        "with s as ("
        "select bs.telegram_user_id tg, bs.source, 'bot ' || bs.bot via from users_botstart bs where bs.started_at >= %s and bs.started_at < %s and bs.source like 'site%%' "
        "union all select e.telegram_user_id, e.source, 'housing app' from home_homeentry e where e.created_at >= %s and e.created_at < %s and e.source like 'site%%' "
        "union all select e.telegram_user_id, e.source, 'courier app' from courier_courierentry e where e.created_at >= %s and e.created_at < %s and e.source like 'site%%') "
        "select s.source, s.via, count(distinct s.tg) people from s left join users_user u on u.telegram_user_id = s.tg "
        f"where s.tg is not null and s.tg < %s {sql} group by s.source, s.via order by people desc",
        [*b, *b, *b, SYNTHETIC_TG, *params],
    )
    total = value(
        "with s as (select telegram_user_id tg from users_botstart where started_at >= %s and started_at < %s and source like 'site%%' "
        "union select telegram_user_id from home_homeentry where created_at >= %s and created_at < %s and source like 'site%%' "
        "union select telegram_user_id from courier_courierentry where created_at >= %s and created_at < %s and source like 'site%%') "
        f"select count(distinct s.tg) from s left join users_user u on u.telegram_user_id = s.tg where s.tg is not null and s.tg < %s {sql}",
        [*b, *b, *b, SYNTHETIC_TG, *params],
    )
    return {"people": total or 0, "rows": found}


@staff_only
def web(request):
    w = Window(request)
    site = posthog.site_stats(w.span)
    conv = _site_conversions(w)
    d = w.day_list(14)
    per_day = (site or {}).get("per_day", {})
    visitors = (site or {}).get("visitors") or 0
    reached = min(100, round(conv["people"] * 100 / visitors)) if visitors else None
    charts = {
        "daily": {
            "type": "bars", "x": d, "missing": site is None,
            "series": [{"name": "Visitors", "data": [per_day.get(x, {}).get("visitors", 0) for x in d]}, {"name": "Pageviews", "data": [per_day.get(x, {}).get("pageviews", 0) for x in d]}],
        },
        "pages": {
            "type": "hbars", "y": [p["path"] for p in (site or {}).get("pages", [])[:12]], "mono": True, "missing": site is None,
            "series": [{"name": "Pageviews", "data": [p["views"] for p in (site or {}).get("pages", [])[:12]]}],
        },
    }
    return _render(
        request, "web.html", "web", "Website", charts,
        site=site, conv=conv, reached=reached, never=(None if reached is None else 100 - reached),
    )
