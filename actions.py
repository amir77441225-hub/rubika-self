# -*- coding: utf-8 -*-
"""کارهای روی اکانت روبیکا که هم دستورات مستقیم و هم ابزارهای هوش مصنوعی ازشون استفاده می‌کنن."""
import re
import time

from api import APIError
from core import GUID_RE, Msg, chat_kind, fa_to_en_digits

NOT_SUPPORTED = "روی روبیکا این قابلیت پشتیبانی نمی‌شه 🙏"
_REPLY_WORDS = {"reply", "ریپلای", "replied", "همین شخص", "این شخص", "این یارو", "این کاربر"}
_HERE_WORDS = {"", "here", "اینجا", "همینجا", "این گروه", "این کانال", "همین گروه", "همین کانال", "این چت"}
_STRIP_WORDS = ("کانال", "گروه", "چت", "پیوی", "پی وی", "channel", "group")


def obj_title(obj):
    if not obj:
        return ""
    name = obj.get("title") or obj.get("group_title") or obj.get("channel_title") or obj.get("name") or " ".join(x for x in (obj.get("first_name"), obj.get("last_name")) if x)
    return (name or "").strip()


def err_text(e):
    det = getattr(e, "status_det", "") or str(e)
    if det in ("NO_ACCESS", "ACCESS_DENIED", "NOT_ADMIN"):
        return "❌ برای این کار باید ادمین با دسترسی لازم باشی."
    if det == "INVALID_INPUT":
        return "❌ روبیکا قبول نکرد (ورودی نامعتبر یا دسترسی نداری)."
    return f"❌ انجام نشد: {det}"


async def info_of(bot, guid):
    """(عنوان، دیکشنری) یک چت/کاربر."""
    try:
        res = await bot.api.info(guid)
    except Exception:
        return guid, {}
    obj = res.get("user") or res.get("group") or res.get("channel") or res.get("bot") or {}
    return obj_title(obj) or obj.get("username") or guid, obj


async def search_chats(bot, name, pages=5):
    """جستجوی اسم در لیست چت‌ها (getChats)."""
    low = name.lower().strip()
    exact, partial, start = [], [], None
    for _ in range(pages):
        res = await bot.api.get_chats(start)
        for c in res.get("chats") or []:
            title = obj_title(c.get("abs_object") or {})
            if not title:
                continue
            if title.lower() == low:
                exact.append((c["object_guid"], title))
            elif low and low in title.lower():
                partial.append((c["object_guid"], title))
        if exact or not res.get("has_continue"):
            break
        start = res.get("next_start_id")
    return exact or partial


async def iter_chats(bot, pages=10):
    start = None
    for _ in range(pages):
        res = await bot.api.get_chats(start)
        for c in res.get("chats") or []:
            yield c
        if not res.get("has_continue"):
            break
        start = res.get("next_start_id")


async def resolve_target(bot, target, msg):
    """target → (guid, title) یا LookupError."""
    t = str(target or "").strip().strip("«»\"'")
    if t.lower() in _REPLY_WORDS:
        r = await bot.replied(msg)
        if not r or not r.author:
            raise LookupError("روی پیام کسی ریپلای نکردی؛ ریپلای کن یا اسم/یوزرنیمش رو بگو.")
        title, _ = await info_of(bot, r.author)
        return r.author, title
    if t.lower() in _HERE_WORDS:
        title, _ = await info_of(bot, msg.chat)
        return msg.chat, title
    if t in ("من", "me", "saved", "پیام‌های ذخیره‌شده", "سیو مسیج"):
        return bot.saved, "پیام‌های ذخیره‌شده"
    if GUID_RE.match(t):
        title, _ = await info_of(bot, t)
        return t, title
    m = re.search(r"rubika\.ir/([A-Za-z0-9_]{3,})/?$", t)
    if t.startswith("@") or m:
        uname = m.group(1) if m else t[1:]
        try:
            res = await bot.api.by_username(uname)
        except APIError:
            res = {}
        if res.get("exist"):
            obj = res.get("user") or res.get("group") or res.get("channel") or {}
            guid = obj.get("user_guid") or obj.get("group_guid") or obj.get("channel_guid") or obj.get("object_guid")
            if guid:
                return guid, obj_title(obj) or "@" + uname
        t = uname
    # اسم کسی که روی پیامش ریپلای شده؟
    if msg.reply_to:
        r = await bot.replied(msg)
        if r and r.author:
            title, obj = await info_of(bot, r.author)
            names = {title.lower(), (obj.get("first_name") or "").lower(), (obj.get("username") or "").lower(),
                     "@" + (obj.get("username") or "").lower()}
            if t.lower() in names - {"", "@"}:
                return r.author, title
    candidates = [t]
    stripped = t
    for w in _STRIP_WORDS:
        stripped = re.sub(r"^\s*" + re.escape(w) + r"\s+", "", stripped, flags=re.I)
    if stripped != t:
        candidates.append(stripped)
    for c in candidates:
        found = await search_chats(bot, c)
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            names = "\n".join(f"• {n} ({g})" for g, n in found[:10])
            raise LookupError(f"چند چت با «{c}» پیدا شد، دقیق‌تر بگو:\n{names}")
    raise LookupError(f"چتی با اسم «{t}» پیدا نکردم.")


