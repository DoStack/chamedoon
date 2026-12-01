# Forwards into outside groups, and our copy of Telegram channel data

Plan: hub `projects/chamedoon/exec/FORWARD-ATTRIBUTION-PROPOSAL-2026-12-01.md`. Code: `backend/adminyar/forwards.py`,
`adminyar/management/commands/tg_archive.py`, adminyar button «📌 فوروارد در گروه», owner command `/groups`.

## Flow
1. Admin presses «📌 فوروارد در گروه» in @Chamedoon_adminyar_bot and picks or adds a group (`TargetGroup`, code = city + number, e.g. `hamburg3`).
   A new group gets a channel invite link named `g:<code>` from the housing bot (`createChatInviteLink`).
2. The bot gives one line with the short link `chamedoon.info/<code>`. The admin forwards a channel post into the group (a real forward, so
   Telegram's view counter keeps counting on our post) and adds that line.
3. The admin pastes the forwarded message's link back into the bot → `ForwardLog`.
4. `chamedoon.info/<code>` → `LinkClick` (no IP stored; bot previews flagged) → 302 to the `g:<code>` invite link (or the public channel).
5. A join through `g:<code>` arrives as a housing-bot `chat_member` update → `AdminTouch(via=join, group=...)`, credited to the admin of
   the last forward in that group.
6. `tg_archive` reads each due forward (still there? which post? views) and sends the admin a 24 h note.

## What is exact and what is not
- Exact: clicks on the short link, channel joins through it, and later housing-bot starts of those people; whether the forward is still there.
- Estimate: views per forward = the channel post's views 24 h after minus before (the copy in a group shows the post's own counter).
  Two groups getting the same post the same day cannot be told apart.
- Not per group: Telegram's `views_by_source` / `new_followers_by_source` ("Groups") — kept daily in `ChannelDayStats` as the control total.
- Not measurable: who saw a post; joins from tapping "Forwarded from"; taps on the post's own buttons inside a group.

## tg_archive (our copy; Telegram keeps the admin log only 48 h)
Read-only with the market reader account (`MARKET_TG_SESSION`, an admin of our channels). Per channel per run: admin log since the last
stored event (`ChannelAdminEvent`), views of the last 7 days of posts when they changed (`PostViewSnapshot`), and once a day the
statistics graphs (`ChannelDayStats`). Stops at the first FloodWait.

Host crontab on bigde-vps (every 3 hours, away from the :00/:30 housing tick that uses the same session):

    17 */3 * * * flock -n /tmp/tg_archive.lock docker exec chamedoon-web python manage.py tg_archive >> /var/log/tg-archive.log 2>&1

Dry run: `docker exec chamedoon-web python manage.py tg_archive --dry`.

## Settings
- `SHORT_LINK_HOST` (default `chamedoon.info`): host shown in the line. `/<city><n>` is routed by Django (`config/urls.py`), which
  `chamedoon.info` already reaches through NPM (`/` stays on chamedoon-web).
