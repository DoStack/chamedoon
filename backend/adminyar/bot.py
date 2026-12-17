"""@Chamedoon_adminyar_bot: one update in, replies out. Separate token and process from the housing bot (home/bot.py).

Only whitelisted ids get any answer. State (what the bot waits for from each user) lives in memory: a restart
returns everyone to the menu, which is harmless.
"""

from __future__ import annotations

import logging
import urllib.request

from django.utils import timezone

from adminyar import attribution, conf, forwards, homeposts, listings, posts, report, tasks
from adminyar.models import AdminRole, AdminUser, AuditLog, TargetGroup
from home.models import HomeChannel
from home.bot import BotError, call
from home.models import HomeListing

logger = logging.getLogger("adminyar")

NEXT_PERSON = "📨 نفر بعدی"
PHOTOS = "📷 عکس آگهی"
LISTINGS = "🏠 آگهی‌های یک نفر"
LIMITED = "⛔ اکانت محدود شد"
MY_DAY = "📊 امروز من"
READY = "📚 پست‌های آماده"
FORWARD = "📌 فوروارد در گروه"

MENU_ROWS = [[NEXT_PERSON, READY], [FORWARD, MY_DAY], [PHOTOS, LISTINGS], [LIMITED]]
KEYBOARD = {"keyboard": [[{"text": label} for label in row] for row in MENU_ROWS], "resize_keyboard": True, "is_persistent": True}

