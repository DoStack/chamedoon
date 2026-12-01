# Forwards into outside groups, and our copy of Telegram channel data

Plan: hub `projects/chamedoon/exec/FORWARD-ATTRIBUTION-PROPOSAL-2026-12-01.md`. Code: `backend/adminyar/forwards.py`,
`adminyar/management/commands/tg_archive.py`, adminyar button «📌 فوروارد در گروه», owner command `/groups`.

## Flow (one message in the group: the forward itself)
1. Admin presses «📌 فوروارد در گروه» in @Chamedoon_adminyar_bot and picks or adds a group (`TargetGroup`, with its city channel).
2. Admin forwards a post of that channel into the group, with nothing written next to it (Mohammad 2026-12-01: one message only).
3. Admin pastes the forwarded message's link into the bot → `ForwardLog`. If the same channel was forwarded elsewhere in the
   last 6 h, the card asks to wait or pick another city (otherwise the two estimates mix).
4. `tg_archive` reads the forward (still there? which post?) and the post's views, then at 24 h and 48 h, and sends the admin a 24 h note.

## What is exact and what is not
- Exact: number of forwards per group; whether each forward is still there.
- Estimate: views gained = the channel post's views 24 h after minus at the forward (the copy in a group shows the post's own counter).
- Estimate: joins (admin log, not through an invite link), housing-bot starts and Mini App opens from that channel's city in the
  24 h after the forward, minus the channel's average 24 h without forwards (last 14 days), split among forwards of that channel
  whose windows overlap.
- Control total, not per group: Telegram's `views_by_source` / `new_followers_by_source` ("Groups") in `ChannelDayStats`.
- Not measurable: who saw a post, and which group a given person came from.

## tg_archive (our copy; Telegram keeps the admin log only 48 h)
Read-only with the market reader account (`MARKET_TG_SESSION`, an admin of our channels). Full run per channel: admin log since the
last stored event (`ChannelAdminEvent`), views of the last 7 days of posts when they changed (`PostViewSnapshot`), and once a day
the statistics graphs (`ChannelDayStats`). `--forwards-only`: just the due forwards. Stops at the first FloodWait.

Host crontab on bigde-vps (away from the :00/:30 housing tick that uses the same session):

    17 */3 * * * flock -n /tmp/tg_archive.lock docker exec chamedoon-web python manage.py tg_archive >> /var/log/tg-archive.log 2>&1
    47 * * * * flock -n /tmp/tg_archive.lock docker exec chamedoon-web python manage.py tg_archive --forwards-only >> /var/log/tg-archive.log 2>&1

Dry run: `docker exec chamedoon-web python manage.py tg_archive --dry`.
