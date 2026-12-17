"""Autopilot PR 1b (brief 2026-12-17): per-account jobs and settings with a logged who and why, enforced where work is
claimed; the 3-PEER_FLOOD rule; the admin pages."""

from __future__ import annotations

from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from outreach import accounts
from outreach.accounts import claim_for_account, flood_streak, log_change, reply_only
from outreach.models import OutreachAccount, OutreachAccountEvent, OutreachMessage, OutreachSettings, OutreachStatus
from tests.test_outreach_housing import HousingOutreachTestCase, berlin_noon


class ThreeFloodsInARowTests(HousingOutreachTestCase):
    def setUp(self) -> None:
        super().setUp()
        OutreachSettings.objects.update_or_create(pk=1, defaults={"auto_queue": True})

    def flood(self, account, times: int, code: str = "PEER_FLOOD_FREE") -> None:
        for _ in range(times):
            accounts._log(account, code, "x")

    def test_three_floods_with_no_first_message_between_switch_the_first_message_job_off_and_keep_replies(self) -> None:
        sara = OutreachAccount.objects.create(name="monis")
        self.flood(sara, 2)
        self.assertEqual(claim_for_account("monis", berlin_noon())[1], "empty")
        sara.refresh_from_db()
        self.assertTrue(sara.job_first_messages)
        self.flood(sara, 1)
        claim_for_account("monis", berlin_noon())
        sara.refresh_from_db()
        self.assertFalse(sara.job_first_messages)
        self.assertTrue(sara.job_replies)
        event = sara.events.get(code="JOB")
        self.assertEqual(event.actor, "rule:peer_flood_x3")
        self.assertIn("job_first_messages: on -> off", event.detail)
        self.assertIn("3 PEER_FLOOD in a row", event.detail)
        self.assertTrue(reply_only(sara, berlin_noon()))

    def test_real_and_free_floods_both_count(self) -> None:
        saeid = OutreachAccount.objects.create(name="saeid")
        self.flood(saeid, 1, "PEER_FLOOD")
        self.flood(saeid, 2, "PEER_FLOOD_FREE")
        self.assertEqual(flood_streak(saeid), 3)

    def test_a_sent_first_message_between_floods_resets_the_count(self) -> None:
        self.listing()
        self.built()
        now = berlin_noon()
        monis = OutreachAccount.objects.create(name="monis")
        self.flood(monis, 2)
        message, reason = claim_for_account("monis", now)
        self.assertEqual(reason, "")
        OutreachAccountEvent.objects.filter(account=monis).update(created_at=timezone.now() - timedelta(hours=2))
        OutreachMessage.objects.filter(pk=message.pk).update(status=OutreachStatus.SENT, sent_at=timezone.now() - timedelta(hours=1))
        self.flood(monis, 1)
        self.assertEqual(flood_streak(monis), 1)
        self.assertFalse(accounts.apply_flood_streak(monis))
        monis.refresh_from_db()
        self.assertTrue(monis.job_first_messages)

    def test_a_person_switching_the_job_back_on_starts_a_fresh_count(self) -> None:
        sara = OutreachAccount.objects.create(name="sara")
        self.flood(sara, 3)
        self.assertTrue(accounts.apply_flood_streak(sara))
        sara.refresh_from_db()
        sara.job_first_messages = True
        sara.save()
        log_change(sara, "job_first_messages", False, True, actor="mohammad", why="spambot clean")
        self.assertEqual(flood_streak(sara), 0)
        self.assertFalse(accounts.apply_flood_streak(sara))

    def test_the_job_off_account_claims_no_cold_message_but_another_takes_it(self) -> None:
        self.listing()
        self.built()
        now = berlin_noon()
        OutreachAccount.objects.create(name="niloofar", job_first_messages=False)
        OutreachAccount.objects.create(name="monis")
        self.assertEqual(claim_for_account("niloofar", now), (None, "empty"))
        self.assertEqual(OutreachMessage.objects.get().status, OutreachStatus.QUEUED)
        message, reason = claim_for_account("monis", now)
        self.assertEqual(reason, "")
        self.assertEqual(message.status, OutreachStatus.SENDING)


