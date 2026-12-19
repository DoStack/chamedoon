"""Pulse IG engage page (2026-12-18): seven tabs read the agent's SQLite file; media view is staff only and cannot leave its folders."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.http import Http404
from django.test import TestCase, override_settings

from pulse import engage_page
from tests.test_pulse_console import _templates, get
from tests.test_pulse_promo import PAGE

User = get_user_model()
SCHEMA = """
create table sessions(id integer primary key, kind, started, ended, status, mode, video, trace, ip, ip_org, planned_min, note);
create table steps(id integer primary key, session_id, seq, ts, action, category, target_user, target_url, detail, wait_s, outcome, shot_before, shot_after, reason);
create table decisions(id integer primary key, session_id, step_id, ts, kind, subject, reason, verdict, drafts, checker, tokens_in, tokens_out, usd);
create table conversations(id integer primary key, ts, channel, thread, who, direction, text, post_url, flagged, session_id);
create table leads(id integer primary key, ts, who, url, text, kind, city, status);
create table follows(user primary key, followed_at, followed_back, checked_at, unfollowed_at);
create table city_pages(handle primary key, city, followers, last_post, status, verdict, reason, source, found_at, judged_at, followed_at, followed_back, visited_at);
create table stops(id integer primary key, ts, reason, until, kind);
create table health(id integer primary key, ts, kind, ok, detail);
create table plan(day primary key, times, done);
create table metrics(day primary key, profile_visits, link_clicks, followers, note);
"""
EVIL = "<script>x</script>"


@override_settings(**PAGE)
class EngagePageTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        patcher = mock.patch.dict("os.environ", {"PULSE_PROXY_SECRET": "test-secret-1234"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "pulse").mkdir()
        (root / "pulse" / "latest.jpg").write_bytes(b"\xff\xd8x")
        (root / "pulse" / "live.json").write_text(json.dumps({"state": "browsing", "session": 1, "ts": datetime.now().astimezone().isoformat(), "url": "https://www.instagram.com/"}))
        (root / "mode.json").write_text(json.dumps({"mode": "outbound", "outbound_start": (datetime.now(engage_page.TZ).date() - timedelta(days=1)).isoformat()}))
        (root / "secret.txt").write_text("no")
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        con = sqlite3.connect(root / "engage.db")
        con.executescript(SCHEMA)
        con.execute("insert into sessions values(1,'feed',?,?, 'done','day0','videos/s1/a.webm','', '1.2.3.4','Videotron',10,'')", (now, now))
        con.execute("insert into steps values(1,1,1,?,'like','like',?, 'https://www.instagram.com/p/x/', '', 4.5,'ok','shots/a.jpg','shots/b.jpg',?)", (now, EVIL, EVIL))
        con.execute("insert into decisions values(1,1,1,?,'judge',?,?,?,?,?,100,20,0.0006)", (now, EVIL, EVIL, json.dumps({"like": True}), json.dumps([EVIL]), json.dumps({"ok": True})))
        con.execute("insert into conversations values(1,?,'comment','t1',?, 'in', ?, 'https://www.instagram.com/p/x/', 'complaint', 1)", (now, EVIL, EVIL))
        con.execute("insert into leads values(1,?,?, 'https://www.instagram.com/u/', ?, 'housing','Toronto','new')", (now, EVIL, EVIL))
        con.execute("insert into city_pages values(?, 'Toronto','12K',?, 'followed', 'accept', ?, 'research', ?, ?, ?, 0, ?)", (EVIL, now, EVIL, now, now, now, now))
        con.execute("insert into city_pages values('okpage','Montreal','3K',?, 'accepted', 'accept', 'community page', 'search', ?, ?, NULL, 0, NULL)", (now, now, now))
        con.execute("insert into stops values(1,?,?, ?, 'first')", (now, EVIL, now))
        con.execute("insert into health values(1,?, 'egress',1,?)", (now, EVIL))
        con.commit()
        con.close()
        p = mock.patch.object(engage_page, "DATA", root)
        p.start()
        self.addCleanup(p.stop)
        self.boss = User.objects.create_superuser("boss", "b@example.com", "x")

    def page(self, tab):
        with override_settings(TEMPLATES=_templates()):
            return engage_page.engage(get(self.boss, f"/admin/pulse/instagram/engage/?tab={tab}"))

    def test_every_tab_renders_and_escapes(self):
        for key, _ in engage_page.TABS:
            resp = self.page(key)
            self.assertEqual(resp.status_code, 200, key)
            self.assertNotIn(EVIL, resp.content.decode(), key)
        self.assertIn("Videotron", self.page("replay").content.decode())
        self.assertIn("media/?p=pulse/latest.jpg", self.page("live").content.decode())

    def test_no_database_yet_still_renders(self):
        (Path(self.tmp.name) / "engage.db").unlink()
        self.assertEqual(self.page("timeline").status_code, 200)

    def test_results_lists_city_pages_escaped(self):
        body = self.page("results").content.decode()
        self.assertIn("City pages", body)
        self.assertIn("okpage", body)
        self.assertNotIn(EVIL, body)

    def test_caps_use_week_one_numbers_on_day_one(self):
        body = self.page("caps").content.decode()
        self.assertIn("0 / 15", body)
        self.assertIn("0 / 5", body)

    def test_tier_dates(self):
        d = datetime(2026, 12, 20).date()
        self.assertEqual([engage_page.tier_of("2026-12-20", d), engage_page.tier_of("2026-12-13", d), engage_page.tier_of("2026-12-06", d)], [0, 1, 2])
        self.assertIsNone(engage_page.tier_of("2026-12-25", d))

    def test_media_only_inside_folders(self):
        root = Path(self.tmp.name)
        (root / "shots").mkdir()
        (root / "shots" / "a.jpg").write_bytes(b"x")
        with override_settings(TEMPLATES=_templates()):
            ok = engage_page.media(get(self.boss, "/m/?p=shots/a.jpg"))
            self.assertEqual(ok.status_code, 200)
            ok.file_to_stream.close()  # response.close() would fire request_finished and close the test DB connection
            for bad in ("secret.txt", "shots/../secret.txt", "../x", "/etc/passwd", "engage.db"):
                with self.assertRaises(Http404, msg=bad):
                    engage_page.media(get(self.boss, f"/m/?p={bad}"))
