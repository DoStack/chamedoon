from datetime import datetime, timedelta, timezone as dt_timezone

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from adminyar.adgroups import folders, yieldviews
from adminyar.models import AdForward, AdForwardStatus, AdForwardView, TargetGroup
from adminyar.tests.test_adgroups import ad_group, channel, lane_on

UTC = dt_timezone.utc
NOW = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)


def sent(group, ch, done, ids=(11,), account="monis", day=None):
    return AdForward.objects.create(group=group, channel=ch, kind="single", message_ids=list(ids), day=day or done.date(), due_at=done, done_at=done,
                                    status=AdForwardStatus.SENT, account=account, group_message_id=500 + group.pk)


def view(row, stage, views):
    return AdForwardView.objects.create(ad_forward=row, stage=stage, views=views)


class StageTaskTests(TestCase):
    def setUp(self):
        self.ch = channel()
        self.g = ad_group("g1", self.ch)

    def test_due_stage_is_handed_out_once(self):
        row = sent(self.g, self.ch, NOW - timedelta(hours=1, minutes=5))
        task = yieldviews.next_task("monis", NOW)
        self.assertEqual((task["id"], task["stage"], task["message_id"]), (row.pk, "1h", 11))
        yieldviews.record(row, "1h", views=120)
        self.assertIsNone(yieldviews.next_task("monis", NOW))

    def test_too_early_and_too_late_and_other_account(self):
        sent(self.g, self.ch, NOW - timedelta(minutes=30))
        self.assertIsNone(yieldviews.next_task("monis", NOW))
        AdForward.objects.all().delete()
        sent(self.g, self.ch, NOW - timedelta(hours=1) - yieldviews.LATE["1h"] - timedelta(minutes=1))
        self.assertIsNone(yieldviews.next_task("monis", NOW))
        AdForward.objects.all().delete()
        sent(self.g, self.ch, NOW - timedelta(hours=2), account="sara")
        self.assertIsNone(yieldviews.next_task("monis", NOW))
        self.assertEqual(yieldviews.next_task("sara", NOW)["stage"], "1h")

    def test_first_reading_stays(self):
        row = sent(self.g, self.ch, NOW - timedelta(hours=2))
        yieldviews.record(row, "1h", views=100)
        yieldviews.record(row, "1h", views=999)
        self.assertEqual(AdForwardView.objects.get().views, 100)


class YieldTests(TestCase):
    def setUp(self):
        self.ch = channel()
        self.a, self.b = ad_group("ga", self.ch), ad_group("gb", self.ch)

    def test_gain_is_stage_minus_before(self):
        row = sent(self.a, self.ch, NOW - timedelta(days=2))
        view(row, "before", 1000)
        view(row, "24h", 1150)
        y = yieldviews.group_yield(NOW)[self.a.pk]
        self.assertEqual((y.n, y.avg_30, y.last_stage), (1, 150, "24h"))

    def test_same_post_in_window_is_shared(self):
        one = sent(self.a, self.ch, NOW - timedelta(days=2))
        two = sent(self.b, self.ch, NOW - timedelta(days=2) + timedelta(hours=5))
        view(one, "before", 1000)
        view(one, "24h", 1200)
        view(two, "before", 1100)
        view(two, "24h", 1300)
        got = yieldviews.group_yield(NOW)
        self.assertEqual(got[self.a.pk].avg_30, 100)  # 200 shared with the later forward
        self.assertEqual(got[self.b.pk].avg_30, 200)
        self.assertEqual(got[self.a.pk].shared, 1)

    def test_other_post_is_not_shared(self):
        one = sent(self.a, self.ch, NOW - timedelta(days=2), ids=(11,))
        sent(self.b, self.ch, NOW - timedelta(days=2) + timedelta(hours=5), ids=(12,))
        view(one, "before", 10)
        view(one, "24h", 60)
        self.assertEqual(yieldviews.group_yield(NOW)[self.a.pk].avg_30, 50)

    def test_trend_and_no_reading(self):
        old = sent(self.a, self.ch, NOW - timedelta(days=20))
        new = sent(self.a, self.ch, NOW - timedelta(days=2), day=(NOW - timedelta(days=2)).date())
        view(old, "before", 0)
        view(old, "24h", 100)
        view(new, "before", 0)
        view(new, "24h", 300)
        y = yieldviews.group_yield(NOW)[self.a.pk]
        self.assertEqual((y.avg_7, y.avg_30, y.trend), (300, 200, "up"))
        sent(self.b, self.ch, NOW - timedelta(days=1))
        self.assertIsNone(yieldviews.group_yield(NOW)[self.b.pk].avg_30)