T_HELLO = "سلام {name}. از منوی پایین کار را انتخاب کنید."
T_ASK_USERNAME = "آیدی تلگرام صاحب آگهی را بفرستید (مثلا @username)."
T_BAD_USERNAME = "این آیدی معتبر نیست. یک آیدی مثل @username بفرستید."
T_NONE = "برای {u} آگهی‌ای پیدا نشد."
T_NONE_PHOTOS = "برای {u} آگهی‌ای پیدا نشد. لینک پست آگهی را بفرستید (مثلا https://t.me/channel/123)."
T_LINK_NOT_FOUND = "آگهی این لینک پیدا نشد. لینک را بررسی کنید یا از منو دوباره شروع کنید."
T_PICK = "کدام آگهی؟"
T_SEND_PHOTOS = "عکس‌های آگهی «{t}» را بفرستید. وقتی تمام شد، از منو کار بعدی را بزنید."
T_PHOTO_RESULT = {
    "ok": "عکس ثبت شد. این آگهی حالا {n} عکس دارد.",
    "full": "این آگهی به سقف ۱۰ عکس رسیده است.",
    "too_big": "این فایل خیلی بزرگ است یا دریافت نشد.",
    "bad_image": "این فایل عکس نیست.",
    "no_storage": "ذخیره عکس فعلا در دسترس نیست. به محمد خبر بدهید.",
    "failed": "ذخیره عکس نشد. دوباره بفرستید.",
}
T_PHOTO_FIRST = "اول از منو «عکس آگهی» را بزنید و آگهی را انتخاب کنید."
T_USE_MENU = "از دکمه‌های منو استفاده کنید."
T_TEAM_ONLY = "این کار فقط از اکانت‌های تیم انجام می‌شود."
T_CARD = "نفر بعدی: @{u}\nشهر: {city}\n\nاین متن را برایش بفرستید:\n\n{text}\n\nبعد از ارسال، نتیجه را بزنید."
T_SOON_NEXT = "نفر بعدی چند دقیقه دیگر آماده می‌شود. دوباره «نفر بعدی» را بزنید."
T_RESULT = {
    "sent": "ثبت شد: ارسال شد.",
    "flood": "ثبت شد: PEER_FLOOD. ایجنت روی این اکانت پیام اول نمی‌فرستد. شما ادامه بدهید.",
    "notfound": "ثبت شد: کاربر پیدا نشد.",
    "blocked": "ثبت شد: ارسال ممکن نبود.",
}
T_REMIND = "یادآوری: نتیجه پیام به @{u} هنوز ثبت نشده. اگر فرستادید «ارسال شد» را بزنید. اگر تا چند ساعت دیگر ثبت نشود، این نفر به عنوان پیام‌گرفته حساب می‌شود و دیگر به کسی داده نمی‌شود."
T_GONE = "این کار قبلا ثبت شده یا منقضی شده است."
T_LIMITED = "ثبت شد. ایجنت تا {until} از این اکانت پیام اول نمی‌فرستد. شما ادامه بدهید."
T_MY_DAY = "۲۴ ساعت گذشته روی این اکانت:\nارسال شما: {human}\nارسال ایجنت: {agent}"
T_READY_CATEGORY = "کدام دسته؟"
T_READY_PLACE = "کدام شهر؟"
T_READY_NONE = "هنوز پستی در این دسته منتشر نشده."
T_READY_GONE = "این پست دیگر در دسترس نیست. از منو دوباره شروع کنید."
T_READY_FWD_FAIL = "فوروارد از کانال نشد. از لینک بالا پست را باز کنید و از همان‌جا فوروارد کنید."
T_FWD_GROUP = "کدوم گروه؟ از دکمه‌ها انتخاب کنید، یا آیدی یا لینک گروه جدید را بفرستید (مثلا @group یا t.me/group)."
T_FWD_BAD_GROUP = "این آیدی یا لینک گروه نیست. مثل @group یا t.me/group بفرستید. برای گروه خصوصی، لینک یک پیام همان گروه را بفرستید."
T_FWD_CITY = "این گروه بیشتر برای کدوم شهر است؟ پست‌های کانال همان شهر را آنجا فوروارد می‌کنیم."
T_FWD_CARD = (
    "گروه: {group}\n\n"
    "۱. یک پست از کانال {place} را در این گروه فوروارد کنید (از «📚 پست‌های آماده» یا مستقیم از کانال). فقط فوروارد، بدون هیچ متنی کنارش.\n"
    "۲. بعد از ارسال، روی پیام فورواردشده در گروه نگه دارید، Copy Link را بزنید و لینک را همین‌جا بفرستید."
)
T_FWD_BUSY = "\n\n⏳ {ago} پیش پستی از همین کانال در {other} فوروارد شده. اگر می‌شود، {left} دیگر یا برای گروه شهر دیگری بفرستید؛ وگرنه نتیجه این دو گروه از هم جدا نمی‌شود."
T_FWD_BAD_LINK = "این لینک پیام نیست. روی پیام فورواردشده در گروه نگه دارید، Copy Link را بزنید و همان را بفرستید (مثل t.me/group/123)."
T_FWD_OTHER_GROUP = "این لینک مال گروه دیگری است ({got}). اگر در آن گروه فوروارد کردید، اول از «📌 فوروارد در گروه» همان گروه را انتخاب کنید."
T_FWD_DONE = "✅ ثبت شد · {group}\nفردا نتیجه را برایتان می‌فرستم: پیام هنوز هست یا نه، ویوی پست چقدر رفت بالا، و حدود چند نفر بعدش آمدند."
T_FWD_AGAIN = "این فوروارد قبلا ثبت شده بود. ✅"
T_FWD_NO_CHANNEL = "کانال‌های شهر هنوز تنظیم نشده‌اند. به محمد خبر بدهید."
B_SEND_ME = "📤 بفرست برای من"
B_OPEN = "🔗 باز کردن در کانال"
RESULT_BUTTONS = [("sent", "ارسال شد"), ("flood", "PEER_FLOOD"), ("notfound", "پیدا نشد"), ("blocked", "بلاک / خطا")]


