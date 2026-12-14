"""Pulse v2 Engagement and Bot audience pages (2026-12-10)."""

from datetime import datetime, timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from courier.models import CourierEntry
from home.models import HomeAlertSent, HomeEntry
from pulse import posthog, views
from tests.helpers import make_user
from tests.test_pulse_promo import PAGE, staff_get
from tests.test_pulse_promo import _templates as _promo_templates
from users.models import BotKind, BotMembership, BotStart


def _templates():
    """Pulse templates load `humanize`, which only the Pulse process installs: give the test engine the library directly."""
    engines = _promo_templates()
    engines[0].setdefault("OPTIONS", {}).setdefault("libraries", {})["humanize"] = "django.contrib.humanize.templatetags.humanize"
    return engines


def _start(user, bot, source="", at=None):
    return BotStart.objects.create(user=user, telegram_user_id=user.telegram_user_id, bot=bot, source=source, started_at=at or timezone.now())


def _entry(model, tg, source="direct", ago=timedelta(0)):
    row = model.objects.create(telegram_user_id=tg, source=source)
    if ago:
        model.objects.filter(pk=row.pk).update(created_at=timezone.now() - ago)
    return row


class PosthogHelperTests(TestCase):
    def test_active_by_side_maps_columns(self):
        with mock.patch.object(posthog, "hogql", return_value=[[1, 2, 3, 4, 5, 6, 7, 8, 9]]) as q:
            out = posthog.active_by_side([])
        self.assertEqual(out["all"], {"d1": 1, "d7": 2, "d30": 3})
        self.assertEqual(out["courier"], {"d1": 7, "d7": 8, "d30": 9})
        self.assertIn("properties.side = 'courier'", q.call_args[0][0])

    def test_active_by_side_none_when_posthog_down(self):
        with mock.patch.object(posthog, "hogql", return_value=None):
            self.assertIsNone(posthog.active_by_side([]))

    def test_sessions(self):
        answers = [[["2026-12-09", 4], ["2026-12-10", 2]], [[6, 95.4, 7.25, 5]]]
        with mock.patch.object(posthog, "hogql", side_effect=answers) as q:
            out = posthog.sessions(7, [])
        self.assertEqual(out["per_day"], {"2026-12-09": 4, "2026-12-10": 2})
        self.assertEqual((out["count"], out["median_secs"], out["avg_events"], out["median_events"]), (6, 95, 7.2, 5))
        self.assertIn("$session_id", q.call_args[0][0])

    def test_retention_grid(self):
        res = [["2026-11-29 00:00:00", 0, 10], ["2026-11-29 00:00:00", 1, 4], ["2026-11-29 00:00:00", 3, 1], ["2026-12-06 00:00:00", 0, 5]]
        with mock.patch.object(posthog, "hogql", return_value=res):
            out = posthog.retention([], weeks=4)
        self.assertEqual([c["week"] for c in out], ["2026-11-29", "2026-12-06"])
        self.assertEqual(out[0]["size"], 10)
        self.assertEqual(out[0]["cells"], [(10, 100), (4, 40), (None, None), (1, 10)])
        self.assertEqual(out[1]["cells"][1], (None, None))


class AudienceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.a = make_user(telegram_user_id=101, first_name="Ali")  # housing: started + app, reachable by send
        self.b = make_user(telegram_user_id=102, first_name="Bita")  # housing: started only, blocked
        self.c = make_user(telegram_user_id=103, first_name="Cyrus")  # housing app only
        self.d = make_user(telegram_user_id=104, first_name="Dara")  # courier: started, member, lapsed courier open
        self.team = make_user(telegram_user_id=105, first_name="Team", is_team=True)
        self.shadow = make_user(telegram_user_id=9_000_000_000_001, first_name="Shadow")
        _start(self.a, BotKind.HOUSING, "chtor")
        _start(self.b, BotKind.HOUSING, "site-home")
        _start(self.d, BotKind.COURIER, "board")
        _start(self.team, BotKind.HOUSING, "direct")
        _start(self.shadow, BotKind.HOUSING, "direct")
        _entry(HomeEntry, 101, "chtor")
        _entry(HomeEntry, 103)
        _entry(HomeEntry, 105)
        _entry(CourierEntry, 104, "board", ago=timedelta(days=30))
        BotMembership.objects.create(telegram_user_id=102, bot=BotKind.HOUSING, status="blocked", changed_at=timezone.now())
        BotMembership.objects.create(telegram_user_id=104, bot=BotKind.COURIER, status="member", changed_at=timezone.now())
        from tests.test_content import listing as make_listing
        from tests.test_home import make_source

        listing = make_listing(make_source(username="eng_src", country="CA", default_city="Toronto", default_currency="CAD"), "اتاق")
        HomeAlertSent.objects.create(telegram_user_id=101, listing=listing, status="sent")

    def test_housing_numbers(self):
        a = views._bot_audience("housing", "home_homeentry")
        self.assertEqual((a["started"], a["opened"], a["bot_only"], a["app_only"]), (2, 1, 1, 1))
        self.assertEqual((a["reachable"], a["blocked"], a["unknown"]), (1, 1, 0))
        self.assertEqual({s["source"]: s["n"] for s in a["sources"]}, {"chtor": 1, "site-home": 1})

    def test_courier_numbers(self):
        a = views._bot_audience("courier", "courier_courierentry")
        self.assertEqual((a["started"], a["opened"], a["bot_only"], a["reachable"], a["unknown"]), (1, 1, 0, 1, 0))

    def test_lists(self):
        bot_only = views._audience_list("bot_only")
        self.assertEqual([(u["tg"], u["status"]) for u in bot_only], [(102, "blocked")])
        lapsed = views._audience_list("lapsed")
        self.assertEqual([(u["tg"], u["bot"], u["status"]) for u in lapsed], [(104, "courier", "member")])

    @override_settings(**PAGE)
    def test_page_renders(self):
        with override_settings(TEMPLATES=_templates()):
            response = views.audience(staff_get("/admin/pulse/audience/"))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("Bot-only people", body)
        self.assertIn("/admin/pulse/users/%d/" % self.b.id, body)
        self.assertNotIn("Shadow", body)


class EngagementPageTests(TestCase):
    def setUp(self):
        cache.clear()

    @override_settings(**PAGE)
    def test_renders_with_posthog_down(self):
        with mock.patch.object(posthog, "hogql", return_value=None), override_settings(TEMPLATES=_templates()):
            response = views.engagement(staff_get("/admin/pulse/engagement/"))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("PostHog did not answer", body)
        self.assertIn("Channel post → app open", body)

    def test_alert_ctr(self):
        u = make_user(telegram_user_id=201)
        from tests.test_content import listing as make_listing
        from tests.test_home import make_source

        listing = make_listing(make_source(username="eng_src2", country="CA", default_city="Toronto", default_currency="CAD"), "اتاق")
        HomeAlertSent.objects.create(telegram_user_id=u.telegram_user_id, listing=listing, status="sent")
        HomeAlertSent.objects.create(telegram_user_id=202, listing=listing, status="sent")
        _entry(HomeEntry, 201, "bot")
        w = views.Window(staff_get("/admin/pulse/engagement/?r=7"))
        self.assertEqual(views._alert_ctr(w), {"a": 2, "b": 1, "pct": views._pct(1, 2)})


