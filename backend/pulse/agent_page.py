"""Pulse outreach, agent view (autopilot brief 2026-12-17): one account (or all), sent / replied / opened / joined per day,
kind and city, why messages did not go, the account's events, problem flags, and every number opens its list, and a row opens
the whole chat. Read only; every value reaches SQL as a bound parameter; text is escaped by the template; phone-like digits
are masked in anything we print."""

from __future__ import annotations

import re
from datetime import date

from django.http import Http404

from pulse import people
from pulse.db import rows, value
from pulse.views import TZ, Window, _dt, _json, _local, _pct, _qs, _render, staff_only

TORONTO = "America/Toronto"
# metric -> (label, timestamp column). The column names are ours, never the request's.
METRICS = {
    "sent": ("Sent", "m.sent_at"),
    "replied": ("Replied", "m.replied_at"),
    "opened": ("Opened our link", "m.opened_at"),
    "joined": ("Joined (opened the app or started the bot)", "m.member_at"),
}
UNSENT_STATUSES = ("FAILED", "SKIPPED", "HELD")
UNSENT_REASON = "coalesce(nullif(m.error_code, ''), lower(m.status))"
CORRECTION = r"(منظورم|اشتباه|نگفتم|نخواستم|نه نه|غلط|درست نیست|sorry i meant|i meant|wrong)"
SEEKER_KINDS = ("S1", "S1B", "S2")
NO_ANSWER_AFTER = "1 hour"
PHONE = re.compile(r"(?<!\d)(\+?\d[\d\s().-]{6,}\d)(?!\d)")
FLAGS = {
    "no_answer": "No answer after 1 hour",
    "unknown": "A question the agent does not know",
    "human_silent": "In human mode, nobody replied",
    "correction": "Person corrects or repeats",
    "seeker_photo": "Photo from a home seeker",
}
LIMIT = 100


def mask(text: str) -> str:
    """Phone-like numbers keep their last two digits only."""

    def hide(match: re.Match) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        return "•" * max(len(digits) - 2, 0) + digits[-2:] if len(digits) >= 7 else match.group(0)

    return PHONE.sub(hide, text or "")


def _clip(text: str, limit: int = 220) -> str:
    text = mask(text or "").replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Scope:
    """The account and window every query of the page shares."""

    def __init__(self, request):
        self.w = Window(request)
        name = (request.GET.get("account") or "").strip().lstrip("@").lower()
        self.account = name
        self.account_id = value("select id from outreach_outreachaccount where name = %s", [name], default=None) if name else None
        if name and self.account_id is None:
            self.account = ""
        self.day = self._day(request.GET.get("day", ""))
        self.kind = (request.GET.get("kind") or "")[:8]
        self.city = (request.GET.get("city") or "")[:64]
        self.reason = (request.GET.get("reason") or "")[:64]

    @staticmethod
    def _day(raw: str) -> str:
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError:
            return ""

    def message_where(self, metric: str, *, with_filters: bool) -> tuple[str, list]:
        """The one rule for "this message counts as <metric>": the numbers and their lists both use it."""
        if metric == "unsent":
            sql, params = "m.status = any(%s) and m.created_at >= %s and m.created_at < %s", [list(UNSENT_STATUSES), *self.w.sql_bounds()]
            col = "m.created_at"
        else:
            col = METRICS[metric][1]
            sql, params = f"{col} >= %s and {col} < %s", self.w.sql_bounds()
            if metric == "sent":
                sql += " and m.status = 'SENT'"
        if self.account_id is not None:
            sql += " and m.account_id = %s"
            params.append(self.account_id)
        if with_filters:
            if self.day:
                sql += f" and (({col} at time zone '{TORONTO}')::date) = %s"
                params.append(self.day)
            if self.kind:
                sql += " and m.kind = %s"
                params.append(self.kind)
            if self.city:
                sql += " and m.city = %s"
                params.append(self.city)
            if self.reason and metric == "unsent":
                sql += f" and {UNSENT_REASON} = %s"
                params.append(self.reason)
        return sql, params

    def conversation_account(self, alias: str = "c") -> tuple[str, list]:
        return (f" and {alias}.account_id = %s", [self.account_id]) if self.account_id is not None else ("", [])