class FolderTests(TestCase):
    def test_titles_fit_telegram(self):
        self.assertEqual(folders.title_for("DE", "Berlin"), "CHM Berlin")
        self.assertEqual(folders.title_for("CA", ""), "CHM Canada")
        self.assertLessEqual(len(folders.title_for("CA", "Mississauga")), 12)
        self.assertLessEqual(len(folders.title_for("XX", "Some Very Long City")), 12)

    def test_plan_groups_by_city_with_its_channel(self):
        toronto, berlin = channel(), channel("chamedoon_berlin", "DE", "Berlin", -100222)
        ad_group("t1", toronto), ad_group("t2", toronto), ad_group("b1", berlin)
        TargetGroup.objects.create(username="not_ad", channel=toronto)
        plan = {f["title"]: [p["username"] for p in f["peers"]] for f in folders.plan()}
        self.assertEqual(plan["CHM Toronto"], [toronto.username, "t1", "t2"])
        self.assertEqual(plan["CHM Berlin"], ["chamedoon_berlin", "b1"])
        self.assertNotIn("not_ad", sum(plan.values(), []))


@override_settings(OUTREACH_SERVICE_SECRET="test-secret")
class ApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.ch = channel()
        self.g = ad_group("gapi", self.ch)
        lane_on()

    def post(self, path, data=None):
        return self.client.post(path, data or {}, format="json", HTTP_X_OUTREACH_SECRET="test-secret")

    def test_needs_secret(self):
        self.assertIn(self.client.post("/api/outreach/yield/next/", {"account": "monis"}, format="json").status_code, (401, 403))

    def test_before_comes_with_the_forward_result(self):
        row = AdForward.objects.create(group=self.g, channel=self.ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW, status=AdForwardStatus.CLAIMED, claimed_at=NOW)
        self.post(f"/api/outreach/adgroup/{row.pk}/forward/", {"ok": True, "message_id": 900, "views_before": 321})
        self.assertEqual(AdForwardView.objects.get(ad_forward=row, stage="before").views, 321)

    def test_failed_forward_stores_no_before(self):
        row = AdForward.objects.create(group=self.g, channel=self.ch, kind="single", message_ids=[11], day=NOW.date(), due_at=NOW, status=AdForwardStatus.CLAIMED, claimed_at=NOW)
        self.post(f"/api/outreach/adgroup/{row.pk}/forward/", {"ok": False, "error": "banned", "views_before": 5})
        self.assertFalse(AdForwardView.objects.exists())

    def test_task_and_result_roundtrip(self):
        row = sent(self.g, self.ch, datetime.now(UTC) - timedelta(hours=1, minutes=10))
        task = self.post("/api/outreach/yield/next/", {"account": "monis"}).json()["task"]
        self.assertEqual((task["id"], task["stage"], task["channel"]["username"]), (row.pk, "1h", self.ch.username))
        self.assertTrue(self.post(f"/api/outreach/yield/{row.pk}/views/", {"stage": "1h", "views": 777}).json()["ok"])
        self.assertIsNone(self.post("/api/outreach/yield/next/", {"account": "monis"}).json()["task"])
        self.assertEqual(self.post(f"/api/outreach/yield/{row.pk}/views/", {"stage": "bogus"}).status_code, 404)

    def test_folder_plan_endpoint(self):
        got = self.post("/api/outreach/folders/plan/", {"account": "sara"}).json()["folders"]
        self.assertEqual(got[0]["title"], "CHM Toronto")
