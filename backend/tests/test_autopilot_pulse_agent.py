"""Pulse outreach agent page (autopilot brief 2026-12-17): every number opens a list with the same filter, so what is
printed equals the database; flags; the full chat; masked phone numbers; escaped text."""

from __future__ import annotations

from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from outreach.models import (
    ConversationState,
    OutreachAccount,
    OutreachAccountEvent,
    OutreachConversation,
    OutreachMessage,
    OutreachStatus,
    OutreachTurn,
    TurnDirection,
)
from pulse import agent_page
from tests.test_pulse_engagement import _templates
from tests.test_pulse_promo import PAGE, staff_get


def make_message(account, n: int, *, kind="S1", city="Berlin", status=OutreachStatus.SENT, ago=timedelta(hours=3), **extra):
    now = timezone.now()
    fields = {
        "kind": kind, "recipient_username": f"user{n}", "recipient_telegram_id": 5000 + n, "city": city, "status": status,
        "token": f"tok{n}", "text": f"hello {n} <b>x</b> call +1 416 555 0199", "account": account,
    }
    if status == OutreachStatus.SENT:
        fields["sent_at"] = now - ago
    fields.update(extra)
    return OutreachMessage.objects.create(**fields)


@override_settings(**PAGE)
class AgentPageTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.fateme = OutreachAccount.objects.create(name="fateme")
        self.niloofar = OutreachAccount.objects.create(name="niloofar")
        now = timezone.now()
        make_message(self.fateme, 1)
        make_message(self.fateme, 2, kind="P1", city="Montreal", replied_at=now - timedelta(hours=2))
        make_message(self.fateme, 3, opened_at=now - timedelta(hours=1), member_at=now - timedelta(hours=1))
        make_message(self.niloofar, 4, city="Berlin")
        make_message(self.fateme, 5, status=OutreachStatus.FAILED, error_code="PEER_FLOOD", ago=timedelta(0))
        make_message(self.fateme, 6, status=OutreachStatus.SKIPPED, error_code="", ago=timedelta(0))

    def page(self, query: str = ""):
        with override_settings(TEMPLATES=_templates()):
            return agent_page.agent(staff_get("/admin/pulse/outreach/agent/" + query))

    def test_the_numbers_equal_the_database_and_each_list_has_as_many_rows(self) -> None:
        for account, expected in (("", {"sent": 4, "replied": 1, "opened": 1, "joined": 1}), ("fateme", {"sent": 3, "replied": 1, "opened": 1, "joined": 1})):
            response = self.page(f"?r=7&account={account}")
            self.assertEqual(response.status_code, 200)
            scope = agent_page.Scope(staff_get(f"/admin/pulse/outreach/agent/?r=7&account={account}"))
            for metric, number in expected.items():
                where, params = scope.message_where(metric, with_filters=False)
                self.assertEqual(agent_page.value(f"select count(*) from outreach_outreachmessage m where {where}", params), number, (account, metric))
                listing = agent_page._list_rows(scope, metric)
                self.assertEqual(len(listing), number, (account, metric))

    def test_day_kind_and_city_filters_add_up_to_the_tile(self) -> None:
        scope = agent_page.Scope(staff_get("/admin/pulse/outreach/agent/?r=7"))
        by_kind = agent_page._table(scope, "m.kind")
        by_city = agent_page._table(scope, "coalesce(nullif(m.city, ''), '(none)')")
        self.assertEqual(sum(row["sent"] for row in by_kind), 4)
        self.assertEqual(sum(row["sent"] for row in by_city), 4)
        self.assertEqual({row["key"]: row["sent"] for row in by_kind}, {"S1": 3, "P1": 1})
        filtered = agent_page.Scope(staff_get("/admin/pulse/outreach/agent/?r=7&kind=P1&city=Montreal&list=sent"))
        self.assertEqual([row["username"] for row in agent_page._list_rows(filtered, "sent")], ["user2"])

    def test_not_sent_reasons_and_their_lists(self) -> None:
        body = self.page("?r=7").content.decode()
        self.assertIn("PEER_FLOOD", body)
        self.assertIn("skipped", body)
        scope = agent_page.Scope(staff_get("/admin/pulse/outreach/agent/?r=7&reason=PEER_FLOOD&list=unsent"))
        self.assertEqual([row["username"] for row in agent_page._list_rows(scope, "unsent")], ["user5"])

    def test_the_list_escapes_text_and_masks_phone_numbers(self) -> None:
        body = self.page("?r=7&list=sent").content.decode()
        self.assertNotIn("<b>x</b>", body)
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", body)
        self.assertNotIn("416 555 0199", body)
        self.assertIn("99", body)
        self.assertEqual(agent_page.mask("call 4165550199 now"), "call ••••••••99 now")
        self.assertEqual(agent_page.mask("12 rooms in 2026"), "12 rooms in 2026")

    def test_hostile_query_values_are_bound_not_pasted(self) -> None:
        response = self.page("?r=7&account=x'%3B drop table outreach_outreachmessage--&kind=' or 1=1--&city=%27&list=sent&day=2026-12-01'")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(OutreachMessage.objects.count(), 6)

    def test_account_events_show_who_and_why(self) -> None:
        OutreachAccountEvent.objects.create(account=self.fateme, code="JOB", detail="job_replies: on -> off; why: test", actor="ops")
        body = self.page("?r=7&account=fateme").content.decode()
        self.assertIn("job_replies: on -&gt; off; why: test", body)
        self.assertIn("ops", body)