def _group(scope: Scope, metric: str, expr: str) -> dict:
    where, params = scope.message_where(metric, with_filters=False)
    found = rows(f"select {expr} k, count(*) n from outreach_outreachmessage m where {where} group by 1", params)
    return {row["k"]: row["n"] for row in found}


def _table(scope: Scope, expr_for: str, keys: list[str] | None = None) -> list[dict]:
    """Rows of one dimension (day, kind, city) with the four numbers each."""
    metrics = {metric: _group(scope, metric, expr_for.format(col=METRICS[metric][1])) for metric in METRICS}
    found = sorted({key for counts in metrics.values() for key in counts if key not in (None, "")})
    for key in keys or []:
        if key not in found:
            found.append(key)
    return [{"key": key, **{metric: metrics[metric].get(key, 0) for metric in METRICS}} for key in found]


def _flags(scope: Scope) -> dict[str, list[dict]]:
    acct_sql, acct_params = scope.conversation_account("c")
    start, end = scope.w.sql_bounds()
    found: dict[str, list[dict]] = {}
    found["no_answer"] = rows(
        f"""select c.id, c.username, c.state, a.name account, c.last_inbound_at at,
              (select t.text from outreach_outreachturn t where t.conversation_id=c.id and t.direction='in' order by t.created_at desc limit 1) text
            from outreach_outreachconversation c join outreach_outreachaccount a on a.id=c.account_id
            where c.state = 'open' and c.last_inbound_at is not null and c.last_inbound_at >= %s and c.last_inbound_at < now() - interval '{NO_ANSWER_AFTER}'
              and (c.last_outbound_at is null or c.last_outbound_at < c.last_inbound_at){acct_sql}
            order by c.last_inbound_at desc limit {LIMIT}""",
        [start, *acct_params],
    )
    found["unknown"] = rows(
        f"""select c.id, c.username, c.state, a.name account, t.created_at at,
              coalesce(nullif(t.action_detail->>'question', ''), t.text) text
            from outreach_outreachturn t join outreach_outreachconversation c on c.id=t.conversation_id join outreach_outreachaccount a on a.id=c.account_id
            where t.created_at >= %s and t.created_at < %s and (t.action_detail->>'blocked' = 'uncovered_question' or t.action = 'unknown_question'){acct_sql}
            order by t.created_at desc limit {LIMIT}""",
        [start, end, *acct_params],
    )
    found["human_silent"] = rows(
        f"""select c.id, c.username, c.state, a.name account, c.last_inbound_at at,
              (select t.text from outreach_outreachturn t where t.conversation_id=c.id and t.direction='in' order by t.created_at desc limit 1) text
            from outreach_outreachconversation c join outreach_outreachaccount a on a.id=c.account_id
            where c.state = 'human' and c.last_inbound_at is not null and c.last_inbound_at >= %s and c.last_inbound_at < %s
              and (c.last_outbound_at is null or c.last_outbound_at < c.last_inbound_at){acct_sql}
            order by c.last_inbound_at desc limit {LIMIT}""",
        [start, end, *acct_params],
    )
    found["correction"] = rows(
        f"""select * from (
              select c.id, c.username, c.state, a.name account, t.created_at at, t.text,
                lag(t.text) over (partition by t.conversation_id order by t.created_at) prev
              from outreach_outreachturn t join outreach_outreachconversation c on c.id=t.conversation_id join outreach_outreachaccount a on a.id=c.account_id
              where t.direction = 'in'{acct_sql}) x
            where at >= %s and at < %s and (text ~* %s or (length(trim(text)) > 3 and lower(trim(text)) = lower(trim(coalesce(prev, '')))))
            order by at desc limit {LIMIT}""",
        [*acct_params, start, end, CORRECTION],
    )
    found["seeker_photo"] = rows(
        f"""select c.id, c.username, c.state, a.name account, t.created_at at, t.text
            from outreach_outreachturn t join outreach_outreachconversation c on c.id=t.conversation_id join outreach_outreachaccount a on a.id=c.account_id
            join outreach_outreachmessage fm on fm.id = c.first_message_id
            where t.direction = 'in' and t.has_photo and fm.kind = any(%s) and t.created_at >= %s and t.created_at < %s{acct_sql}
            order by t.created_at desc limit {LIMIT}""",
        [list(SEEKER_KINDS), start, end, *acct_params],
    )
    for items in found.values():
        for item in items:
            item["label"] = people.account_label(item["account"])
            item["local"] = _local(item["at"])
            item["text"] = _clip(item.get("text") or "") or "(photo or empty)"
    return found