def fmt_delay(mins):
    if mins % 1440 == 0:
        return f"{mins // 1440} روز"
    if mins >= 60:
        h, m = divmod(mins, 60)
        return f"{h} ساعت" + (f" و {m} دقیقه" if m else "")
    return f"{mins} دقیقه"


def to_int(v, default=0):
    try:
        return int(float(fa_to_en_digits(str(v if v not in (None, "") else default))))
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- scheduler (شبیه‌سازی پیام زمان‌دار)
async def schedule_message(bot, chat, text, minutes, reply_to=None):
    bot.st.scheduled.append({"chat": chat, "text": text, "at": time.time() + minutes * 60,
                             "reply_to": reply_to})
    await bot.save_db()


async def run_due(bot):
    """پیام‌های زمان‌دار و سکوت‌های منقضی‌شده را رسیدگی می‌کند."""
    now = time.time()
    due = [s for s in bot.st.scheduled if s.get("at", 0) <= now]
    if due:
        bot.st.scheduled = [s for s in bot.st.scheduled if s.get("at", 0) > now]
        for s in due:
            try:
                await bot.send(s["chat"], s["text"], reply_to=s.get("reply_to"))
            except Exception:
                if s.get("tries", 0) < 3:
                    bot.st.scheduled.append({**s, "at": now + 60, "tries": s.get("tries", 0) + 1})
        await bot.save_db()
    changed = False
    for chat, users in list(bot.st.member_mutes.items()):
        for u, until in list(users.items()):
            if until and until <= now:
                users.pop(u)
                changed = True
        if not users:
            bot.st.member_mutes.pop(chat)
    if changed:
        await bot.save_db()
    return due


# ---------------------------------------------------------------- اکشن‌های مشترک
async def do_pin(bot, msg, action="Pin"):
    if not msg.reply_to:
        return "روی پیامی که می‌خوای پین/آنپین بشه ریپلای کن."
    try:
        await bot.api.pin(msg.chat, msg.reply_to, action)
    except APIError as e:
        return err_text(e)
    return "📌 پین شد." if action == "Pin" else "📍 آنپین شد."


async def do_block(bot, guid, title, action="Block"):
    if chat_kind(guid) not in ("user", "bot"):
        return f"«{title}» کاربر نیست."
    try:
        await bot.api.block(guid, action)
    except APIError as e:
        return err_text(e)
    return f"⛔ «{title}» بلاک شد." if action == "Block" else f"✅ «{title}» آنبلاک شد."


async def do_mute_chat(bot, guid, title, mute=True):
    try:
        await bot.api.set_chat_action(guid, "Mute" if mute else "Unmute")
    except APIError as e:
        return err_text(e)
    return f"🔕 «{title}» میوت شد." if mute else f"🔔 «{title}» از میوت درآمد."