class CourierPageTests(TestCase):
    """`/admin/pulse/courier/`: funnel, real vs imported, routes, people (2026-12-10)."""

    def setUp(self):
        cache.clear()
        from courier.models import CourierContactReveal
        from item_requests.models import ItemRequest
        from tests.test_courier_country_channels import make_request

        self.sara = make_user(telegram_user_id=301, first_name="Sara")
        self.omar = make_user(telegram_user_id=302, first_name="Omar")
        team = make_user(telegram_user_id=303, first_name="Teammate", is_team=True)
        _start(self.sara, BotKind.COURIER, "board")
        _start(team, BotKind.COURIER)
        _entry(CourierEntry, 301)
        _entry(CourierEntry, 303)
        self.trip = make_request(self.omar)
        ItemRequest.objects.filter(pk=self.trip.pk).update(type="SUPPLY")
        make_request(self.sara)
        make_request(team)
        make_request(self.omar, imported=True)
        CourierContactReveal.objects.create(user=self.sara, request=self.trip, day=timezone.localdate())
        BotMembership.objects.create(telegram_user_id=301, bot=BotKind.COURIER, status="blocked")

    def test_funnel_leaves_the_team_out(self):
        w = views.Window(staff_get("/admin/pulse/courier/"))
        steps = dict(views._courier_funnel(w))
        self.assertEqual(
            [steps[k] for k in ("Started the bot", "Opened the app", "Posted a package", "Posted a trip", "Got a contact")], [1, 1, 1, 1, 1]
        )

    def test_people_list(self):
        people = {u["tg"]: u for u in views._courier_users()}
        self.assertEqual(set(people), {301, 302})
        self.assertEqual((people[301]["requests"], people[301]["reveals"], people[301]["status"]), (1, 1, "blocked"))
        self.assertEqual(people[302]["requests"], 1)  # the imported one does not count

    @override_settings(**PAGE)
    def test_page_renders_with_posthog_down(self):
        with mock.patch.object(posthog, "hogql", return_value=None), override_settings(TEMPLATES=_templates()):
            response = views.courier(staff_get("/admin/pulse/courier/"))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("Courier funnel", body)
        self.assertIn("IR:tehran", body)  # top routes chart data
        self.assertIn("/admin/pulse/users/%d/" % self.sara.id, body)
        self.assertNotIn("Teammate", body)


