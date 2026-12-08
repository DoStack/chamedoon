"""Mohammad 2026-12-01: fateme's personal chats were scanned every 10 minutes and posted to the transcript as
«📨 fateme از کسی که بهش پیام نداده بودیم». The scan reads only outreach chats, and a stranger posts nothing."""

from __future__ import annotations

import ast
import asyncio
import base64
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.utils import timezone
from rest_framework.test import APIClient

from outreach import agent
from outreach.models import OutreachConversation, OutreachKind, OutreachMessage, OutreachStatus
from tests.test_outreach_agent import SECRET, AgentTestCase

WORKER = Path(__file__).resolve().parents[2] / "outreach_worker" / "worker.py"


def worker_functions(*extra, **names):
    """`is_outreach_chat` and `scan_dialogs` from the worker source, run against the given fakes (no Telethon here)."""
    tree = ast.parse(WORKER.read_text(encoding="utf-8"))
    wanted = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in {"is_outreach_chat", "scan_dialogs", *extra}]
    module = ast.Module(body=wanted, type_ignores=[])
    space = {"TelegramClient": object, "DIALOG_SCAN_LIMIT": 60, "logger": logging.getLogger("worker-test"), **names}
    exec(compile(module, str(WORKER), "exec"), space)  # noqa: S102 - our own source, for the test only
    return space


def dialog(user_id: int, username: str, texts: list[tuple[bool, str]]):
    entity = SimpleNamespace(id=user_id, username=username, bot=False)
    history = [SimpleNamespace(out=out, raw_text=text, id=i) for i, (out, text) in enumerate(reversed(texts))]
    return SimpleNamespace(is_user=True, entity=entity, message=history[0]), history


class FakeClient:
    def __init__(self, dialogs):
        self.dialogs = dialogs

    async def iter_dialogs(self, limit=None):
        for item, _history in self.dialogs:
            yield item

    async def get_messages(self, entity, limit=10):
        return next(history for item, history in self.dialogs if item.entity is entity)


class Audit20261201StrangerScanTests(AgentTestCase):
    def test_the_scan_reads_only_outreach_chats(self) -> None:
        recorded = []

        async def record_incoming(client, name, telegram_id, username, message):
            recorded.append((telegram_id, message.raw_text))

        async def call(func, *args, **kwargs):
            return func(*args, **kwargs)

        api = SimpleNamespace(
            chats=lambda name: {"telegram_user_ids": [11], "recipient_ids": [22], "recipient_usernames": ["late_poster"]},
            OutreachApiError=RuntimeError,
        )
        errors = SimpleNamespace(RPCError=RuntimeError)
        space = worker_functions(api_client=api, errors=errors, call=call, record_incoming=record_incoming)
        client = FakeClient(
            [
                dialog(11, "", [(True, "سلام"), (False, "جواب چت باز")]),
                dialog(22, "", [(True, "P1"), (False, "جواب دیر به پیام اول")]),
                dialog(33, "late_poster", [(True, "P1"), (False, "با یوزرنیم")]),
                dialog(44, "friend", [(True, "خوبی؟"), (False, "پیام شخصی")]),
            ]
        )
        found = asyncio.run(space["scan_dialogs"](client, "fateme"))
        self.assertEqual(found, 3)
        self.assertEqual([text for _id, text in recorded], ["جواب چت باز", "جواب دیر به پیام اول", "با یوزرنیم"])
        self.assertNotIn(44, [telegram_id for telegram_id, _text in recorded])

    def test_a_stranger_posts_nothing_to_the_transcript(self) -> None:
        with patch("outreach.agent.transcript") as told, self.assertLogs("outreach.agent", level="INFO") as logs:
            found = agent.record_inbound("niloofar", 4242, "friend", 5, "پیام شخصی", False)
        self.assertFalse(found.known)
        told.assert_not_called()
        self.assertFalse(OutreachConversation.objects.exists())
        self.assertTrue(any("stranger" in line for line in logs.output))
        self.assertFalse(any("پیام شخصی" in line for line in logs.output))

    def test_a_late_first_reply_still_opens_its_chat(self) -> None:
        found = agent.record_inbound("niloofar", self.message.recipient_telegram_id, "sara_b", 7, "آره هست", False)
        self.assertTrue(found.known)

    def test_the_chats_endpoint_lists_first_message_recipients(self) -> None:
        OutreachMessage.objects.create(
            kind=OutreachKind.S1B, recipient_username="Late_Poster", recipient_telegram_id=555, text="x", token="dd00dd00dd00dd00",
            status=OutreachStatus.SENT, sent_at=timezone.now(), account=self.account,
        )
        got = APIClient().get("/api/outreach/chats/?account=niloofar", HTTP_X_OUTREACH_SECRET=SECRET).json()
        self.assertIn(555, got["recipient_ids"])
        self.assertIn("late_poster", got["recipient_usernames"])
        self.assertIn("telegram_user_ids", got)

    def test_a_refused_photo_does_not_stop_the_catch_up(self) -> None:
        """monis, 2026-12-05 to 12-08: the backend answered `no_listing` for one photo and the account never started."""

        class Refused(Exception):
            pass

        def inbound_photo(turn_id, data):
            raise Refused('{"ok":false,"error":"no_listing"}')

        async def call(func, *args, **kwargs):
            return func(*args, **kwargs)

        async def download_media(message, kind):
            return b"jpg"

        api = SimpleNamespace(inbound=lambda **kwargs: {"want_photo": True, "turn_id": 9}, inbound_photo=inbound_photo, OutreachApiError=Refused)
        space = worker_functions("record_incoming", api_client=api, call=call, media_kind=lambda message: "photo", base64=base64, MAX_PHOTO_BYTES=100)
        message = SimpleNamespace(photo=SimpleNamespace(sizes=[1]), video=None, file=None, id=1, raw_text="", date=None)
        with self.assertLogs("worker-test", level="WARNING"):
            answer = asyncio.run(space["record_incoming"](SimpleNamespace(download_media=download_media), "monis", 11, "", message))
        self.assertEqual(answer["turn_id"], 9)
