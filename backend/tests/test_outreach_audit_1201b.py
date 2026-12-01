"""Audit 2026-12-01 19:15 UTC: #750 six Berlin districts, #749 a post with no place, #747 an apartment called «اتاق»,
#743 a locked text that a human claim re-rendered (rule 208)."""

from __future__ import annotations

from django.utils import timezone

from home.models import HomeArea, HomeListing, HomePost
from outreach import housing, kindcheck
from outreach.models import OutreachKind, OutreachMessage, OutreachStatus
from outreach.services import claim_next_message
from tests.test_outreach_agent import AgentTestCase

P174656 = '📍 #لیزترنسفر  #فوری #پروموشن\n\n🏠 واگذاری لیز یک آپارتمان  یک\u200cخوابه در داون\u200cتاون مونترال با پروموشن ویژه\u200cی ماه ژانویه\nلیز قدیمی با اجاره\u200cی فوق\u200cالعاده\u200cی ۱۲۸۰ با احتساب پروموشن! \n\n✅ اجاره به\u200cصورت All-Inclusive شامل اینترنت پرسرعت نامحدود، آب، برق و گاز\n✅ آپارتمان دارای یک اتاق\u200cخواب بزرگ مجزا، لیوینگ\u200cروم بزرگ و نورگیر و تراس اختصاصی\n✅ واحد دارای سه کمد دیواری بسیار جادار\n✅ ساختمان بسیار آرام، لاندری در طبقه همکف\n✅ آشپزخانه مجهز به یخچال، اجاق گاز، مایکروفر\n✅ محله\u200cی بسیار آرام و زیبا\n✅ ساختمان دارای کانسیرج شبانه، میل باکس، garbage disposal.\n📍 موقعیت مکانی عالی:\n- ۵دقیقه پیاده تا دانشگاه  uqam\n-10 دقیقه پیاده تا دانشگاه مک گیل\n- ۵ دقیقه پیاده تا مترو Place-des-Arts\n- ۲ دقیقه پیاده تا فروشگاه\u200cهای Metro و Provigo\n- دسترسی آسان به خطوط اتوبوس ۲۴، ۸۰ و سایر خطوط\n\n📅 تاریخ شروع: ۱ ژانویه 2027\n📅 اعتبار لیز: تا ۳۱ آگوست ۲۰۲۷، با امکان تمدید\n📍 آدرس: 3601 Saint-Famille, Montréal, H2X 2L6\n✅ هزینه انتقال لیز بر عهده مستأجر جدید نیست.\n📩 برای اطلاعات بیشتر یا هماهنگی بازدید، لطفاً پیام خصوصی ارسال کنید.'
P175285 = 'سلام وقت همگی بخیر 🌸\n\nدنبال یه استودیو یا آپارتمان یک\u200cنفره\u200cی مبله توی برلین هستم:\n\n🏠 مبله، برای یک نفر\n💶 تا سقف ۸۰۰ یورو با همه\u200cی هزینه\u200cها (Warmmiete)\n📅 از ۱ فوریه ۲۰۲۷، ترجیحاً بلندمدت\n📍 ترجیحاً Charlottenburg، Moabit، Wedding، Spandau، Schöneberg یا Steglitz. هر جای دیگه هم که دسترسی خوبی به TU Berlin داشته باشه اوکیه\n📝 امکان Anmeldung برام مهمه\n\nاز فوریه به\u200cعنوان پژوهشگر توی TU Berlin کار رو شروع می\u200cکنم. آدم آروم و تمیزی\u200cام و غیرسیگاری هستم 🙏\n\nاگه موردی سراغ دارید، یا کسی رو می\u200cشناسید که خونه\u200cش رو واگذار می\u200cکنه، ممنون می\u200cشم پیام بدید 💛'
BERLIN = ["Charlottenburg", "Moabit", "Wedding", "Spandau", "Schöneberg", "Steglitz"]


class Audit20261201PlacesKindCheckTests(AgentTestCase):
    def row(self, text: str, **extra) -> OutreachMessage:
        HomePost.objects.filter(pk=self.ad.post_id).update(text=text)
        listing = HomeListing.objects.select_related("post").get(pk=self.ad.pk)
        return OutreachMessage(kind=OutreachKind.S2, listing=listing, text="x", extra=extra)

    def test_750_districts_of_one_named_city_are_one_place(self) -> None:
        for name in BERLIN:
            HomeArea.objects.get_or_create(country="DE", city="Berlin", canonical=name.lower().replace("ö", "o"), defaults={"fa": "", "aliases": name})
        HomeListing.objects.filter(pk=self.ad.pk).update(city="Berlin", country="DE", home_area=None)
        message = self.row(P175285, post_places=5, post_names=BERLIN, post_sure=True)
        self.assertTrue(kindcheck.clear(message))
        other = self.row(P175285, post_places=2, post_names=["Charlottenburg", "Potsdam"], post_sure=True)
        self.assertFalse(kindcheck.clear(other))

    def test_749_a_post_with_no_place_takes_the_group_city(self) -> None:
        message = self.row("دوستان استودیو با اجاره بسیار مطلوب موجود میباشد لطفا پیام خصوصی بدهید", post_places=0, post_names=[], post_sure=False)
        self.assertTrue(kindcheck.clear(message))



class Audit20261201UnitWordTests(AgentTestCase):
    def test_747_an_apartment_headline_is_never_a_room(self) -> None:
        HomePost.objects.filter(pk=self.ad.post_id).update(text=P174656)
        HomeListing.objects.filter(pk=self.ad.pk).update(property_type="apartment", rooms=1, country="CA", city="Montreal", rental_mode="lease_transfer")
        listing = HomeListing.objects.select_related("post").get(pk=self.ad.pk)
        self.assertNotEqual(housing._type_word(listing), "اتاق")
        self.assertTrue(housing.own_unit_headline(P174656))
        self.assertFalse(housing.own_unit_headline("اجاره اتاق در آپارتمان دو خوابه"))


class Audit20261201HumanClaimLockTests(AgentTestCase):
    def test_743_a_human_claim_keeps_a_locked_text(self) -> None:
        locked = "سلام وقت بخیر، آگهی استودیوی اشتراکی‌تون تو نورث یورک رو تو اپ چمدون گذاشتیم، فقط عکس نداره؛ آگهی‌های عکس‌دار معمولاً خیلی بیشتر پیام می‌گیرن.\nاز تیم چمدونم. اگه چند تا عکس همین‌جا بفرستید، خودم اضافه می‌کنم."
        listing = self.listing()
        row = OutreachMessage.objects.create(
            kind=OutreachKind.P1, variant="photo", recipient_username="zohremoradiii", listing=listing, country=listing.country, city=listing.city,
            text=locked, token="ee00ee00ee00ee00", status=OutreachStatus.QUEUED, source_at=timezone.now(), extra={"text_locked": True},
        )
        claimed, _reason = claim_next_message(timezone.now(), human=True)
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.pk, row.pk)
        row.refresh_from_db()
        self.assertEqual(row.text, locked)
