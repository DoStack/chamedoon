# Pulse: read-only analytics at /admin/pulse/

## What it is
Multi-page analytics for the admins: Overview, Acquisition (per channel), Users and one page per user, Flows,
Engagement, Bot audience, Courier, Website, Outreach, Promo & admins (forwards into outside groups, per admin, channel post views and Telegram sources), Crawler & AI, Posts and one page per post, AI doubts, Listings & cities, Health. Every chart has a hover
tooltip and most numbers open the rows behind them. Footers name the table or event behind each number.

## Where it runs
- Process: Django app `backend/pulse` with its own settings (`pulse.settings`) and WSGI (`pulse.wsgi`), under gunicorn
  on the Chamedoon VM (Proxmox VM 101 on the mini PC), unit `chamedoon-pulse`, `127.0.0.1:8100`.
- Public path: Cloudflare Tunnel `chamedoon-pulse.bigde.li` → `http://127.0.0.1:8100` (only `/admin/pulse/*` is routed). The main backend only forwards
  `/admin/pulse/*` there (`config/pulse_proxy.py`; Vercel ignores vercel.json rewrites for Django), so the admin opens it at
  `https://chamed0on.vercel.app/admin/pulse/`.
- On Vercel only the pass-through runs (no queries, no rendering); on bigde-vps only the Postgres it reads.

## Access
Same login as the admin panel. The browser sends the admin `sessionid` cookie with `/admin/pulse/`; Pulse reads that
session from `django_session` with the production `SECRET_KEY` and lets in active staff users only. Anyone else is
sent to `/admin/login/`. User management stays in the admin panel.

## Read-only by construction
- Postgres role `pulse_ro`: `default_transaction_read_only = on`, `statement_timeout = 20s`, `CONNECTION LIMIT 5`,
  SELECT on public tables except `courier_couriersettings` and `home_homesettings` (secrets). It reads `auth_user` and
  `django_session` only to check the login.
- Each query also runs in `SET TRANSACTION READ ONLY` (transaction level; safe on PgBouncer transaction pooling).
- Sessions are never written (no login happens here; `SESSION_SAVE_EVERY_REQUEST = False`).
- Connects over WireGuard to PgBouncer `10.88.0.1:6432`, `sslmode=require`.

## Freshness
DB numbers are live on every load; pages without inputs reload every 60 s. PostHog (HogQL query API) is cached
5 minutes, Telegram member counts 1 hour, the users list with attribution 2 minutes.

## Secrets (VM only, root 600)
`/etc/chamedoon-pulse/db.env` (`PULSE_DB_URL`), `app.env` (`DJANGO_SECRET_KEY`, `HOME_BOT_TOKEN`, `HOME_BOT_USERNAME`),
`posthog.env` (`POSTHOG_PERSONAL_KEY`, `POSTHOG_PROJECT_ID`, `POSTHOG_API_HOST`). Optional: `PULSE_TEAM_USERNAMES`
(default `Mbigdeli,mohammadisaeedir`), left out of acquisition and active counts.

## Deploy or update
```
git archive --format=tar.gz -o pulse-src.tar.gz HEAD
# copy to the VM as /tmp/pulse-src.tar.gz, then as root:
bash /opt/chamedoon-pulse/app/deploy/pulse/deploy.sh   # first time: extract the tarball and run deploy/pulse/deploy.sh from it
```

## Engagement and Bot audience (Pulse v2, 2026-12-10)
- **Engagement** `/admin/pulse/engagement/`: new users per day (bars, follows the range selector, default 30 days;
  `users_user.created_at` per Toronto day, `from_market=false` and `is_team=false`, with a range total), DAU / WAU / MAU for all, housing and courier (PostHog `properties.side`, which
  the bots and the Mini App set on every event), stickiness DAU/MAU, a 30-day trend per side, sessions from posthog-js
  `$session_id` (per day, median length, events per session), weekly retention cohorts (week of the first active event,
  weeks 0..6), and click-through: feed → listing → contact tap → contact got (PostHog people), alert sent → app open within
  24 h (`home_homealertsent` → `home_homeentry`), channel post views → app opens from a `ch*` link.