async def do_member(bot, msg, action, user, title, minutes=0):
    if msg.kind not in ("group", "channel"):
        return "این دستور فقط داخل گروه کار می‌کنه."
    if chat_kind(user) != "user":
        return f"«{title}» کاربر نیست."
    if user == bot.owner:
        return "روی خودت نمی‌شه 😄"
    try:
        if action == "kick":
            await bot.api.ban_member(msg.chat, user, "Set")
            await bot.api.ban_member(msg.chat, user, "Unset")
            return f"👢 «{title}» از گروه اخراج شد."
        if action == "ban":
            await bot.api.ban_member(msg.chat, user, "Set")
            return f"🚫 «{title}» از گروه بن شد."
        if action == "unban":
            await bot.api.ban_member(msg.chat, user, "Unset")
            return f"✅ «{title}» از بن درآمد."
    except APIError as e:
        return err_text(e)
    if action == "mute":
        until = time.time() + minutes * 60 if minutes > 0 else 0
        bot.st.member_mutes.setdefault(msg.chat, {})[user] = until
        await bot.save_db()
        return f"🔇 «{title}» " + (f"به مدت {fmt_delay(minutes)} ساکت شد." if minutes > 0 else "ساکت شد.") + \
            "\n(پیام‌هاش پاک می‌شه؛ باید ادمین باشی)"
    if action == "unmute":
        users = bot.st.member_mutes.get(msg.chat, {})
        existed = users.pop(user, None) is not None
        if not users:
            bot.st.member_mutes.pop(msg.chat, None)
        await bot.save_db()
        return f"🔊 سکوت «{title}» برداشته شد." if existed else f"«{title}» ساکت نبود."
    return None


async def do_delete_replied(bot, msg):
    if not msg.reply_to:
        return "روی پیامی که می‌خوای پاک بشه ریپلای کن."
    try:
        await bot.api.delete(msg.chat, [msg.reply_to])
    except APIError as e:
        return err_text(e)
    return "🗑 پیام پاک شد."


async def do_seen(bot, guid, title):
    try:
        ms = await bot.api.messages_before(guid, "9" * 18, 1)
        last = ms[0]["message_id"] if ms else None
        if not last:
            return f"«{title}» پیامی نداره."
        await bot.api.seen({guid: str(last)})
    except APIError as e:
        return err_text(e)
    return f"✅ «{title}» سین شد."


async def do_seen_all(bot):
    lst = {}
    async for c in iter_chats(bot, 5):
        if int(c.get("count_unseen") or 0) > 0 and c.get("last_message_id"):
            lst[c["object_guid"]] = str(c["last_message_id"])
    if not lst:
        return "هیچ چت خونده‌نشده‌ای نداری."
    try:
        await bot.api.seen(lst)
    except APIError as e:
        return err_text(e)
    return f"✅ {len(lst)} تا چت سین شد."


async def do_search(bot, guid, title, query, count=20):
    try:
        ids = await bot.api.search(guid, query)
    except APIError as e:
        return err_text(e)
    if not ids:
        return f"تو «{title}» چیزی با «{query}» پیدا نکردم."
    ids = ids[:max(1, min(count, 50))]
    try:
        ms = await bot.api.messages_by_id(guid, ids)
    except APIError:
        ms = []
    lines = []
    for m in ms:
        when = bot.now().fromtimestamp(int(m.get("time") or 0), bot.tz).strftime("%m/%d %H:%M")
        lines.append(f"[{when}] {(m.get('text') or '[رسانه]')[:300]}")
    return f"نتیجه جستجوی «{query}» تو «{title}» ({len(ids)} مورد):\n" + "\n".join(lines or ids)


async def do_delete_history(bot, guid, title):
    try:
        ms = await bot.api.messages_before(guid, "9" * 18, 1)
        if not ms:
            return f"«{title}» پیامی نداره."
        await bot.api.delete_history(guid, ms[0]["message_id"])
    except APIError as e:
        return err_text(e)
    return f"🧹 تاریخچه «{title}» پاک شد."


async def do_react(bot, chat, mid, emoji):
    rid = bot.reaction_ids.get(emoji) or bot.reaction_ids.get(emoji.replace("\ufe0f", ""))
    if not rid:
        return f"❗ ری‌اکشن {emoji} تو روبیکا نیست. مجازها: " + " ".join(sorted({k for k in bot.reaction_ids if "\ufe0f" not in k}))
    try:
        await bot.api.react(chat, mid, rid)
    except APIError as e:
        return err_text(e)
    return f"✅ {emoji}"