def _list_rows(scope: Scope, metric: str) -> list[dict]:
    where, params = scope.message_where(metric, with_filters=True)
    col = "m.created_at" if metric == "unsent" else METRICS[metric][1]
    found = rows(
        f"""select m.id, m.kind, m.city, m.status, m.error_code, m.recipient_username username, a.name account, m.conversation_id,
              {col} at, m.text,
              (select c.id from outreach_outreachconversation c where c.telegram_user_id = m.recipient_telegram_id) chat_id
            from outreach_outreachmessage m left join outreach_outreachaccount a on a.id = m.account_id
            where {where} order by {col} desc limit {LIMIT}""",
        params,
    )
    for item in found:
        item["label"] = people.account_label(item["account"] or "")
        item["local"] = _local(item["at"])
        item["text"] = _clip(item["text"])
        item["chat"] = item["conversation_id"] or item["chat_id"]
    return found


@staff_only
def agent(request):
    scope = Scope(request)
    w = scope.w
    metric = request.GET.get("list", "")
    if metric not in (*METRICS, "unsent"):
        metric = ""
    accounts = rows("select name, enabled, session_ok, paused_until, pause_reason, job_first_messages jf, job_replies jr, job_groups jg, first_daily_cap, fresh_hours, flood_hold_next_morning hold from outreach_outreachaccount order by name")
    for acct in accounts:
        acct["label"] = people.account_label(acct["name"])
        acct["link"] = _qs(request, account=acct["name"], list="", day="", kind="", city="", reason="", flag="")
        acct["on"] = acct["name"] == scope.account
        acct["jobs"] = " ".join(label for flag, label in ((acct["jf"], "first messages"), (acct["jr"], "replies"), (acct["jg"], "groups")) if flag) or "none"
    totals = {metric_key: value(f"select count(*) from outreach_outreachmessage m where {scope.message_where(metric_key, with_filters=False)[0]}", scope.message_where(metric_key, with_filters=False)[1]) for metric_key in METRICS}
    unsent_total = value(f"select count(*) from outreach_outreachmessage m where {scope.message_where('unsent', with_filters=False)[0]}", scope.message_where("unsent", with_filters=False)[1])
    tiles = [
        {"key": key, "label": METRICS[key][0], "n": totals[key], "link": _qs(request, list=key, day="", kind="", city="", reason=""), "rate": _pct(totals[key], totals["sent"]) if key != "sent" else ""}
        for key in METRICS
    ]
    d_list = w.day_list(7)
    per_day = _table(scope, f"to_char(({{col}} at time zone '{TORONTO}')::date, 'YYYY-MM-DD')", d_list)
    per_day.sort(key=lambda row: row["key"], reverse=True)
    per_kind = _table(scope, "m.kind")
    per_city = _table(scope, "coalesce(nullif(m.city, ''), '(none)')")
    for row in per_city:
        row["city_key"] = "" if row["key"] == "(none)" else row["key"]
    for row in per_day:
        row["links"] = {key: _qs(request, list=key, day=row["key"], kind="", city="", reason="", flag="") for key in METRICS}
    for row in per_kind:
        row["links"] = {key: _qs(request, list=key, day="", kind=row["key"], city="", reason="", flag="") for key in METRICS}
    for row in per_city:
        row["links"] = {key: _qs(request, list=key, day="", kind="", city=row["city_key"] or "", reason="", flag="") for key in METRICS}
    reasons_where, reasons_params = scope.message_where("unsent", with_filters=False)
    reasons = rows(f"select {UNSENT_REASON} reason, count(*) n from outreach_outreachmessage m where {reasons_where} group by 1 order by 2 desc", reasons_params)
    event_sql, event_params = "e.created_at >= %s and e.created_at < %s", w.sql_bounds()
    if scope.account_id is not None:
        event_sql += " and e.account_id = %s"
        event_params.append(scope.account_id)
    for row in reasons:
        row["link"] = _qs(request, list="unsent", day="", kind="", city="", reason=row["reason"], flag="")
    events = rows(
        f"select e.created_at at, a.name account, e.code, e.actor, e.detail from outreach_outreachaccountevent e join outreach_outreachaccount a on a.id=e.account_id where {event_sql} order by e.created_at desc limit 60",
        event_params,
    )
    for event in events:
        event["label"] = people.account_label(event["account"])
        event["local"] = _local(event["at"])
        event["detail"] = _clip(event["detail"], 300)
    flags = _flags(scope)
    flag = request.GET.get("flag", "")
    flag = flag if flag in FLAGS else ""
    flag_tiles = [{"key": key, "label": FLAGS[key], "n": len(flags[key]), "link": _qs(request, flag=key, list="")} for key in FLAGS]
    listing = _list_rows(scope, metric) if metric else []
    heading = ""
    if metric:
        heading = (METRICS[metric][0] if metric in METRICS else "Not sent") + "".join(f" · {part}" for part in (scope.day, scope.kind, scope.city, scope.reason) if part)
    return _render(
        request,
        "outreach_agent.html",
        "outreach",
        "Outreach · agent",
        accounts=accounts,
        scope=scope,
        account_label=people.account_label(scope.account) if scope.account else "All accounts",
        tiles=tiles,
        unsent_total=unsent_total,
        unsent_link=_qs(request, list="unsent", day="", kind="", city="", reason=""),
        per_day=per_day,
        per_kind=per_kind,
        per_city=per_city,
        reasons=reasons,
        events=events,
        flag_tiles=flag_tiles,
        flag=flag,
        flag_rows=flags.get(flag, []),
        flag_label=FLAGS.get(flag, ""),
        metric=metric,
        listing=listing,
        heading=heading,
        capped=len(listing) >= LIMIT,
        limit=LIMIT,
        qs_account=scope.account,
        range_param_value=w.key,
    )