@override_settings(**PAGE)
class FlagTests(TestCase):
    def setUp(self) -> None:
        cache.clear()
        self.account = OutreachAccount.objects.create(name="fateme")
        self.now = timezone.now()

    def chat(self, n: int, *, state=ConversationState.OPEN, first_kind="P1", inbound_ago=timedelta(hours=3), answered=False):
        first = make_message(self.account, n, kind=first_kind)
        chat = OutreachConversation.objects.create(
            telegram_user_id=5000 + n, username=f"user{n}", account=self.account, first_message=first, state=state,
            last_inbound_at=self.now - inbound_ago, last_outbound_at=(self.now - inbound_ago + timedelta(minutes=5)) if answered else None,
        )
        return chat

    def turn(self, chat, text, *, direction=TurnDirection.IN, ago=timedelta(hours=3), **fields):
        turn = OutreachTurn.objects.create(conversation=chat, direction=direction, text=text, **fields)
        OutreachTurn.objects.filter(pk=turn.pk).update(created_at=self.now - ago)
        return turn

    def flags(self):
        scope = agent_page.Scope(staff_get("/admin/pulse/outreach/agent/?r=7"))
        return agent_page._flags(scope)

    def test_no_answer_after_one_hour_only_for_open_chats(self) -> None:
        stale = self.chat(1)
        self.chat(2, inbound_ago=timedelta(minutes=20))
        self.chat(3, answered=True)
        self.chat(4, state=ConversationState.STOPPED)
        self.assertEqual([row["id"] for row in self.flags()["no_answer"]], [stale.pk])

    def test_a_question_the_agent_does_not_know(self) -> None:
        chat = self.chat(1, answered=True)
        self.turn(chat, "does the deposit go back?", action_detail={"blocked": "uncovered_question", "question": "does the deposit go back?"})
        self.turn(chat, "fine", ago=timedelta(hours=2))
        found = self.flags()["unknown"]
        self.assertEqual([row["id"] for row in found], [chat.pk])
        self.assertEqual(found[0]["text"], "does the deposit go back?")

    def test_human_mode_with_no_reply(self) -> None:
        silent = self.chat(1, state=ConversationState.HUMAN)
        self.chat(2, state=ConversationState.HUMAN, answered=True)
        self.assertEqual([row["id"] for row in self.flags()["human_silent"]], [silent.pk])

    def test_a_correction_and_a_repeat(self) -> None:
        chat = self.chat(1, answered=True)
        self.turn(chat, "I want a room near the lake", ago=timedelta(hours=5))
        self.turn(chat, "I want a room near the lake", ago=timedelta(hours=4))
        self.turn(chat, "نه منظورم زیر ۴۰۰ بود", ago=timedelta(hours=3))
        other = self.chat(2, answered=True)
        self.turn(other, "thanks a lot", ago=timedelta(hours=2))
        self.assertEqual(sorted(row["text"] for row in self.flags()["correction"]), sorted(["I want a room near the lake", "نه منظورم زیر ۴۰۰ بود"]))

    def test_a_photo_from_a_home_seeker_not_from_a_poster(self) -> None:
        seeker = self.chat(1, first_kind="S1", answered=True)
        poster = self.chat(2, first_kind="P1", answered=True)
        self.turn(seeker, "", has_photo=True)
        self.turn(poster, "", has_photo=True)
        self.assertEqual([row["id"] for row in self.flags()["seeker_photo"]], [seeker.pk])

    def test_the_page_renders_with_flags_and_the_chat_page_shows_every_turn(self) -> None:
        chat = self.chat(1, answered=True)
        self.turn(chat, "salam <i>x</i> 4165550199", ago=timedelta(hours=3))
        self.turn(chat, "we reply", direction=TurnDirection.OUT, ago=timedelta(hours=2), action="hello")
        with override_settings(TEMPLATES=_templates()):
            page = agent_page.agent(staff_get("/admin/pulse/outreach/agent/?r=7&flag=no_answer")).content.decode()
            full = agent_page.chat(staff_get(f"/admin/pulse/outreach/chat/{chat.pk}/"), chat.pk).content.decode()
        self.assertIn("No answer after 1 hour", page)
        for text in ("salam &lt;i&gt;x&lt;/i&gt;", "we reply", "hello 1"):
            self.assertIn(text, full)
        self.assertNotIn("4165550199", full)
        with self.assertRaises(Exception):
            agent_page.chat(staff_get("/admin/pulse/outreach/chat/999999/"), 999999)
