"""Pulse promo page, group agent section (autopilot brief 2026-12-17): per group numbers equal the database,
decision history, escaped text, and the page renders."""

from __future__ import annotations

from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from home.models import HomeEntry
from outreach.models import GroupActionKind as K
from outreach.models import GroupActionStatus as S
from outreach.models import GroupState as G
from outreach.models import OutreachAccount, OutreachGroup, OutreachGroupAction, OutreachGroupEvent, OutreachSettings
from pulse import group_agent, views
from tests.test_pulse_engagement import _templates
from tests.test_pulse_promo import PAGE, staff_get
from users.models import BotStart, User


@override_settings(**PAGE)
class PulseGroupAgentTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.sara = OutreachAccount.objects.create(name="sara")
        now = timezone.now()
        self.group = OutreachGroup.objects.create(username="toronto_iranians", title="Toronto <i>Iranians</i>", city="Toronto", members=900, state=G.ACTIVE, account=self.sara, reason="admin said yes", score=8)
        OutreachGroup.objects.create(username="berlin_x", title="Berlin", city="Berlin", state=G.DROPPED, reason="deleted twice")
        post = OutreachGroupAction.objects.create(group=self.group, account=self.sara, kind=K.POST, status=S.DONE, done_at=now - timedelta(hours=30), start_param="home_ca_toronto_src-g1p1")
        OutreachGroupAction.objects.create(group=self.group, account=self.sara, kind=K.CHECK, status=S.DONE, stage=1, alive=True, parent=post, done_at=now - timedelta(hours=29))
        OutreachGroupAction.objects.create(group=self.group, account=self.sara, kind=K.CHECK, status=S.DONE, stage=3, alive=True, parent=post, done_at=now - timedelta(hours=5))
        for i in range(3):
            HomeEntry.objects.create(telegram_user_id=700 + i, start_param="home_ca_toronto_src-g1p1", source="x")
        HomeEntry.objects.create(telegram_user_id=800, start_param="home_ca_other", source="x")
        BotStart.objects.create(user=self._user(), telegram_user_id=700, payload="home_ca_toronto_src-g1p1", started_at=now - timedelta(hours=2))
        OutreachGroupEvent.objects.create(group=self.group, from_state="trial", to_state="active", reason="survived 24 h", seen="<script>x</script> post still there", actor="rule:checks")

    def _user(self):
        return User.objects.create(telegram_user_id=700, first_name="g")

    def test_numbers_equal_the_database(self) -> None:
        since, until = timezone.now() - timedelta(days=7), timezone.now() + timedelta(minutes=1)
        found = {row["username"]: row for row in group_agent.group_rows(since, until)}
        mine = found["toronto_iranians"]
        self.assertEqual((mine["posts"], mine["alive10"], mine["alive24"], mine["gone24"], mine["opens"], mine["starts"]), (1, 1, 1, 0, 3, 1))
        self.assertEqual(found["berlin_x"]["posts"], 0)
        self.assertEqual(group_agent.totals(list(found.values()))["opens"], 3)
        self.assertEqual(group_agent.state_counts()[G.ACTIVE], 1)
        self.assertEqual(group_agent.state_counts()[G.DROPPED], 1)

    def test_state_filter_and_history(self) -> None:
        since, until = timezone.now() - timedelta(days=7), timezone.now() + timedelta(minutes=1)
        self.assertEqual([r["username"] for r in group_agent.group_rows(since, until, "dropped")], ["berlin_x"])
        self.assertEqual(len(group_agent.event_rows(since, until)), 1)
        self.assertEqual(group_agent.event_rows(since, until, self.group.id + 999), [])

    def test_switch_state(self) -> None:
        self.assertEqual(group_agent.switch_state(), "off")
        OutreachSettings.objects.create(groups_enabled=True)
        self.assertEqual(group_agent.switch_state(), "on")
        OutreachSettings.objects.update(groups_paused_until=timezone.now() + timedelta(days=3))
        self.assertTrue(group_agent.switch_state().startswith("stopped until"))

    def test_page_renders_escaped(self) -> None:
        with override_settings(TEMPLATES=_templates()):
            response = views.promo(staff_get("/admin/pulse/promo/?r=7&gstate=active"))
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("5. Group agent", body)
        self.assertIn("toronto_iranians", body)
        self.assertNotIn("berlin_x", body)
        self.assertNotIn("<script>x</script>", body)
        self.assertNotIn("<i>Iranians</i>", body)
