"""Forward scan: read-only look at the groups the reader account is already in for forwards of our channel posts."""

from __future__ import annotations

from datetime import timedelta
from io import StringIO
from types import SimpleNamespace

from django.test import TestCase
from django.utils import timezone

from adminyar import forwards
from adminyar.management.commands import tg_archive
from adminyar.models import ForwardLog, TargetGroup
from home.models import HomeChannel


def channel() -> HomeChannel:
    obj, _ = HomeChannel.objects.update_or_create(country="DE", city="Hamburg", defaults={"username": "chamedoon_hamburg_khane", "chat_id": -100555})
    return obj


class Loop:
    """What the command needs from the Telethon loop: run a coroutine-like value, return it."""

    def run_until_complete(self, value):
        return value


def command(dialogs, messages_of, *, dry=False) -> tg_archive.Command:
    cmd = tg_archive.Command(stdout=StringIO(), stderr=StringIO())
    cmd.dry = dry
    cmd.counts = {"errors": 0}
    cmd.run = lambda value: value  # type: ignore[method-assign]  # no pause, no loop
    cmd.client = SimpleNamespace(get_dialogs=lambda limit: dialogs, get_messages=lambda entity, limit: messages_of(entity))
    return cmd


def dialog(name="Hamburg group", *, group=True, age_hours=1, uid=900, username="hamgroup"):
    return SimpleNamespace(is_group=group, date=timezone.now() - timedelta(hours=age_hours), entity=SimpleNamespace(id=uid, username=username), name=name, id=uid)


def forward(message_id, peer=555, post=42, age_hours=2):
    return SimpleNamespace(id=message_id, date=timezone.now() - timedelta(hours=age_hours), fwd_from=SimpleNamespace(from_id=SimpleNamespace(channel_id=peer), channel_post=post))


class RecordScannedTests(TestCase):
    def test_new_group_row_and_one_forward_once(self):
        ch = channel()
        args = dict(username="HamGroup", chat_id=900, title="Hamburg group", message_id=7, posted_at=timezone.now(), channel=ch, channel_post=42)
        self.assertTrue(forwards.record_scanned(**args))
        self.assertFalse(forwards.record_scanned(**args))
        self.assertEqual(TargetGroup.objects.count(), 1)
        row = ForwardLog.objects.get()
        self.assertEqual((row.source, row.account, row.channel_message_id), ("agent", "scan", 42))
        # the same group found by chat id only, or by another letter case, is the same group
        self.assertTrue(forwards.record_scanned(**{**args, "username": "", "message_id": 8}))
        self.assertTrue(forwards.record_scanned(**{**args, "username": "hamgroup", "chat_id": None, "message_id": 9}))
        self.assertEqual(TargetGroup.objects.count(), 1)


class ScanTests(TestCase):
    def test_forwards_of_our_channels_are_recorded_others_ignored(self):
        channel()
        mine, other, old, plain = forward(1), forward(2, peer=999), forward(3, age_hours=24 * 9), SimpleNamespace(id=4, date=timezone.now(), fwd_from=None)
        cmd = command([dialog(), dialog("A channel", group=False, uid=901), dialog("Old chat", age_hours=24 * 30, uid=902)], lambda entity: [mine, other, old, plain])
        cmd.scan_forwards()
        self.assertEqual(ForwardLog.objects.count(), 1)
        self.assertEqual(cmd.counts["scanned"], 1)
        cmd.scan_forwards()  # a second pass finds the same message: nothing new
        self.assertEqual(ForwardLog.objects.count(), 1)

    def test_dry_run_writes_nothing(self):
        channel()
        cmd = command([dialog()], lambda entity: [forward(1)], dry=True)
        cmd.scan_forwards()
        self.assertEqual(ForwardLog.objects.count(), 0)

    def test_one_unreadable_group_does_not_stop_the_scan_flood_does(self):
        channel()

        def messages(entity):
            if entity.id == 900:
                raise ValueError("private")
            return [forward(5)]

        cmd = command([dialog(uid=900), dialog("Second", uid=901, username="second")], messages)
        cmd.scan_forwards()
        self.assertEqual((cmd.counts["errors"], ForwardLog.objects.count()), (1, 1))

        def flood(entity):
            raise tg_archive.Flood(30)

        with self.assertRaises(tg_archive.Flood):
            command([dialog()], flood).scan_forwards()

    def test_no_channels_no_calls(self):
        HomeChannel.objects.all().update(chat_id=None)
        cmd = command([dialog()], lambda entity: 1 / 0)
        cmd.scan_forwards()
        self.assertEqual(ForwardLog.objects.count(), 0)