- **Bot audience** `/admin/pulse/audience/`: per bot, people who started it, opened its Mini App (`home_homeentry` or
  `courier_courierentry`), bot-only, app-only, and whether we can message them: blocked = `users_botmembership` says
  so (`my_chat_member` updates since 2026-12-10, plus a backfill from blocked housing alerts); reachable = membership is
  `member` or, for housing, the last alert went out; unknown = the rest. Source split = first `/start` per person. Lists of
  bot-only people and lapsed people (an app open before, nothing in 14 days), each row opens the user page.
- Everywhere: team (`is_team`, PULSE_TEAM_USERNAMES) and shadow users (`telegram_user_id >= 9e12`) are left out
  (`pulse.people.team_sql`, `posthog.team_filter`).

## Courier (Pulse v2, 2026-12-10)

`/admin/pulse/courier/` covers the courier side on its own:

- **KPIs:** courier DAU/WAU/MAU (PostHog, `side = courier`), people who opened the courier app in 1/7/30 days (`courier_courierentry`), requests in the window split real vs imported (and packages vs trips), route alerts sent, active alerts, and alert owners who blocked the bot.
- **Funnel:** started the courier bot → opened the app → posted a package / posted a trip (real requests only) → matches made → got a contact (`courier_couriercontactreveal`) → asked for an intro → rated a match. Each step counts people in the window on its own, not the same people moving on.
- **Requests per day** (real vs imported, 14 days) and **top routes** (origin → destination, 15).
- **Courier people:** anyone with a courier bot start, a courier app open or a real request, newest activity first, with their real request count, contacts got and courier bot status. Each row opens the user page.

Team and shadow users are left out everywhere except imported requests, which belong to the import account by design.

## Website (Pulse v2, 2026-12-10)

`/admin/pulse/web/`. Public site traffic from PostHog (events with `site = 'public'`, sent by
`site/src/components/Analytics.astro`): visitors (one anonymous id per browser tab), pageviews per day, top pages,
`cta_click` by target and label, `outbound_telegram` by handle and `start=`. Conversions come from the DB: people whose
bot start (`users_botstart.source`) or app open (`home_homeentry` / `courier_courierentry`) carried `site` or
`site-<page>`, team and shadow users left out. "Never reached" is 100% minus conversions over visitors; the site id is
anonymous, so it is a ratio, not a per-person match.

## User page (Pulse v2)

The user page timeline joins both sides: PostHog events (tagged with `side`), bot starts with their source, blocks and
unblocks (`users_botmembership`), housing and courier app opens, housing alerts sent or blocked, courier requests (real
and imported), courier contacts and intros. The header shows each bot's status (member, blocked, or only started) and
the sides the person used; the Sessions count is the distinct PostHog `$session_id` values in the last 300 events.

## Attribution rule (Acquisition, Users)
First match wins: outreach (`member_at` set) → PostHog first touch (post link, landing, direct, with city) → bot only
(city picked in the bot, else a gate-verified channel) → unknown. Telegram does not tell us who joined a channel
through which link, so this is inferred.

## Login across the two sites (PULSE_PROXY_SECRET)
Vercel and the VM do not share `SECRET_KEY` (Vercel's is write-only), so the VM cannot read the admin `sessionid`
("Session data corrupted" in the gunicorn log). Instead the Vercel pass-through checks the admin session itself and, for
an active staff user, adds `X-Pulse-User`, `X-Pulse-Ts` and `X-Pulse-Sig` (HMAC-SHA256 of `user:ts`, valid 120 s).
Pulse accepts that or a valid session. Set the same random `PULSE_PROXY_SECRET` on Vercel and in
`/etc/chamedoon-pulse/app.env`, then restart `chamedoon-pulse`. Without it Pulse falls back to the session check only.