class Bot:
    def __init__(self, token: str, api=None, fetch=None):
        self.token = token
        self.api = api or (lambda method, payload: call(method, payload, token=token, timeout=45))
        self.fetch = fetch or self._download
        self.state: dict[int, dict] = {}

    # --- Telegram helpers -------------------------------------------------
    def send(self, chat_id: int, text: str, markup: dict | None = None) -> None:
        self.api("sendMessage", {"chat_id": chat_id, "text": text, "disable_web_page_preview": True, "reply_markup": markup or KEYBOARD})

    def _download(self, file_id: str) -> bytes | None:
        try:
            info = self.api("getFile", {"file_id": file_id})
            path = (info or {}).get("file_path")
            if not path or int(info.get("file_size") or 0) > listings.MAX_PHOTO_BYTES:
                return None
            with urllib.request.urlopen(f"https://api.telegram.org/file/bot{self.token}/{path}", timeout=30) as response:
                data = response.read(listings.MAX_PHOTO_BYTES + 1)
            return data if len(data) <= listings.MAX_PHOTO_BYTES else None
        except (BotError, OSError, ValueError):
            return None

    # --- access -----------------------------------------------------------
    def admin_for(self, user: dict) -> AdminUser | None:
        """The AdminUser of an allowed id (created on first contact), or None: no answer at all."""
        user_id = int(user.get("id") or 0)
        if user_id not in conf.allowed_ids():
            return None
        team = conf.TEAM_ACCOUNTS.get(user_id)
        defaults = {
            "name": team[1] if team else (user.get("first_name") or "")[:64],
            "role": AdminRole.OWNER if user_id in conf.owner_ids() else AdminRole.ADMIN,
            "team_account": team[0] if team else "",
        }
        admin, _ = AdminUser.objects.get_or_create(telegram_user_id=user_id, defaults=defaults)
        if not admin.active:
            return None
        admin.last_seen = timezone.now()
        admin.save(update_fields=["last_seen"])
        return admin

    def log(self, admin: AdminUser, action: str, args: dict | None = None, result: str = "") -> None:
        AuditLog.objects.create(telegram_user_id=admin.telegram_user_id, admin_user=admin, action=action, args=args or {}, result=result[:255])

    # --- dispatch ---------------------------------------------------------
    def handle(self, update: dict) -> None:
        message = update.get("message")
        callback = update.get("callback_query")
        user = (message or callback or {}).get("from") or {}
        admin = self.admin_for(user)
        if admin is None:
            return
        if callback:
            self.on_callback(admin, callback)
        elif message and (message.get("chat") or {}).get("type") == "private":
            self.on_message(admin, message)

    def on_message(self, admin: AdminUser, message: dict) -> None:
        chat = message["chat"]["id"]
        uid = admin.telegram_user_id
        text = (message.get("text") or "").strip()
        if text.startswith("/start") or text == "/menu":
            self.state.pop(uid, None)
            self.log(admin, "start")
            self.send(chat, T_HELLO.format(name=admin.name).replace("  ", " "))
            return
        if text == NEXT_PERSON:
            self.state.pop(uid, None)
            self.next_person(admin, chat)
            return
        if text == LIMITED:
            self.state.pop(uid, None)
            self.limited(admin, chat)
            return
        if text == MY_DAY:
            self.state.pop(uid, None)
            self.my_day(admin, chat)
            return
        if text == READY:
            self.state.pop(uid, None)
            self.ready_categories(admin, chat)
            return
        if text == FORWARD:
            self.state.pop(uid, None)
            self.fwd_start(admin, chat)
            return
        if text.split()[:1] == ["/groups"] and admin.role == AdminRole.OWNER:
            self.state.pop(uid, None)
            period = (text.split() + ["w"])[1][:1]
            self.log(admin, "groups_report", {"period": period})
            self.send_html(chat, report.groups_card(period))
            return
        if text in (LISTINGS, PHOTOS):
            mode = "listings" if text == LISTINGS else "photos"
            self.state[uid] = {"wait": f"{mode}_username"}
            self.log(admin, f"{mode}_open")
            self.send(chat, T_ASK_USERNAME)
            return
        document = message.get("document") or {}
        if message.get("photo") or str(document.get("mime_type") or "").startswith("image/"):
            self.on_photo(admin, chat, message)
            return
        wait = self.state.get(uid, {}).get("wait")
        if wait == "listings_username":
            self.show_listings(admin, chat, text)
        elif wait == "photos_username":
            self.pick_listing(admin, chat, text)
        elif wait == "photos_link":
            self.from_link(admin, chat, text)
        elif wait == "fwd_group":
            self.fwd_group_text(admin, chat, text)
        elif wait == "fwd_link":
            self.fwd_link(admin, chat, text)
        else:
            self.send(chat, T_USE_MENU)

    # --- listings -----------------------------------------------------------
    def show_listings(self, admin: AdminUser, chat: int, text: str) -> None:
        username = listings.clean_username(text)
        if not username:
            self.send(chat, T_BAD_USERNAME)
            return
        found = listings.for_username(username)
        self.state.pop(admin.telegram_user_id, None)
        self.log(admin, "listings", {"username": username}, f"{len(found)} found")
        if not found:
            self.send(chat, T_NONE.format(u=f"@{username}"))
            return
        lines = [f"آگهی‌های @{username}:"]
        for index, item in enumerate(found, 1):
            lines.append(f"\n{index}. {listings.title(item)}\nشهر: {item.city or '-'} | قیمت: {listings.price(item)}\n{attribution.listing_link(admin, item)}")
        self.send(chat, "\n".join(lines))

    # --- photos ------------------------------------------------------------
    def pick_listing(self, admin: AdminUser, chat: int, text: str) -> None:
        username = listings.clean_username(text)
        if not username:
            self.send(chat, T_BAD_USERNAME)
            return
        found = listings.for_username(username)
        self.log(admin, "photos_lookup", {"username": username}, f"{len(found)} found")
        if not found:
            self.state[admin.telegram_user_id] = {"wait": "photos_link"}
            self.send(chat, T_NONE_PHOTOS.format(u=f"@{username}"))
        elif len(found) == 1:
            self.start_photos(admin, chat, found[0])
        else:
            rows = [
                [{"text": f"{listings.title(item)[:28]} | {item.city or '-'} | {listings.price(item)} | {item.last_seen:%Y-%m-%d}", "callback_data": f"ph:{item.pk}"}]
                for item in found
            ]
            self.state[admin.telegram_user_id] = {"wait": "photos_pick", "ids": [item.pk for item in found]}
            self.send(chat, T_PICK, {"inline_keyboard": rows})

    def from_link(self, admin: AdminUser, chat: int, text: str) -> None:
        listing = listings.from_post_link(text)
        self.log(admin, "photos_link", {"link": text[:200]}, f"listing {listing.pk}" if listing else "not found")
        if listing is None:
            self.send(chat, T_LINK_NOT_FOUND)
            return
        self.start_photos(admin, chat, listing)

    def start_photos(self, admin: AdminUser, chat: int, listing: HomeListing) -> None:
        self.state[admin.telegram_user_id] = {"wait": "photos", "listing": listing.pk}
        self.log(admin, "photos_target", {"listing": listing.pk})
        self.send(chat, T_SEND_PHOTOS.format(t=listings.title(listing)))

    def on_callback(self, admin: AdminUser, callback: dict) -> None:
        data = callback.get("data") or ""
        try:
            self.api("answerCallbackQuery", {"callback_query_id": callback.get("id")})
        except BotError:
            pass
        chat = ((callback.get("message") or {}).get("chat") or {}).get("id") or admin.telegram_user_id
        if data.startswith("r:"):
            self.on_result(admin, chat, data)
            return
        if data.startswith("pc:") or data.startswith("pp:") or data.startswith("pf:"):
            self.on_ready(admin, chat, data)
            return
        if data.startswith("fg:") or data.startswith("fc:"):
            self.on_fwd(admin, chat, data)
            return
        if data.startswith("hp:"):
            homeposts.on_callback(self, admin, chat, data)
            return
        if not data.startswith("ph:"):
            return
        pk = int(data[3:]) if data[3:].isdigit() else 0
        if pk not in self.state.get(admin.telegram_user_id, {}).get("ids", []):
            self.log(admin, "photos_pick", {"listing": pk}, "stale")
            self.send(chat, T_PHOTO_FIRST)
            return
        listing = HomeListing.objects.filter(pk=pk).first()
        if listing:
            self.start_photos(admin, chat, listing)

    def on_photo(self, admin: AdminUser, chat: int, message: dict) -> None:
        state = self.state.get(admin.telegram_user_id, {})
        if state.get("wait") != "photos":
            self.log(admin, "photo_attach", result="no target")
            self.send(chat, T_PHOTO_FIRST)
            return
        listing = HomeListing.objects.filter(pk=state["listing"]).select_related("post__source").first()
        file_id = message["photo"][-1]["file_id"] if message.get("photo") else message["document"]["file_id"]
        data = self.fetch(file_id) if listing else None
        if listing is None:
            result = "failed"
        elif not data:
            result = "too_big"
        else:
            result = listings.store_photo(listing, data)
        self.log(admin, "photo_attach", {"listing": state["listing"]}, result)
        if listing:
            listing.post.refresh_from_db(fields=["photo_count"])
        self.send(chat, T_PHOTO_RESULT[result].format(n=listing.post.photo_count if listing else 0))

    # --- ready posts (never posts to a channel or group; forwards only to the admin's own chat) ----------
    def ready_categories(self, admin: AdminUser, chat: int) -> None:
        self.log(admin, "ready_open")
        buttons = [{"text": f"{icon} {name}", "callback_data": f"pc:{code}"} for code, icon, name in posts.CATEGORIES]
        rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
        self.send(chat, T_READY_CATEGORY, {"inline_keyboard": rows})

    def on_ready(self, admin: AdminUser, chat: int, data: str) -> None:
        kind, _, rest = data.partition(":")
        if kind == "pc":
            found = posts.channels(rest)
            self.log(admin, "ready_category", {"category": rest}, f"{len(found)} channels")
            if not found:
                self.send(chat, T_READY_NONE)
                return
            buttons = [{"text": posts.place(c), "callback_data": f"pp:{rest}:{c.pk}"} for c in found]
            self.send(chat, T_READY_PLACE, {"inline_keyboard": [buttons[i : i + 3] for i in range(0, len(buttons), 3)]})
        elif kind == "pp":
            category, _, channel_id = rest.partition(":")
            found = posts.for_channel(category, int(channel_id)) if channel_id.isdigit() else []
            self.log(admin, "ready_place", {"category": category, "channel": channel_id}, f"{len(found)} posts")
            if not found:
                self.send(chat, T_READY_NONE)
                return
            for item in found:
                markup = {"inline_keyboard": [[{"text": B_SEND_ME, "callback_data": f"pf:{item.ref}"}, {"text": B_OPEN, "url": item.link}]]}
                self.send(chat, posts.card(item, invite=attribution.invite_link(admin, item.channel)), markup)
        elif kind == "pf":
            item = posts.by_ref(rest)
            if item is None:
                self.log(admin, "ready_forward", {"ref": rest}, "gone")
                self.send(chat, T_READY_GONE)
                return
            try:
                self.api("forwardMessages", {"chat_id": chat, "from_chat_id": item.channel.target(), "message_ids": item.message_ids})
            except BotError as exc:
                self.log(admin, "ready_forward", {"ref": rest, "link": item.link}, f"failed: {exc.description}"[:255])
                self.send(chat, T_READY_FWD_FAIL)
                return
            self.log(admin, "ready_forward", {"ref": rest, "link": item.link}, "forwarded")

    # --- forwards into outside groups (adminyar.forwards) ------------------------
    def send_html(self, chat_id: int, text: str, markup: dict | None = None) -> None:
        self.api("sendMessage", {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True, "reply_markup": markup or KEYBOARD})

    def fwd_start(self, admin: AdminUser, chat: int) -> None:
        self.log(admin, "fwd_open")
        self.state[admin.telegram_user_id] = {"wait": "fwd_group"}
        rows = [[{"text": f"{g.label} · {posts.place(g.channel)}"[:60], "callback_data": f"fg:{g.pk}"}] for g in forwards.recent_groups()]
        self.send(chat, T_FWD_GROUP, {"inline_keyboard": rows} if rows else None)

    def fwd_group_text(self, admin: AdminUser, chat: int, text: str) -> None:
        ref = forwards.parse_group(text)
        if ref is None:
            self.send(chat, T_FWD_BAD_GROUP)
            return
        group = forwards.find_group(ref)
        if group:
            self.fwd_card(admin, chat, group)
            return
        channels = list(HomeChannel.objects.filter(enabled=True).exclude(username="").order_by("country", "city"))
        if not channels:
            self.send(chat, T_FWD_NO_CHANNEL)
            return
        self.state[admin.telegram_user_id] = {"wait": "fwd_city", "username": ref.username, "chat_id": ref.chat_id}
        buttons = [{"text": posts.place(c), "callback_data": f"fc:{c.pk}"} for c in channels]
        self.send(chat, T_FWD_CITY, {"inline_keyboard": [buttons[i : i + 3] for i in range(0, len(buttons), 3)]})

    def on_fwd(self, admin: AdminUser, chat: int, data: str) -> None:
        kind, _, rest = data.partition(":")
        if not rest.isdigit():
            return
        if kind == "fg":
            group = TargetGroup.objects.select_related("channel").filter(pk=int(rest)).first()
            if group is None:
                self.send(chat, T_GONE)
                return
            self.fwd_card(admin, chat, group)
            return
        state = self.state.get(admin.telegram_user_id, {})
        channel = HomeChannel.objects.filter(pk=int(rest)).first()
        if state.get("wait") != "fwd_city" or channel is None:
            self.send(chat, T_GONE)
            return
        ref = forwards.MessageRef(username=state.get("username") or "", chat_id=state.get("chat_id"))
        group = forwards.create_group(ref, channel, admin)
        self.log(admin, "fwd_group_new", {"group": group.pk, "username": group.username, "chat_id": group.chat_id})
        self.fwd_card(admin, chat, group)

    def fwd_card(self, admin: AdminUser, chat: int, group: TargetGroup) -> None:
        import html

        self.state[admin.telegram_user_id] = {"wait": "fwd_link", "group": group.pk}
        self.log(admin, "fwd_card", {"group": group.pk})
        text = T_FWD_CARD.format(group=html.escape(group.label), place=html.escape(posts.place(group.channel)))
        busy = forwards.recent_forward(group.channel)
        if busy and busy.group_id != group.pk:
            ago = timezone.now() - busy.posted_at
            left = forwards.SPACING - ago
            text += T_FWD_BUSY.format(ago=self._span(ago), other=html.escape(busy.group.label), left=self._span(left))
        self.send_html(chat, text)

    @staticmethod
    def _span(delta) -> str:
        minutes = max(1, int(delta.total_seconds() // 60))
        return f"{posts.fa(minutes // 60)} ساعت" if minutes >= 60 else f"{posts.fa(minutes)} دقیقه"

    def fwd_link(self, admin: AdminUser, chat: int, text: str) -> None:
        state = self.state.get(admin.telegram_user_id, {})
        group = TargetGroup.objects.filter(pk=state.get("group")).first()
        ref = forwards.parse_message_link(text)
        if group is None:
            self.send(chat, T_GONE)
            return
        if ref is None:
            self.send(chat, T_FWD_BAD_LINK)
            return
        if group.username and ref.username and ref.username.lower() != group.username.lower():
            self.send(chat, T_FWD_OTHER_GROUP.format(got="@" + ref.username))
            return
        if ref.chat_id and group.chat_id and ref.chat_id != group.chat_id:
            self.send(chat, T_FWD_OTHER_GROUP.format(got=f"c/{ref.chat_id}"))
            return
        if ref.chat_id and not group.chat_id:
            group.chat_id = ref.chat_id
            group.save(update_fields=["chat_id"])
        row, created = forwards.record_forward(group, ref.message_id, admin)
        self.log(admin, "fwd_logged", {"group": group.pk, "message": ref.message_id}, "new" if created else "again")
        self.state.pop(admin.telegram_user_id, None)
        self.send(chat, T_FWD_DONE.format(group=group.label) if created else T_FWD_AGAIN)

    # --- next person / result / limited / my day ---------------------------
    def _local(self, when) -> str:
        return timezone.localtime(when, tasks.LOCAL).strftime("%Y-%m-%d %H:%M") + " (تورنتو)" if when else "-"

    def next_person(self, admin: AdminUser, chat: int) -> None:
        account = admin.team_account
        if not account:
            self.log(admin, "next_person", result="not a team account")
            self.send(chat, T_TEAM_ONLY)
            return
        message = tasks.open_claim(account)
        reason = ""
        if message is None:
            message, reason = tasks.claim(account)
        if message is None:
            self.log(admin, "next_person", {"account": account}, reason)
            self.send(chat, T_SOON_NEXT)
            return
        self.log(admin, "next_person", {"account": account, "message": message.pk, "username": message.recipient_username}, "claimed")
        buttons = {"inline_keyboard": [[{"text": label, "callback_data": f"r:{message.pk}:{code}"} for code, label in RESULT_BUTTONS[:2]], [{"text": label, "callback_data": f"r:{message.pk}:{code}"} for code, label in RESULT_BUTTONS[2:]]]}
        status = tasks.account_status(account)
        card = T_CARD.format(u=message.recipient_username, city=message.city or "-", text=message.text)
        self.send(chat, (status + "\n\n" + card) if status else card, buttons)

    def on_result(self, admin: AdminUser, chat: int, data: str) -> None:
        parts = data.split(":")
        if len(parts) != 3 or not parts[1].isdigit() or not admin.team_account:
            return
        result = tasks.report(int(parts[1]), admin.team_account, parts[2])
        self.log(admin, "result", {"message": int(parts[1]), "outcome": parts[2]}, result)
        if result != "ok":
            self.send(chat, T_GONE)
            return
        self.send(chat, T_RESULT[parts[2]])
        self.next_person(admin, chat)

    def limited(self, admin: AdminUser, chat: int) -> None:
        if not admin.team_account:
            self.send(chat, T_TEAM_ONLY)
            return
        until = tasks.mark_limited(admin.team_account)
        self.log(admin, "limited", {"account": admin.team_account}, f"until {until:%Y-%m-%d %H:%M}" if until else "no account")
        self.send(chat, T_LIMITED.format(until=self._local(until)) if until else T_TEAM_ONLY)

    def my_day(self, admin: AdminUser, chat: int) -> None:
        if not admin.team_account:
            self.send(chat, T_TEAM_ONLY)
            return
        counts = tasks.sent_today(admin.team_account)
        self.log(admin, "my_day", {"account": admin.team_account}, f"{counts}")
        self.send(chat, T_MY_DAY.format(**counts))

    def remind(self) -> int:
        """Ask each admin to report their open claims. Only whitelisted admins of that account get it. Also hands new home-post drafts to the owner."""
        sent = 0
        try:
            sent += homeposts.ask(self)
        except Exception:  # noqa: BLE001 - drafts never block the claim reminders
            logger.exception("home post drafts failed")
        for message in tasks.due_reminders():
            admins = AdminUser.objects.filter(team_account=message.account.name if message.account else "", active=True)
            for admin in admins:
                if admin.telegram_user_id not in conf.allowed_ids():
                    continue
                buttons = {"inline_keyboard": [[{"text": label, "callback_data": f"r:{message.pk}:{code}"} for code, label in RESULT_BUTTONS]]}
                try:
                    self.send(admin.telegram_user_id, T_REMIND.format(u=message.recipient_username), buttons)
                    sent += 1
                except BotError:
                    continue
                self.log(admin, "remind", {"message": message.pk})
            tasks.mark_reminded(message)
        return sent
