"""Pulse Instagram page (2026-12-18): reads the social agent snapshot file, read only, tolerant of a missing or old file."""

import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from django.http import Http404
from django.test import SimpleTestCase, override_settings
from pulse import instagram_page, views

from tests.test_pulse_engagement import _templates
from tests.test_pulse_promo import PAGE, staff_get

NOW = datetime(2026, 12, 18, 20, 0, tzinfo=UTC)
STATE = {
    "generated_at": "2026-12-18T19:59:45+00:00",
    "stop": None,
    "stop_counters": {"rejected": 1, "failed": 0},
    "posts": [
        {
            "id": "abc123456",
            "status": "sent",
            "dueAt": "2026-12-18T15:00:00.000Z",
            "sentAt": "2026-12-18T15:00:10.000Z",
            "link": "https://instagram.com/p/x",
            "text": "",
            "hook": "اتاق اجاره",
            "type": "reel",
            "thumb": "t",
            "metrics": {
                "views": 120,
                "reach": 90,
                "likes": 7,
                "comments": None,
                "follows": 2,
            },
        },
    ],
    "by_day": {
        "2026-12-18": {
            "story": 3,
            "reel": 1,
            "carousel": 0,
            "post": 1,
            "sent": 4,
            "error": 0,
            "scheduled": 1,
        }
    },
    "followers": {"2026-12-18": {"follows": 2, "views": 120}},
    "spend": {"2026-12-18": {"usd": 0.136, "calls": 3, "free_calls": 0}},
    "spend_cap": 1.5,
    "buffer_days": {"2026-12-18": 16},
    "buffer_reported": {"15m": 141, "24h": 577, "30d": 977},
    "next": [
        {
            "id": "def123456",
            "status": "scheduled",
            "dueAt": "2026-12-19T00:00:00.000Z",
            "text": "x",
            "type": "story",
            "thumb": None,
        }
    ],
    "log_tail": "2026-12-18 14:59 agent done",
}


class BuildTests(SimpleTestCase):
    def test_missing(self):
        self.assertTrue(instagram_page.build(None)["missing"])

    def test_numbers_and_stale(self):
        d = instagram_page.build(STATE, NOW)
        self.assertFalse(d["missing"])
        self.assertFalse(d["stale"])
        self.assertEqual(d["totals"]["story"], 3)
        self.assertEqual(d["days"][0]["calls"], 16)
        self.assertEqual(d["posts"][0]["views"], 120)
        self.assertTrue(
            instagram_page.build(STATE, datetime(2026, 12, 21, tzinfo=UTC))["stale"]
        )


class PageTests(SimpleTestCase):
    def test_renders_with_data_and_without(self):
        with (
            mock.patch.object(views, "value", return_value=0),
            mock.patch.object(views, "_waiting_count", return_value=0),
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(instagram_page, "FEED_DIR", Path(tmp)),
            override_settings(TEMPLATES=_templates(), **PAGE),
        ):
            self.assertIn(
                "No Instagram snapshot yet",
                instagram_page.instagram(
                    staff_get("/admin/pulse/instagram/")
                ).content.decode(),
            )
            (Path(tmp) / "state.json").write_text(json.dumps(STATE), encoding="utf-8")
            body = instagram_page.instagram(
                staff_get("/admin/pulse/instagram/")
            ).content.decode()
            self.assertIn("running", body)
            self.assertIn("rejected 1/3", body)
            self.assertIn("/admin/pulse/instagram/thumb/abc123456/", body)

    def test_thumb_rejects_bad_ids(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(instagram_page, "FEED_DIR", Path(tmp)),
            override_settings(**PAGE),
        ):
            for bad in ("../x", "a", "ok_id_123456"):
                with self.assertRaises(Http404):
                    instagram_page.thumb(staff_get("/x"), bad)