class WebPageTests(TestCase):
    """`/admin/pulse/web/`: site traffic from PostHog, conversions from `site*` payloads in the DB (2026-12-10)."""

    def setUp(self):
        cache.clear()
        self.sara = make_user(telegram_user_id=401, first_name="Sara")
        omar = make_user(telegram_user_id=402, first_name="Omar")
        team = make_user(telegram_user_id=403, first_name="Teammate", is_team=True)
        _start(self.sara, BotKind.HOUSING, "site-home")
        _entry(HomeEntry, 401, "site-home")  # same person twice: counted once
        _entry(CourierEntry, 402, "site")
        _start(team, BotKind.COURIER, "site")
        _entry(HomeEntry, 402, "board")  # not from the site

    def test_conversions_count_each_person_once_without_the_team(self):
        conv = views._site_conversions(views.Window(staff_get("/admin/pulse/web/")))
        self.assertEqual(conv["people"], 2)
        by = {(r["source"], r["via"]): r["people"] for r in conv["rows"]}
        self.assertEqual(by, {("site-home", "bot housing"): 1, ("site-home", "housing app"): 1, ("site", "courier app"): 1})

    def test_site_stats_maps_columns(self):
        answers = [
            [[20, 55, 6, 4, 3]],
            [["2026-12-10", 20, 55]],
            [["/", 30, 15], [None, 2, 1]],
            [["app", "Open app", 6, 5]],
            [["ChamedoonBot", "site_home", 4, 3]],
        ]
        with mock.patch.object(posthog, "hogql", side_effect=answers) as q:
            out = posthog.site_stats(7)
        self.assertEqual((out["visitors"], out["pageviews"], out["cta"], out["outbound"], out["outbound_people"]), (20, 55, 6, 4, 3))
        self.assertEqual(out["pages"][1]["path"], "/")
        self.assertEqual(out["outbound_rows"][0]["start"], "site_home")
        self.assertTrue(all("properties.site = 'public'" in c[0][0] for c in q.call_args_list))

    @override_settings(**PAGE)
    def test_page_renders_and_reports_never_reached(self):
        site = {"visitors": 10, "pageviews": 30, "cta": 3, "outbound": 2, "outbound_people": 2, "per_day": {}, "pages": [{"path": "/fa/", "views": 9, "visitors": 5}], "ctas": [], "outbound_rows": []}
        with mock.patch.object(posthog, "site_stats", return_value=site), override_settings(TEMPLATES=_templates()):
            body = views.web(staff_get("/admin/pulse/web/")).content.decode()
        self.assertIn("20% of visitors", body)
        self.assertIn("80% never reached", body)
        self.assertIn("site-home", body)

    @override_settings(**PAGE)
    def test_page_renders_with_posthog_down(self):
        with mock.patch.object(posthog, "hogql", return_value=None), override_settings(TEMPLATES=_templates()):
            response = views.web(staff_get("/admin/pulse/web/"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("PostHog did not answer", response.content.decode())


class UserPageV2Tests(TestCase):
    """The user page shows both sides: bot starts and blocks, app opens, courier requests and contacts, bot status (2026-12-10)."""

    def setUp(self):
        cache.clear()
        from courier.models import CourierContactReveal
        from tests.test_courier_country_channels import make_request

        self.sara = make_user(telegram_user_id=501, first_name="Sara")
        omar = make_user(telegram_user_id=502, first_name="Omar")
        _start(self.sara, BotKind.COURIER, "site-courier")
        _entry(HomeEntry, 501, "board")
        _entry(CourierEntry, 501, "site-courier")
        make_request(self.sara)
        trip = make_request(omar)
        CourierContactReveal.objects.create(user=self.sara, request=trip, day=timezone.localdate())
        BotMembership.objects.create(telegram_user_id=501, bot=BotKind.HOUSING, status="blocked")

    def test_rows_cover_both_sides(self):
        out = views._user_v2_rows(self.sara.id, 501)
        whats = " | ".join(r["what"] for r in out)
        for text in ("Started the courier bot", "Blocked the housing bot", "Opened the housing app", "Opened the courier app", "Posted a package", "Got a courier contact"):
            self.assertIn(text, whats)
        self.assertEqual({r["side"] for r in out}, {"housing", "courier"})

    @override_settings(**PAGE)
    def test_page_shows_bot_status_and_sessions(self):
        events = [
            {"at": "2026-12-10 10:00:00", "event": "courier_app_open", "source": "", "kind": "", "session": "s1", "city": "", "side": "courier"},
            {"at": "2026-12-10 09:00:00", "event": "home_open", "source": "", "kind": "", "session": "s2", "city": "", "side": "housing"},
            {"at": "2026-12-10 08:00:00", "event": "home_view", "source": "", "kind": "", "session": "s1", "city": "", "side": "housing"},
        ]
        with mock.patch.object(posthog, "person_events", return_value=events), override_settings(TEMPLATES=_templates()):
            response = views.user_detail(staff_get(f"/admin/pulse/users/{self.sara.id}/"), self.sara.id)
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("<span>Sessions</span><b>2</b>", body)
        self.assertIn("Housing bot: blocked", body)
        self.assertIn("Courier bot: started", body)
        self.assertIn("Got a courier contact", body)


class NewUsersChartTests(TestCase):
    """`New users per day` on the Engagement page: Toronto days, zero-filled, market imports and team left out."""

    def setUp(self):
        cache.clear()

    def _user(self, tg, when, **extra):
        user = make_user(telegram_user_id=tg, first_name=f"U{tg}", **extra)
        type(user).objects.filter(pk=user.pk).update(created_at=datetime.fromisoformat(when))

    def test_daily_count_zero_fills_toronto_days(self):
        self._user(501, "2026-03-02T04:30:00+00:00")  # 23:30 on March 1 in Toronto
        self._user(502, "2026-03-01T15:00:00+00:00")
        self._user(503, "2026-03-04T15:00:00+00:00")
        self._user(504, "2026-03-04T15:00:00+00:00", is_team=True)
        self._user(506, "2026-03-04T15:00:00+00:00", from_market=True)
        w = views.Window(staff_get("/admin/pulse/engagement/?from=2026-03-01&to=2026-03-04"))
        self.assertEqual(
            views._new_users(w),
            {"x": ["2026-03-01", "2026-03-02", "2026-03-03", "2026-03-04"], "data": [2, 0, 0, 1], "total": 3},
        )

    @override_settings(**PAGE)
    def test_page_defaults_to_30_days(self):
        self._user(507, timezone.now().isoformat())
        with mock.patch.object(posthog, "hogql", return_value=None), override_settings(TEMPLATES=_templates()):
            body = views.engagement(staff_get("/admin/pulse/engagement/")).content.decode()
        self.assertIn("1 in 30d", body)

    def test_preset_ranges(self):
        self._user(505, (timezone.now() - timedelta(days=3)).isoformat())
        for key, size in (("30", 30), ("7", 7), ("1", 1)):
            out = views._new_users(views.Window(staff_get(f"/admin/pulse/engagement/?r={key}")))
            self.assertEqual(len(out["x"]), size)
        everything = views._new_users(views.Window(staff_get("/admin/pulse/engagement/?r=all")))
        self.assertEqual((everything["data"][0], everything["total"]), (1, 1))