class RepliesJobTests(TestCase):
    def test_a_reply_account_with_the_replies_job_off_is_handed_nothing(self) -> None:
        from outreach import agent

        OutreachAccount.objects.create(name="niloofar", job_replies=False)
        with mock.patch.object(agent.conf, "agent_enabled", return_value=True), mock.patch.object(agent, "reopen_waiting") as reopened:
            self.assertIsNone(agent.next_reply("niloofar"))
        reopened.assert_not_called()

    def test_the_replies_job_on_goes_on_to_look_for_work(self) -> None:
        from outreach import agent

        OutreachAccount.objects.create(name="niloofar")
        with mock.patch.object(agent.conf, "agent_enabled", return_value=True), mock.patch.object(agent, "reopen_waiting") as reopened:
            agent.next_reply("niloofar")
        reopened.assert_called_once()


class AccountAdminTests(TestCase):
    def setUp(self) -> None:
        get_user_model().objects.create_superuser("ops", "ops@example.com", "ops-pass")
        self.client.login(username="ops", password="ops-pass")
        self.account = OutreachAccount.objects.create(name="sara", first_daily_cap=2)

    def post(self, **changes):
        data = {
            "name": "sara", "enabled": "on", "session_ok": "on", "pause_reason": "", "note": "",
            "job_first_messages": "on", "job_replies": "on", "hourly_limit": "", "daily_limit": "", "min_gap_minutes": "",
            "first_daily_cap": "2", "fresh_hours": "", "change_reason": "",
        }
        data.update(changes)
        return self.client.post(reverse("admin:outreach_outreachaccount_change", args=[self.account.pk]), {k: v for k, v in data.items() if v is not None})

    def test_a_change_without_a_reason_is_refused(self) -> None:
        response = self.post(first_daily_cap="3")
        self.assertEqual(response.status_code, 200)
        self.account.refresh_from_db()
        self.assertEqual(self.account.first_daily_cap, 2)
        self.assertFalse(OutreachAccountEvent.objects.filter(code="SETTING").exists())

    def test_each_changed_setting_writes_an_event_with_who_and_why(self) -> None:
        response = self.post(first_daily_cap="3", fresh_hours="24", job_groups="on", job_replies=None, change_reason="Mohammad asked")
        self.assertEqual(response.status_code, 302)
        self.account.refresh_from_db()
        self.assertEqual((self.account.first_daily_cap, self.account.fresh_hours, self.account.job_groups, self.account.job_replies), (3, 24, True, False))
        events = {event.detail.split(":")[0]: event for event in OutreachAccountEvent.objects.filter(account=self.account, code__in=["SETTING", "JOB"])}
        self.assertEqual(set(events), {"first_daily_cap", "fresh_hours", "job_groups", "job_replies"})
        self.assertEqual(events["first_daily_cap"].detail, "first_daily_cap: 2 -> 3; why: Mohammad asked")
        self.assertEqual(events["job_replies"].code, "JOB")
        self.assertEqual({event.actor for event in events.values()}, {"ops"})

    def test_saving_without_changes_writes_nothing(self) -> None:
        self.assertEqual(self.post().status_code, 302)
        self.assertFalse(OutreachAccountEvent.objects.filter(code__in=["SETTING", "JOB"]).exists())

    def test_the_event_page_and_the_sidebar_links_load(self) -> None:
        log_change(self.account, "enabled", True, False, actor="ops", why="test")
        for name in ("admin:outreach_outreachaccountevent_changelist", "admin:adminyar_targetgroup_changelist", "admin:adminyar_forwardlog_changelist", "admin:outreach_outreachaccount_changelist"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        page = self.client.get(reverse("admin:index")).content.decode()
        self.assertIn(reverse("admin:outreach_outreachaccountevent_changelist"), page)
        self.assertIn(reverse("admin:adminyar_targetgroup_changelist"), page)
        self.assertIn(reverse("admin:adminyar_forwardlog_changelist"), page)
