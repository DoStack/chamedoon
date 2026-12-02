"""Outreach v2 reply guards from the audit of 2026-12-02 01:15 UTC (conv 111 mahboobehta, conv 114 ManaHakimi)."""

from __future__ import annotations

from datetime import timedelta

from django.test import override_settings
from django.utils import timezone

from home.models import HomeAlert, HomeListing, ListingStatus
from outreach import v2, videos
from outreach.models import OutreachConversation, OutreachKind, OutreachMessage, OutreachStatus, OutreachTurn, TurnDirection, TurnStatus
from tests.test_outreach_housing import person_post_fields
from tests.test_outreach_v2 import V2Case

NL = chr(10)


@override_settings(OUTREACH_V2="replies,matching")
class Audit20261202SeekerTests(V2Case):
    def named_room(self) -> HomeListing:
        room = self.offers([1000])[0]
        HomeListing.objects.filter(pk=room.pk).update(roommate_gender="female", area="Mitte")
        room.refresh_from_db()
        return room

    def test_a_question_about_a_named_listing_is_answered_from_its_row(self) -> None:
        """T702 «اونی که ۱۰۰۰ دلار هست، برای ایرانی هست؟» got the set_alert template (T703)."""
        self.seeker_chat(budget=800)
        room = self.named_room()
        self.reply("سلام", intent="hello")
        conversation = OutreachConversation.objects.get()
        OutreachTurn.objects.create(
            conversation=conversation, direction=TurnDirection.OUT, text="نزدیک‌ترین مورد یه اتاق تو میته با ۱۰۰۰ یورو که فقط برای خانمه.",
            status=TurnStatus.DONE, action="operator", action_detail={"matches": [room.pk]}, created_at=timezone.now(),
        )
        text = self.reply("اونی که ۱۰۰۰ یورو هست، برای ایرانی هست؟", intent="budget", budget=1000)
        first_line = text.split(NL)[0]
        self.assertTrue(first_line.startswith("اون ۱۰۰۰ یورو"), text)
        self.assertIn("ایرانی", first_line)
        self.assertIn("فقط برای خانم‌هاست", first_line)
        self.assertNotIn("زیر", text)
        self.assertIn(f"_l{room.pk}", text)

    def test_a_pointer_re_reads_the_question_it_points_at(self) -> None:
        """T704 «سوالم این هست 👆» after T702."""
        self.seeker_chat(budget=800)
        room = self.named_room()
        self.reply("سلام", intent="hello")
        conversation = OutreachConversation.objects.get()
        OutreachTurn.objects.create(
            conversation=conversation, direction=TurnDirection.OUT, text="یه اتاق تو میته با ۱۰۰۰ یورو هست.", status=TurnStatus.DONE, action="operator",
            action_detail={"matches": [room.pk]},
        )
        self.say("اونی که ۱۰۰۰ یورو هست، برای ایرانی هست؟", 70)
        OutreachTurn.objects.filter(direction=TurnDirection.IN, telegram_message_id=70).update(status=TurnStatus.DONE)
        OutreachTurn.objects.create(conversation=conversation, direction=TurnDirection.OUT, text="الان چیزی ندارم.", status=TurnStatus.DONE, action="set_alert")
        text = self.reply("سوالم این هست 👆", intent="other")
        self.assertTrue(text.startswith("اون ۱۰۰۰ یورو"), text)

    def test_the_alert_confirmation_reads_the_alert_row_in_persian(self) -> None:
        """T705 said «فقط آگهی‌های ونکوور زیر ۸۰۰ دلار» while alert 29 is Metrotown, room, 800."""
        wanted = self.seeker_chat()
        # The wanted post names the area, as conv 111's post named Metrotown: the alert is built from it.
        HomeListing.objects.filter(pk=wanted.pk).update(area="Mitte")
        self.reply("تا ۸۰۰", intent="budget", budget=800)
        text = self.reply("گفتم تا ۸۰۰", intent="budget", budget=800)
        self.assertIn("ثبت شد؛ از این به بعد فقط آگهی‌های اتاق تو میته زیر ۸۰۰ یورو براتون میاد.", text)
        self.assertNotIn("Mitte", text)
        self.assertEqual(v2.place_name("Metrotown"), "متروتان")


class Audit20261202VideoTests(V2Case):
    def test_no_video_while_their_last_message_is_a_question(self) -> None:
        """T706: the video went at 21:05 after two wrong answers to a question."""
        self.reply("بله موجوده", intent="available")
        conversation = OutreachConversation.objects.get()
        self.assertFalse(videos._asked_last(conversation))
        OutreachTurn.objects.create(conversation=conversation, direction=TurnDirection.IN, text="برای ایرانی هست؟", status=TurnStatus.DONE, telegram_message_id=900)
        self.assertTrue(videos._asked_last(conversation))


@override_settings(OUTREACH_V2="replies")
class Audit20261202OwnerTests(V2Case):
    def test_i_do_not_know_chamedoon_send_the_link(self) -> None:
        """T697 «با سایت چمدون آشنا نیستم. میشه خواهش کنم لینک رو بفرستین؟» got the photo ask again (T698)."""
        self.message.text = "سلام وقت بخیر" + NL + "آگهی اتاق‌تون تو برلین رو رایگان گذاشتیم تو چمدون، فقط عکس نداره." + NL + "اگه چند تا عکس همین‌جا بفرستید، خودم اضافه می‌کنم."
        self.message.save()
        burst = NL.join(["سلام خانم مونس عزیز", "ممنون از پیغامتون و اینکه زحمت آپلود آگهی رو کشیدین.", "من با سایت چمدون آشنا نیستم. میشه خواهش کنم لینک رو بفرستین؟", "ممنون"])
        text = self.reply(burst, intent="hello")
        self.assertIn("چمدون یه اپ رایگان توی تلگرامه", text)
        self.assertIn("startapp=", text)
        self.assertEqual(text.count("خواهش می‌کنم"), 1)
        self.assertNotIn("عکس", text)