@staff_only
def chat(request, conversation_id: int):
    conversation = rows(
        "select c.id, c.username, c.telegram_user_id tg, c.state, c.created_at, c.last_inbound_at, c.last_outbound_at, a.name account from outreach_outreachconversation c join outreach_outreachaccount a on a.id=c.account_id where c.id = %s",
        [conversation_id],
    )
    if not conversation:
        raise Http404
    conversation = conversation[0]
    turns = rows(
        "select t.created_at at, t.direction, t.text, t.has_photo, t.status, t.action, t.action_detail from outreach_outreachturn t where t.conversation_id = %s order by t.created_at, t.id",
        [conversation_id],
    )
    first = rows(
        "select m.sent_at at, m.kind, m.text from outreach_outreachmessage m where m.recipient_telegram_id = %s and m.status = 'SENT' and m.sent_at is not null order by m.sent_at",
        [conversation["tg"]],
    )
    events = [{"at": row["at"], "direction": "first", "text": row["text"], "action": row["kind"], "detail": "", "has_photo": False, "status": "sent"} for row in first]
    for turn in turns:
        detail = _json(turn["action_detail"]) or {}
        turn["detail"] = ", ".join(f"{key}: {detail[key]}" for key in ("intent", "u", "blocked", "seeker_photo", "retried", "error") if key in detail)
        events.append(turn)
    events.sort(key=lambda row: _dt(row["at"]))
    for event in events:
        event["text"] = mask(event["text"] or "") or ("(photo)" if event["has_photo"] else "")
        event["local"] = _local(event["at"])
    conversation["label"] = people.account_label(conversation["account"])
    conversation["last_in"] = _local(conversation["last_inbound_at"])
    conversation["last_out"] = _local(conversation["last_outbound_at"])
    return _render(request, "outreach_chat.html", "outreach", f"Chat #{conversation_id}", conversation=conversation, events=events)
