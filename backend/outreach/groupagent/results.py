"""What a finished task means. The worker reports facts from Telegram; every decision is made here.

`apply(action, ok, data)` is the one door. `data` keys by kind:
  search  found: [{username, tg_id, title, members, about, megagroup, msgs_24h, via, city, member, joined_at}]
  read    title, about, members, megagroup, msgs_24h, rules_text, sample [texts], member, joined_at,
          admins [{username, user_id, creator}], links [usernames]
  join    nothing but ok; error `flood` / `request_sent` / `banned` / `private`
  scan    messages [{id, user_id, text, age_hours, ours}]
  reply / post   message_id; error `slow_mode:<seconds>` / `cannot_write` / `banned` / `muted` / `flood`
  check   alive (bool); error `banned` / `not_member` or anything else (try again later)
  ask_admin      ok; error `privacy` / `flood`
  admin_check    answer (text or "")
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from django.db.models import Q

from home.deeplink import build as build_start
from home.models import HomeChannel, HomeEntry, HomeFeedPost
from outreach.groupagent import classify, decide, feedback, joins, judge, limits, rules, sources, writer
from outreach.models import (
    GroupActionKind,
    GroupActionStatus,
    GroupState,
    OutreachAccount,
    OutreachGroup,
    OutreachGroupAction,
    OutreachSettings,
)

QUESTION = re.compile(r"(؟|\?|کسی\b|کجا|چطور|چجوری|راهنمایی|پیشنهاد|می‌?دونید|میدونید|معرفی کنید)")
ASKING_HOME = re.compile(r"(خونه|خانه|اجاره|اتاق|آپارتمان|سابلت|رهن|محله|اسکان|جا برای|housing|apartment|room|sublet|rent)", re.I)
QUESTION_MAX_AGE_HOURS = 48
MAX_FAILED_POSTS = 3
CHECK_RETRY = timedelta(hours=1)
REREAD = decide.REREAD


def apply(action: OutreachGroupAction, ok: bool, data: dict | None = None, now: datetime | None = None) -> str:
    """Apply one result. Returns a short word for the log. A task that is not claimed is ignored: the answer came twice."""
    now = now or limits.now()
    data = data if isinstance(data, dict) else {}
    if action.status != GroupActionStatus.CLAIMED:
        return "ignored"
    group, error = action.group, str(data.get("error") or "")[:200]
    if not ok and error.startswith("flood"):
        if action.kind in joins.PAUSE_KINDS:  # reading, searching and joining: only this account waits, the exact time plus a margin
            return joins.flood_done(action, error, now)
        decide.account_limited(group, action, error, now)
        return "account_limited"
    handler = HANDLERS.get(action.kind)
    if handler is None and action.kind.startswith("scout_"):
        from outreach.scout import results as scout_results

        handler = scout_results.HANDLERS.get(action.kind)
    if handler is None:
        return "ignored"
    return handler(action, group, ok, data, error, now)


def _done(action: OutreachGroupAction, now: datetime, *, ok: bool = True, error: str = "") -> None:
    action.status = GroupActionStatus.DONE if ok else GroupActionStatus.FAILED
    action.done_at = now
    action.error = error[:200]
    action.save(update_fields=["status", "done_at", "error"])


def _failures(group: OutreachGroup, kind: str) -> int:
    return OutreachGroupAction.objects.filter(group=group, kind=kind, status=GroupActionStatus.FAILED).count()


def _to_source_lane(group: OutreachGroup, *, housing: bool) -> None:
    """A housing group is no place to promote in, but it may be a listing source: hand it to the source scout instead of forgetting it.
    Never lets the scout break the group lane."""
    if not housing:
        return
    try:
        from outreach.scout import find

        find.handoff(username=group.username, title=group.title, about=group.about, members=group.members, city=group.city, reason="housing group dropped by the group agent")
    except Exception:  # noqa: BLE001 - the group lane goes on whatever happens here
        pass


# ---- search and read ---------------------------------------------------------------------------------------------


def _remember(item: dict, *, via: str, account: OutreachAccount, found_by: str = "search") -> OutreachGroup | None:
    username = str(item.get("username") or "").strip().lstrip("@").lower()[:64]
    tg_id = item.get("tg_id") if isinstance(item.get("tg_id"), int) else None
    if not username and tg_id is None:
        return None
    known = OutreachGroup.objects.filter(Q(username=username) if username else Q(pk__in=[]))
    if tg_id is not None:
        known = known | OutreachGroup.objects.filter(tg_id=tg_id)
    if known.exists():
        return None
    group = OutreachGroup.objects.create(
        username=username,
        tg_id=tg_id,
        title=str(item.get("title") or "")[:200],
        city=str(item.get("city") or "")[:64],
        members=int(item.get("members") or 0),
        about=str(item.get("about") or "")[:3000],
        found_via=via[:80],
        found_by=found_by[:24],
        account=account if item.get("member") else None,
    )
    decide.move(group, GroupState.FOUND, f"found by {via[:60]}", now=None)
    return group


def search_done(action: OutreachGroupAction, group, ok: bool, data: dict, error: str, now: datetime) -> str:
    if not ok:
        _done(action, now, ok=False, error=error or "search_failed")
        return "failed"
    new = skipped = 0
    for item in data.get("found") or []:
        if not isinstance(item, dict):
            continue
        found = _remember(item, via=str(item.get("via") or "search"), account=action.account, found_by=str(item.get("found_by") or "keywords"))
        if found is None:
            continue
        new += 1
        reason = rules.prefilter(
            found.title,
            found.about,
            members=found.members,
            msgs_24h=item.get("msgs_24h") if isinstance(item.get("msgs_24h"), int) else None,
            megagroup=bool(item.get("megagroup", True)),
        )
        if reason:
            decide.drop(found, reason, seen=f"{found.title} / {found.members} members", now=now)
            _to_source_lane(found, housing=bool(rules.HOUSING.search(found.title)) or len(rules.HOUSING.findall(found.about)) >= 3)
            skipped += 1
    _done(action, now)
    decide.health("groups_search", f"search by {action.account.name}: {new} new groups, {skipped} skipped on sight")
    return f"found_{new}"


def _admin_of(admins: list) -> tuple[str, int | None]:
    """The admin to ask: the creator first, then any admin with a public name."""
    people = [item for item in admins if isinstance(item, dict) and (item.get("username") or item.get("user_id"))]
    people.sort(key=lambda item: (not item.get("creator"), not item.get("username")))
    if not people:
        return "", None
    first = people[0]
    return str(first.get("username") or "")[:64], first.get("user_id") if isinstance(first.get("user_id"), int) else None


def read_done(action: OutreachGroupAction, group: OutreachGroup, ok: bool, data: dict, error: str, now: datetime) -> str:
    if group is None:
        _done(action, now, ok=False, error="no_group")
        return "ignored"
    group.read_at = now
    group.save(update_fields=["read_at"])
    if not ok:
        _done(action, now, ok=False, error=error or "read_failed")
        if error in {"private", "not_found", "banned"}:
            decide.drop(group, f"we cannot read this group ({error})", seen=error, now=now)
            return "dropped"
        if _failures(group, GroupActionKind.READ) >= limits.MAX_READ_TRIES and group.state == GroupState.FOUND:
            decide.drop(group, f"could not read the group after {limits.MAX_READ_TRIES} tries ({error or 'error'})", now=now)
            return "dropped"
        return "failed"
    group.title = str(data.get("title") or group.title)[:200]
    group.members = int(data.get("members") or group.members or 0)
    group.about = str(data.get("rules_text") or data.get("about") or group.about)[:3000]
    if isinstance(data.get("tg_id"), int) and not OutreachGroup.objects.filter(tg_id=data["tg_id"]).exclude(pk=group.pk).exists():
        group.tg_id = data["tg_id"]
    group.admin_username, group.admin_user_id = _admin_of(data.get("admins") or [])
    group.save(update_fields=["title", "members", "about", "tg_id", "admin_username", "admin_user_id"])
    sample = [str(item)[:400] for item in (data.get("sample") or [])][:judge.MAX_MESSAGES]
    sources.snowball(group, data, action.account)
    _done(action, now)
    msgs = data.get("msgs_24h") if isinstance(data.get("msgs_24h"), int) else None
    skip = rules.prefilter(group.title, group.about, members=group.members, msgs_24h=msgs, megagroup=bool(data.get("megagroup", True)))
    if action.text == REREAD:
        verdict = None if skip else rules.read_verdict(group, group.about, sample[:12])
        forbid = bool(skip or rules.NO_ADS.search(group.about) or (verdict and rules.verdict_skip(verdict)))
        why = skip or (verdict and rules.verdict_skip(verdict)) or "rules read again"
        step = decide.reread_done(group, rules_forbid=forbid, admin_known=bool(group.admin_username or group.admin_user_id), reason=why, now=now)
        if step == "ask_admin":
            _ask_admin(group, action.account, now)
        return step
    if skip:
        decide.drop(group, skip, seen=f"{group.title}; {group.members} members", now=now)
        _to_source_lane(group, housing=bool(rules.HOUSING.search(group.title)) or len(rules.HOUSING.findall(group.about)) >= 3)
        judge.schedule_recheck(group, dropped=True, now=now)
        return "dropped"
    result = judge.judge(group, {**data, "sample": sample}, msgs_24h=msgs, now=now)
    if result is None:
        return "waiting"  # the model was down: never join a group nobody judged
    group.verdict = f"{result['topic']} / iranian {result['iranian']} / {result['can_post']}: {result['reason']}"[:1000]
    group.save(update_fields=["verdict"])
    why = judge.gate(result)
    kept = judge.record_of(result, why)
    if why:
        decide.drop(group, why, seen=group.verdict, now=now, judge=kept)
        _to_source_lane(group, housing=bool(rules.HOUSING.search(group.title)) or len(rules.HOUSING.findall(group.about)) >= 3)
        judge.schedule_recheck(group, dropped=True, now=now)
        return "dropped"
    judge.schedule_recheck(group, dropped=False, now=now)
    if data.get("member"):
        group.account = action.account
        group.joined_at = _when(data.get("joined_at"), now)
        group.save(update_fields=["account", "joined_at"])
        decide.move(group, GroupState.JOINED, f"{action.account.name} is already a member; score {group.score}", seen=group.verdict, now=now, judge=kept)
        return "joined"
    decide.move(group, GroupState.CHECKING, f"judged: iranian {result['iranian']}, score {group.score}, {result['can_post']}, {result['topic']}", seen=group.verdict, now=now, judge=kept)
    return "checking"


def _when(value, now: datetime) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=now.tzinfo)
    except (TypeError, ValueError):
        return now


# ---- join --------------------------------------------------------------------------------------------------------


def join_done(action, group, ok, data, error, now) -> str:
    if group is None:
        _done(action, now, ok=False, error="no_group")
        return "ignored"
    if ok:
        _done(action, now)
        group.account = action.account
        group.joined_at = now
        group.save(update_fields=["account", "joined_at"])
        joins.joined(action.account, now)
        decide.move(group, GroupState.JOINED, f"joined with {action.account.name}; first post after 7 days", now=now)
        return "joined"
    _done(action, now, ok=False, error=error or "join_failed")
    if error in {"request_sent", "banned", "private", "full"}:
        reasons = {"request_sent": "needs an admin's approval to join", "banned": "we are banned from it", "private": "it is private", "full": "it is full"}
        decide.drop(group, f"cannot join: {reasons[error]}", seen=error, now=now)
        return "dropped"
    if _failures(group, GroupActionKind.JOIN) >= 2:
        decide.drop(group, f"could not join twice ({error or 'error'})", now=now)
        return "dropped"
    return "failed"


# ---- scan: reply to a real question, or share one home ------------------------------------------------------------


def _questions(group: OutreachGroup, messages: list) -> list[dict]:
    answered = set(OutreachGroupAction.objects.filter(kind=GroupActionKind.REPLY).exclude(target_user_id=None).values_list("target_user_id", flat=True))
    found = []
    for item in messages:
        if not isinstance(item, dict) or item.get("ours") or not isinstance(item.get("user_id"), int) or not isinstance(item.get("id"), int):
            continue
        text = str(item.get("text") or "")
        age = item.get("age_hours")
        if item["user_id"] in answered or not (20 <= len(text) <= 700) or (isinstance(age, (int, float)) and age > QUESTION_MAX_AGE_HOURS):
            continue
        if QUESTION.search(text) and ASKING_HOME.search(text):
            found.append(item)
    found.sort(key=lambda item: item.get("age_hours") or 0)
    return found


def _city_post(group: OutreachGroup) -> HomeFeedPost | None:
    """One home post already sent to our channel of this city, with text and a listing: the thing worth sharing."""
    channels = HomeChannel.objects.filter(city__iexact=group.city).values_list("pk", flat=True)
    return HomeFeedPost.objects.filter(channel_id__in=list(channels), status="sent", kind="single").exclude(listing_ids=[]).order_by("-sent_at").first()


def _make_text(group: OutreachGroup, action: OutreachGroupAction, source: str, mode: str, listing: int | None) -> bool:
    """Write the text and the link for this action. False (nothing sent) when the model could not write it properly."""
    body = writer.write(group, mode=mode, source=source, variant=group.variant)
    if not body:
        return False
    country = (HomeChannel.objects.filter(city__iexact=group.city).values_list("country", flat=True).first() or "ca").lower()
    param = build_start(country, group.city, listing=listing, source=f"g{group.id}p{action.id}")
    from home.content.text import link

    if feedback.allows_links(group):
        action.text = f"{body}\n{link(param)}"
        action.start_param = param
    else:  # this group deleted a link before: a plain text answer or post
        action.text = body
    action.save(update_fields=["text", "start_param"])
    return True


def scan_done(action, group, ok, data, error, now) -> str:
    if group is None:
        _done(action, now, ok=False, error="no_group")
        return "ignored"
    if not ok:
        _done(action, now, ok=False, error=error or "scan_failed")
        if error in {"banned", "not_member"}:
            decide.drop(group, f"we cannot read or write here ({error})", seen=error, now=now)
            return "dropped"
        return "failed"
    _done(action, now)
    account = action.account
    if limits.group_block(group, now) or limits.settings_block(now) or limits.restart_block(now):
        return "blocked"
    feedback.answer(group, account, data.get("mentions") or [], now=now, from_post=False)
    for question in _questions(group, data.get("messages") or []):
        if limits.action_block(account, GroupActionKind.REPLY, now):
            break
        reply = OutreachGroupAction.objects.create(
            group=group, account=account, kind=GroupActionKind.REPLY, post_kind="reply", target_user_id=question["user_id"], reply_to_id=question["id"], due_at=now
        )
        if _make_text(group, reply, str(question["text"]), "reply", None):
            return "reply"
        reply.delete()
        break  # the model is down or wrote nothing usable: no share either, try at the next scan
    else:
        post = None if (group.can_post == "reply_only" or group.topic in writer.REPLY_ONLY_TOPICS) else _city_post(group)
        if post is not None and not limits.action_block(account, GroupActionKind.POST, now):
            texts = post.texts or {}
            source = str(texts.get(str(post.shown_version)) or texts.get("1") or "")
            listing = next(iter(post.listing_ids or []), None)
            share = OutreachGroupAction.objects.create(group=group, account=account, kind=GroupActionKind.POST, post_kind="share", due_at=now)
            if source and _make_text(group, share, source, "share", listing if isinstance(listing, int) else None):
                return "share"
            share.delete()
    return "nothing_to_say"


# ---- reply and post ---------------------------------------------------------------------------------------------


def post_result(action, group, ok, data, error, now) -> str:
    if group is None:
        _done(action, now, ok=False, error="no_group")
        return "ignored"
    if ok:
        mid = data.get("message_id")
        decide.post_done(group, action, mid if isinstance(mid, int) else None, now)
        return "sent"
    if error.startswith("slow_mode"):
        seconds = int(re.sub(r"\D", "", error) or 0)
        decide.slow_mode(action, seconds, now)
        return "waiting"
    if error in {"cannot_write", "banned", "muted"}:
        decide.cannot_post(group, action, error, now)
        return "dropped"
    _done(action, now, ok=False, error=error or "post_failed")
    if _failures(group, action.kind) >= MAX_FAILED_POSTS:
        decide.drop(group, f"{MAX_FAILED_POSTS} posts failed here ({error or 'error'})", now=now)
        return "dropped"
    return "failed"


# ---- survival checks ----------------------------------------------------------------------------------------------


def check_result(action, group, ok, data, error, now) -> str:
    post = action.parent
    if group is None or post is None:
        _done(action, now, ok=False, error="no_post")
        return "ignored"
    if not ok:
        if error in {"banned", "not_member"}:
            _done(action, now, ok=False, error=error)
            decide.drop(group, f"we cannot see our post any more ({error}); treated as a removal", seen=error, now=now)
            return "dropped"
        action.status = GroupActionStatus.PENDING
        action.claimed_at = None
        action.due_at = now + CHECK_RETRY
        action.error = error[:200]
        action.save(update_fields=["status", "claimed_at", "due_at", "error"])
        return "retry"
    opens = HomeEntry.objects.filter(start_param=post.start_param).count() if post.start_param else 0
    outcome = decide.check_done(action, alive=bool(data.get("alive")), opens=opens, now=now)
    if data.get("alive") and data.get("replies") and not limits.group_block(group, now) and not limits.settings_block(now):
        feedback.answer(group, post.account, data["replies"], now=now, from_post=True)
    return outcome


# ---- the admin ----------------------------------------------------------------------------------------------------

ASK_TEXT = (
    "سلام، من از تیم چمدونِ خانه‌ام؛ یک فید رایگان آگهی خانه برای فارسی‌زبان‌ها در {city}. "
    "چند وقت پیش یک پیام درباره‌ی آن در گروه «{title}» گذاشتیم و حذف شد. "
    "اگر قانون گروه اجازه می‌دهد، دوست داریم هفته‌ای حداکثر یک پیام مرتبط با خانه آنجا بگذاریم. "
    "اگر نه، دیگر چیزی نمی‌نویسیم. نظر شما چیست؟"
)


def _ask_admin(group: OutreachGroup, account: OutreachAccount, now: datetime) -> OutreachGroupAction:
    text = ASK_TEXT.format(city=group.city or "شهر شما", title=group.title or group.username)
    return OutreachGroupAction.objects.create(group=group, account=account, kind=GroupActionKind.ASK_ADMIN, text=text, due_at=now)


def ask_done(action, group, ok, data, error, now) -> str:
    if group is None:
        _done(action, now, ok=False, error="no_group")
        return "ignored"
    if ok:
        decide.asked(group, action, now)
        return "asked"
    _done(action, now, ok=False, error=error or "ask_failed")
    decide.drop(group, f"our post was deleted and the admin cannot be reached ({error or 'error'})", seen=error, now=now)
    return "dropped"


def admin_check_done(action, group, ok, data, error, now) -> str:
    if group is None:
        _done(action, now, ok=False, error="no_group")
        return "ignored"
    if not ok:
        _done(action, now, ok=False, error=error or "admin_check_failed")
        return "failed"
    _done(action, now)
    answer = str(data.get("answer") or "").strip()
    if not answer:
        return decide.admin_answered(group, "unclear", "", "no answer yet", now)
    asked = OutreachGroupAction.objects.filter(group=group, kind=GroupActionKind.ASK_ADMIN).order_by("-created_at").values_list("text", flat=True).first() or ""
    verdict = classify.admin_answer(answer, asked)
    return decide.admin_answered(group, verdict["decision"], verdict["conditions"], answer[:600], now)


# ---- sources and housekeeping ---------------------------------------------------------------------------------------


def _found_done(found_by: str):
    def handler(action, group, ok, data, error, now) -> str:
        if not ok:
            _done(action, now, ok=False, error=error or f"{found_by}_failed")
            return "failed"
        new = 0
        for item in data.get("found") or []:
            if isinstance(item, dict) and _remember(item, via=found_by, account=action.account, found_by=found_by):
                new += 1
        if found_by == "web":
            for name, city in sources.web_names(data.get("pages") or []):
                if sources.remember(name, city=city, via="web page", found_by="web", account=action.account):
                    new += 1
        _done(action, now)
        decide.health(f"groups_{found_by}", f"{found_by} by {action.account.name}: {new} new groups")
        return f"found_{new}"

    return handler


def leave_done(action, group, ok, data, error, now) -> str:
    _done(action, now, ok=ok, error=error)
    if ok and group is not None:
        decide.note(group, "we left this group to keep room under Telegram's 500-chat ceiling")
    return "left" if ok else "failed"


def react_done(action, group, ok, data, error, now) -> str:
    _done(action, now, ok=ok, error=error)
    return "reacted" if ok else "failed"


HANDLERS = {
    GroupActionKind.LEAVE: leave_done,
    GroupActionKind.REACT: react_done,
    GroupActionKind.RECOMMEND: _found_done("recommend"),
    GroupActionKind.RESEARCH: _found_done("web"),
    GroupActionKind.ADDLIST: _found_done("addlist"),
    GroupActionKind.SEARCH: search_done,
    GroupActionKind.READ: read_done,
    GroupActionKind.JOIN: join_done,
    GroupActionKind.SCAN: scan_done,
    GroupActionKind.REPLY: post_result,
    GroupActionKind.POST: post_result,
    GroupActionKind.CHECK: check_result,
    GroupActionKind.ASK_ADMIN: ask_done,
    GroupActionKind.ADMIN_CHECK: admin_check_done,
}
