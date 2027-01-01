# -*- coding: utf-8 -*-
"""دستورات سلف‌بات (همان کلمات فارسی نسخه تلگرام) + ناظرهای پیام‌ها."""
import asyncio
import logging
import random
import re
import time

import actions as A
from api import APIError
from core import fa_to_en_digits, strip_clock, to_double_struck
from texts import ANIMATIONS, help_text

log = logging.getLogger("rubika_self.handlers")

ADMIN_CLEAN = {"pin_cmd", "unpin_cmd", "del_cmd", "block_cmd", "unblock_cmd", "kick_cmd", "ban_cmd",
               "unban_cmd", "silence_cmd", "unsilence_cmd"}
ANIMATION_DELAY = 1.0
ANIMATION_DURATION = 30


def _st(b):
    return "✅ روشن" if b else "❌ خاموش"


async def auto_clean(bot, msg, sent_ids):
    """پاک کردن دستور و جواب بعد از کارهای ادمینی."""
    await asyncio.sleep(bot.cfg.auto_clean_delay)
    await bot.delete(msg.chat, [msg.id] + [i for i in sent_ids if i])


async def reply_clean(bot, msg, text):
    mid = await bot.reply(msg, text)
    if not str(text).startswith(("❌", "❗", "روی ", "این دستور")):
        await auto_clean(bot, msg, [mid])
    return mid


def parse_persian_math(text):
    mapping = {
        'صفر': '0', 'یک': '1', 'دو': '2', 'سه': '3', 'چهار': '4', 'پنج': '5',
        'شش': '6', 'شیش': '6', 'هفت': '7', 'هشت': '8', 'نه': '9', 'ده': '10',
        'بیست': '20', 'سی': '30', 'چهل': '40', 'پنجاه': '50', 'شصت': '60',
        'هفتاد': '70', 'هشتاد': '80', 'نود': '90', 'صد': '100', 'هزار': '1000',
        'جمع': '+', 'به‌علاوه': '+', 'و': '+',
        'ضرب': '*', 'ضربدر': '*', 'در': '*',
        'تقسیم': '/', 'تقسیم‌بر': '/', 'بخش': '/', 'بر': '',
        'تفریق': '-', 'منهای': '-', 'کم': '-'
    }
    text = text.replace("به علاوه", "به‌علاوه").replace("تقسیم بر", "تقسیم‌بر")
    out = []
    for w in text.split():
        w_en = fa_to_en_digits(w)
        out.append(w_en if w_en.replace(".", "", 1).isdigit() else mapping.get(w, w))
    return " ".join(out)


def safe_eval(expr):
    expr = re.sub(r'[^0-9\+\-\*\/\(\)\.\s]', '', expr)
    if not re.search(r"\d", expr) or "**" in expr:
        raise ValueError("bad")
    return eval(expr, {"__builtins__": {}}, {})


async def _targets_from(bot, msg, arg):
    """لیست (guid, عنوان) از ریپلای یا آرگومان."""
    if not arg:
        r = await bot.replied(msg)
        if r and r.author:
            title, _ = await A.info_of(bot, r.author)
            return [(r.author, title)], []
        return [], []
    found, bad = [], []
    for t in arg.split():
        try:
            found.append(await A.resolve_target(bot, t, msg))
        except LookupError:
            bad.append(t)
    return found, bad


def register(bot):
    c = bot.command

    # ------------------------------------------------------------ عمومی
    @c(r'^هلپ$')
    async def help_cmd(bot, m):
        await bot.reply(m, help_text(bot.cfg.ai_trigger))

    @c(r'^وضعیت$')
    async def status_cmd(bot, m):
        clock = bot.st.name_clock if bot.st.name_clock is not None else bot.cfg.name_clock
        mutes = sum(len(v) for v in bot.st.member_mutes.values())
        await bot.reply(m, (
            "📊 **وضعیت قابلیت‌های ربات:**\n\n"
            f"🗑 ضد حذف: {_st(bot.st.anti_delete_active)}\n"
            f"🚨 هشدار کلمات: {_st(bot.st.keyword_alert_active)}\n"
            f"🕐 ساعت کنار اسم: {_st(clock)}\n"
            f"🪄 واکنش خودکار: {_st(bool(bot.st.reactions))}\n"
            f"🤖 پاسخ هوش مصنوعی به بقیه: {_st(bot.st.guests_enabled)}\n"
            f"🔇 کاربران ساکت: {mutes}\n"
            f"🕒 پیام‌های زمان‌دار: {len(bot.st.scheduled)}\n"))

    @c(r'^محاسبه\s+(.+)$')
    async def calc_cmd(bot, m):
        try:
            res = safe_eval(parse_persian_math(m.match.group(1)))
        except Exception:
            return await bot.reply(m, "❗ خطا در محاسبه.")
        if isinstance(res, float) and res.is_integer():
            res = int(res)
        await bot.reply(m, f"🧮 نتیجه: `{res}`")

    @c(r'^روشن همه$')
    async def all_on(bot, m):
        bot.st.anti_delete_active = True
        bot.st.keyword_alert_active = True
        await bot.save_db()
        await bot.reply(m, "✅ تمام ابزارها (ضد حذف + هشدار کلمات) **روشن** شدند!")

    @c(r'^خاموش همه$')
    async def all_off(bot, m):
        bot.st.anti_delete_active = False
        bot.st.keyword_alert_active = False
        await bot.save_db()
        await bot.reply(m, "🛑 تمام ابزارها (ضد حذف + هشدار کلمات) **خاموش** شدند!")

    # ------------------------------------------------------------ ضد حذف
    @c(r'^ضد حذف (روشن|خاموش)$')
    async def anti_toggle(bot, m):
        bot.st.anti_delete_active = m.match.group(1) == "روشن"
        await bot.save_db()
        await bot.reply(m, f"✅ ضد حذف **{m.match.group(1)}** شد.")

    @c(r'^اد حذف(?:\s+(.+))?$')
    async def anti_add(bot, m):
        found, bad = await _targets_from(bot, m, (m.match.group(1) or "").strip())
        if not found and not bad:
            return await bot.reply(m, "❗ ریپلای یا آیدی بده.")
        for t in bad:
            await bot.reply(m, f"❌ `{t}` پیدا نشد.")
        if found:
            for g, title in found:
                bot.st.anti_delete_targets[g] = title
            await bot.save_db()
            await bot.reply(m, "✅ اضافه شدند:\n" + "\n".join(f"{t} (`{g}`)" for g, t in found))

    @c(r'^حذف اد(?:\s+(.+))?$')
    async def anti_rem(bot, m):
        arg = (m.match.group(1) or "").strip()
        if arg and arg in bot.st.anti_delete_targets:
            found = [(arg, bot.st.anti_delete_targets[arg])]
        else:
            found, _ = await _targets_from(bot, m, arg)
        if not found and not arg:
            return await bot.reply(m, "❗ ریپلای یا آیدی بده.")
        rem = [bot.st.anti_delete_targets.pop(g) for g, _ in found if g in bot.st.anti_delete_targets]
        if rem:
            await bot.save_db()
            await bot.reply(m, "❌ حذف شدند:\n" + ", ".join(rem))
        else:
            await bot.reply(m, "❗ در لیست نیست.")

    @c(r'^لیست اد حذف$')
    async def anti_list(bot, m):
        if not bot.st.anti_delete_targets:
            return await bot.reply(m, "📋 خالی.")
        await bot.reply(m, "📋 **ضد حذف:**\n\n" + "\n".join(
            f"▫️ {n} (`{i}`)" for i, n in bot.st.anti_delete_targets.items()))

    # ------------------------------------------------------------ هشدار کلمات
    @c(r'^حذف هشدار\s+(.+)$')
    async def alert_rem(bot, m):
        kw = m.match.group(1).strip()
        if kw in bot.st.keywords:
            bot.st.keywords.remove(kw)
            await bot.save_db()
            await bot.reply(m, f"✅ کلمه `{kw}` از لیست حذف شد.")
        else:
            await bot.reply(m, "❗ در لیست نیست.")

    @c(r'^لیست هشدار$')
    async def alert_list(bot, m):
        if not bot.st.keywords:
            return await bot.reply(m, "خالی.")
        await bot.reply(m, "📋 **هشدارها:**\n\n" + "\n".join(f"▫️ `{k}`" for k in bot.st.keywords))

    @c(r'^هشدار\s+(.+)$')
    async def alert_add(bot, m):
        kw = m.match.group(1).strip()
        if kw == "خاموش":
            bot.st.keyword_alert_active = False
            await bot.save_db()
            return await bot.reply(m, "🛑 هشدار خاموش شد.")
        if kw == "روشن":
            bot.st.keyword_alert_active = True
            await bot.save_db()
            return await bot.reply(m, "✅ هشدار روشن شد.")
        if kw not in bot.st.keywords:
            bot.st.keywords.append(kw)
        bot.st.keyword_alert_active = True
        await bot.save_db()
        await bot.reply(m, f"✅ کلمه `{kw}` اضافه شد.")

    # ------------------------------------------------------------ اطلاعات
    @c(r'^اطلاعات(?:\s+(.+))?$')
    async def info_cmd(bot, m):
        arg = (m.match.group(1) or "").strip()
        try:
            guid, _ = await A.resolve_target(bot, arg or "reply", m)
        except LookupError as e:
            return await bot.reply(m, "❗ پیدا نشد." if arg else "❗ ریپلای یا آیدی بده.")
        title, obj = await A.info_of(bot, guid)
        user = f"@{obj['username']}" if obj.get("username") else "ندارد"
        ph = obj.get("phone") and f"+{obj['phone']}" or "مخفی"
        await bot.reply(m, f"👤 **اطلاعات**\n\n📛 {title}\n🆔 `{guid}`\n🔖 {user}\n📱 {ph}")

    # ------------------------------------------------------------ اسپم
    @c(r'^اسپم\s+(.+)$')
    async def spam_cmd(bot, m):
        args = m.match.group(1).split()
        if len(args) < 3:
            return
        try:
            model = int(fa_to_en_digits(args[0]))
            count = min(int(fa_to_en_digits(args[1])), 200)
        except ValueError:
            return await bot.reply(m, "❗ فرمت: اسپم [مدل] [تعداد] [تاخیر] [متن]")
        text, delay = " ".join(args[2:]), 0.5
        if len(args) >= 4 and fa_to_en_digits(args[2]).replace('.', '', 1).isdigit():
            delay = float(fa_to_en_digits(args[2]))
            text = " ".join(args[3:])
        reply_to = m.reply_to or None
        await bot.delete(m.chat, [m.id])
        bot.spawn(run_spam(bot, model, count, text, m.chat, reply_to, delay))

    # ------------------------------------------------------------ پاکسازی
    @c(r'^پاکسازی(\s+همه)?\s+([\d۰-۹]+)$')
    async def clear_cmd(bot, m):
        everyone = bool(m.match.group(1))
        count = min(int(fa_to_en_digits(m.match.group(2))), 1000)
        await bot.delete(m.chat, [m.id])
        d = await safe_clear(bot, m.chat, count, only_me=not everyone, before=m.id)
        r = await bot.send(m.chat, f"🧹 {d} پیام (برای همه) پاک شد." if everyone else f"🧹 {d} پیام شما پاک شد.")
        await asyncio.sleep(3)
        await bot.delete(m.chat, [r])

    # ------------------------------------------------------------ دزدی
    @c(r'^دزدی\s+(\S+)$')
    async def steal_link(bot, m):
        await bot.reply(m, "❗ دزدی با لینک " + A.NOT_SUPPORTED + "\nروی پیام ریپلای کن و بنویس «دزدی».")

    @c(r'^دزدی$')
    async def steal_cmd(bot, m):
        r = await bot.replied(m)
        if not r:
            return await bot.reply(m, "❗ روی یه پیام ریپلای کن!")
        await bot.delete(m.chat, [m.id])
        sender, _ = await A.info_of(bot, r.author) if r.author else ("ناشناس", {})
        caption = f"🥷 **دزدی شد!**\n👤 فرستنده: {sender}"
        try:
            if r.type != "Text" or r.raw.get("file_inline"):
                await bot.api.forward(m.chat, bot.saved, [r.id])
                await bot.send(bot.saved, caption + ("\n\n💬 متن:\n" + r.text if r.text else ""))
            elif r.text:
                await bot.send(bot.saved, f"{caption.replace('**', '')}\n\n💬 متن:\n{r.text}", md=False)
            else:
                await bot.send(bot.saved, "❗ این پیام هیچ متن یا فایلی نداره.")
        except APIError as e:
            await bot.send(m.chat, f"❌ خطا در دزدی: {e.status_det}")

    # ------------------------------------------------------------ ساعت
    @c(r'^ساعت خودکار(?:\s+(روشن|خاموش))?$')
    async def clock_cmd(bot, m):
        on = m.match.group(1) != "خاموش"
        bot.st.name_clock = on
        await bot.save_db()
        if on:
            await update_name_clock(bot)
            await bot.reply(m, "🕐 ساعت کنار اسم **روشن** شد.")
        else:
            await restore_name(bot)
            await bot.reply(m, "🕐 ساعت کنار اسم **خاموش** شد.")

    # ------------------------------------------------------------ واکنش خودکار
    @c(r'^واکنش\s+([0-9۰-۹]+|مختلف)\s+(\S+)\s+(.+)$')
    async def react_add(bot, m):
        emojis = m.match.group(3).split()
        try:
            guid, title = await A.resolve_target(bot, m.match.group(2), m)
        except LookupError as e:
            return await bot.reply(m, f"❗ تنظیم واکنش ناموفق بود: {e}")
        bad = [e for e in emojis if not (bot.reaction_ids.get(e) or bot.reaction_ids.get(e.replace("\ufe0f", "")))]
        if bad:
            return await bot.reply(m, "❗ این ایموجی‌ها تو ری‌اکشن‌های روبیکا نیستن: " + " ".join(bad))
        bot.st.reactions[guid] = {"count": m.match.group(1), "emojis": emojis, "target_str": m.match.group(2),
                                  "title": title}
        await bot.save_db()
        note = "" if m.match.group(1) in ("1", "۱") else \
            "\nℹ️ روی روبیکا فقط با همین اکانت واکنش زده می‌شه (اکانت‌های فرعی پشتیبانی نمی‌شن)."
        await bot.reply(m, f"✅ واکنش تنظیم شد.\nچت: `{title}`\nتعداد: {m.match.group(1)}\n"
                           f"ایموجی‌ها: {' '.join(emojis)}{note}")

    @c(r'^حذف واکنش\s+(\S+)$')
    async def react_rem(bot, m):
        arg = m.match.group(1)
        guid = arg if arg in bot.st.reactions else None
        if not guid:
            try:
                guid, _ = await A.resolve_target(bot, arg, m)
            except LookupError:
                return await bot.reply(m, "❗ چت پیدا نشد.")
        if guid not in bot.st.reactions:
            return await bot.reply(m, "❗ این چت در لیست واکنش‌ها نیست.")
        bot.st.reactions.pop(guid)
        await bot.save_db()
        await bot.reply(m, f"✅ واکنش برای `{arg}` حذف شد.")

    @c(r'^لیست واکنش$')
    async def react_list(bot, m):
        if not bot.st.reactions:
            return await bot.reply(m, "📭 لیست واکنش‌ها خالیه.")
        lines = ["❤️ **لیست واکنش‌های فعال:**", ""]
        for g, cfg in bot.st.reactions.items():
            lines += [f"💬 `{cfg.get('title') or cfg.get('target_str')}` (آیدی: `{g}`)",
                      f"└─ تعداد: {cfg.get('count')}", f"└─ ایموجی‌ها: {' '.join(cfg.get('emojis', []))}", ""]
        await bot.reply(m, "\n".join(lines))

    @c(r'^(?:ری‌اکشن|ری اکشن|ریاکشن)\s+(\S+)$')
    async def react_one(bot, m):
        if not m.reply_to:
            return await bot.reply(m, "روی یه پیام ریپلای کن.")
        res = await A.do_react(bot, m.chat, m.reply_to, m.match.group(1))
        if res.startswith("✅"):
            await bot.delete(m.chat, [m.id])
        else:
            await bot.reply(m, res)

    # ------------------------------------------------------------ انیمیشن
    @c(r'^(خورشید|تفنگ|کیر)$')
    async def animation_cmd(bot, m):
        frames = ANIMATIONS[m.match.group(1)]
        start, i, errors = time.time(), 0, 0
        while time.time() - start < ANIMATION_DURATION:
            try:
                await bot.edit(m.chat, m.id, frames[i % len(frames)])
                errors = 0
            except APIError as e:
                errors += 1
                if errors > 2:
                    break
                await asyncio.sleep(3)
            i += 1
            await asyncio.sleep(ANIMATION_DELAY)
        await bot.delete(m.chat, [m.id])

    # ------------------------------------------------------------ مدیریت چت
    @c(r'^پین$')
    async def pin_cmd(bot, m):
        await reply_clean(bot, m, await A.do_pin(bot, m, "Pin"))

    @c(r'^آنپین$')
    async def unpin_cmd(bot, m):
        await reply_clean(bot, m, await A.do_pin(bot, m, "Unpin"))

    @c(r'^پاک$')
    async def del_cmd(bot, m):
        await reply_clean(bot, m, await A.do_delete_replied(bot, m))

    async def _one_target(m, arg):
        try:
            return await A.resolve_target(bot, arg or "reply", m)
        except LookupError as e:
            await bot.reply(m, f"❗ {e}")
            return None

    @c(r'^بلاک(?:\s+(\S+))?$')
    async def block_cmd(bot, m):
        t = await _one_target(m, m.match.group(1))
        if t:
            await reply_clean(bot, m, await A.do_block(bot, *t, "Block"))

    @c(r'^آنبلاک(?:\s+(\S+))?$')
    async def unblock_cmd(bot, m):
        t = await _one_target(m, m.match.group(1))
        if t:
            await reply_clean(bot, m, await A.do_block(bot, *t, "Unblock"))

    @c(r'^(میوت|آنمیوت)(?:\s+(.+))?$')
    async def mute_chat_cmd(bot, m):
        try:
            g, title = await A.resolve_target(bot, m.match.group(2) or "here", m)
        except LookupError as e:
            return await bot.reply(m, f"❗ {e}")
        await bot.reply(m, await A.do_mute_chat(bot, g, title, m.match.group(1) == "میوت"))

    @c(r'^سین(\s+همه)?$')
    async def seen_cmd(bot, m):
        if m.match.group(1):
            return await bot.reply(m, await A.do_seen_all(bot))
        title, _ = await A.info_of(bot, m.chat)
        await bot.reply(m, await A.do_seen(bot, m.chat, title))

    @c(r'^جستجو\s+(.+)$')
    async def search_cmd(bot, m):
        title, _ = await A.info_of(bot, m.chat)
        await bot.reply(m, await A.do_search(bot, m.chat, title, m.match.group(1).strip()))

    @c(r'^حذف تاریخچه$')
    async def history_cmd(bot, m):
        title, _ = await A.info_of(bot, m.chat)
        res = await A.do_delete_history(bot, m.chat, title)
        if not res.startswith("🧹"):
            await bot.reply(m, res)

    @c(r'^یادآوری\s+([\d۰-۹]+)\s+(.+)$')
    async def remind_cmd(bot, m):
        mins = A.to_int(m.match.group(1))
        if mins < 1:
            return await bot.reply(m, "چند دقیقه دیگه یادت بندازم؟")
        await A.schedule_message(bot, bot.saved, f"⏰ یادآوری: {m.match.group(2).strip()}", mins)
        await bot.reply(m, f"⏰ اوکی، {A.fmt_delay(mins)} دیگه تو پیام‌های ذخیره‌شده یادت میندازم.")

    @c(r'^زمان‌دار\s+([\d۰-۹]+)\s+(.+)$')
    async def sched_cmd(bot, m):
        mins = A.to_int(m.match.group(1))
        if mins < 1:
            return await bot.reply(m, "❗ زمان باید حداقل ۱ دقیقه باشه.")
        await A.schedule_message(bot, m.chat, m.match.group(2).strip(), mins, m.reply_to or None)
        r = await bot.reply(m, f"🕒 اوکی، {A.fmt_delay(mins)} دیگه همین‌جا می‌فرستم.")
        await auto_clean(bot, m, [r])

    @c(r'^لیست زمان‌دار$')
    async def sched_list(bot, m):
        if not bot.st.scheduled:
            return await bot.reply(m, "📭 پیام زمان‌داری نیست.")
        rows = []
        for i, s in enumerate(sorted(bot.st.scheduled, key=lambda x: x["at"]), 1):
            left = max(0, int((s["at"] - time.time()) // 60))
            rows.append(f"{i}. ({left} دقیقه دیگه) {s['text'][:60]}")
        await bot.reply(m, "🕒 **پیام‌های زمان‌دار:**\n" + "\n".join(rows))

    @c(r'^حذف زمان‌دار(?:\s+([\d۰-۹]+))?$')
    async def sched_del(bot, m):
        if m.match.group(1):
            idx = A.to_int(m.match.group(1)) - 1
            items = sorted(bot.st.scheduled, key=lambda x: x["at"])
            if not 0 <= idx < len(items):
                return await bot.reply(m, "❗ شماره نامعتبر.")
            bot.st.scheduled.remove(items[idx])
            n = 1
        else:
            n = len(bot.st.scheduled)
            bot.st.scheduled = []
        await bot.save_db()
        await bot.reply(m, f"🗑 {n} پیام زمان‌دار حذف شد.")

    # ------------------------------------------------------------ ادمین گروه
    async def _member(m, action, minutes=0):
        t = await _one_target(m, "reply")
        if t:
            await reply_clean(bot, m, await A.do_member(bot, m, action, t[0], t[1], minutes))

    @c(r'^(?:کیک|اخراج)$')
    async def kick_cmd(bot, m):
        await _member(m, "kick")

    @c(r'^بن$')
    async def ban_cmd(bot, m):
        await _member(m, "ban")

    @c(r'^رفع بن$')
    async def unban_cmd(bot, m):
        await _member(m, "unban")

    @c(r'^سکوت(?:\s+([\d۰-۹]+))?$')
    async def silence_cmd(bot, m):
        await _member(m, "mute", A.to_int(m.match.group(1) or 0))

    @c(r'^رفع سکوت$')
    async def unsilence_cmd(bot, m):
        await _member(m, "unmute")

    # ------------------------------------------------------------ ناظرها
    bot.watchers += [keyword_watcher, reaction_watcher, member_mute_watcher]
    bot.delete_watchers.append(anti_delete_watcher)


# ---------------------------------------------------------------- کمکی‌ها
async def run_spam(bot, model, count, text, chat, reply_to=None, delay=0.5):
    try:
        if model == 1:
            for _ in range(count):
                await bot.send(chat, text, reply_to=reply_to)
                await asyncio.sleep(delay)
        elif model == 2:
            full = (text + " ") * count
            if len(full) > 4000:
                full = full[:3990] + "..."
            await bot.send(chat, full, reply_to=reply_to)
    except Exception as e:
        log.warning("spam: %s", e)


async def safe_clear(bot, chat, limit, only_me=True, before=None):
    deleted, max_id, scanned = 0, before or "9" * 18, 0
    while deleted < limit and scanned < limit * 5 + 100:
        try:
            ms = await bot.api.messages_before(chat, max_id, 50)
        except APIError:
            break
        if not ms:
            break
        scanned += len(ms)
        ids = [x["message_id"] for x in ms if str(x.get("message_id")) != str(max_id)
               and (not only_me or x.get("author_object_guid") == bot.owner)
               and x.get("type") != "Event"][:limit - deleted]
        new_max = min(int(x["message_id"]) for x in ms)
        if ids:
            try:
                await bot.api.delete(chat, ids)
                deleted += len(ids)
            except APIError:
                pass
            await asyncio.sleep(0.5)
        if str(new_max) == str(max_id):
            break
        max_id = str(new_max)
    return deleted


async def update_name_clock(bot):
    res = await bot.api.me()
    cur = (res.get("user") or {}).get("first_name") or ""
    new = f"{strip_clock(cur)} {to_double_struck(bot.now().strftime('%H:%M'))}".strip()
    if new != cur:
        await bot.api.update_profile(new)
    return new


async def restore_name(bot):
    res = await bot.api.me()
    cur = (res.get("user") or {}).get("first_name") or ""
    base = strip_clock(cur)
    if base != cur:
        await bot.api.update_profile(base)
    return base


async def name_clock_loop(bot):
    backoff = 0
    while bot.running:
        on = bot.st.name_clock if bot.st.name_clock is not None else bot.cfg.name_clock
        if on:
            try:
                await update_name_clock(bot)
                backoff = 0
            except Exception as e:
                log.warning("name clock: %s", e)
                if "TOO_REQUESTS" in str(e):
                    # Rubika rate limit: back off 5, 10, 20, 30 min
                    backoff = min(max(300, backoff * 2), 1800)
                    log.warning("name clock paused %ss (rate limit)", backoff)
                    await asyncio.sleep(backoff)
                    continue
        await asyncio.sleep(60 - bot.now().second + 0.5)


async def scheduler_loop(bot):
    while bot.running:
        try:
            await A.run_due(bot)
        except Exception as e:
            log.warning("scheduler: %s", e)
        await asyncio.sleep(5)


async def anti_delete_watcher(bot, chat, mid):
    if not bot.st.anti_delete_active:
        return None
    msg = bot.cache.get(chat, {}).pop(mid, None)
    if msg is None or msg.out or chat == bot.saved:
        return None
    t = bot.st.anti_delete_targets
    if chat not in t and msg.author not in t:
        return None
    s_name, _ = await A.info_of(bot, msg.author) if msg.author else ("ناشناس", {})
    c_name = "پیوی" if msg.kind == "user" else (await A.info_of(bot, chat))[0]
    st = bot.now().fromtimestamp(msg.time, bot.tz).strftime("%H:%M:%S") if msg.time else "?"
    dt = bot.now().strftime("%H:%M:%S")
    reply_txt = ""
    if msg.reply_to:
        orig = bot.cache.get(chat, {}).get(msg.reply_to)
        who = (await A.info_of(bot, orig.author))[0] if orig and orig.author else "ناشناس"
        reply_txt = f"\n💬 **این پیام ریپلای شده بود به:** {who}"
    rep = (f"🗑 **حذف شد**\n\n👤 {s_name} (`{msg.author}`)\n💬 {c_name}\n⏱ {st} -> {dt}{reply_txt}\n\n"
           f"📝 {msg.text or '[مدیا]'}")
    await bot.send(bot.saved, rep)
    return rep


async def keyword_watcher(bot, m, own_echo):
    if not bot.st.keyword_alert_active or not bot.st.keywords or m.out or m.chat == bot.saved or not m.text:
        return None
    for kw in bot.st.keywords:
        if kw in m.text:
            s_name, _ = await A.info_of(bot, m.author) if m.author else ("ناشناس", {})
            c_name = "پیوی" if m.kind == "user" else (await A.info_of(bot, m.chat))[0]
            txt = f"🚨 **هشدار: `{kw}`**\n👤 {s_name}\n💬 {c_name}\n🆔 `{m.chat}`\n\n📝 {m.text}"
            await bot.send(bot.saved, txt)
            return kw
    return None


async def reaction_watcher(bot, m, own_echo):
    cfg = bot.st.reactions.get(m.chat)
    if not cfg or own_echo or m.type == "Event":
        return None
    emojis = cfg.get("emojis") or []
    if not emojis:
        return None
    e = random.choice(emojis)
    rid = bot.reaction_ids.get(e) or bot.reaction_ids.get(e.replace("\ufe0f", ""))
    if rid:
        try:
            await bot.api.react(m.chat, m.id, rid)
        except APIError as ex:
            log.warning("auto react: %s", ex)
    return e


async def member_mute_watcher(bot, m, own_echo):
    users = bot.st.member_mutes.get(m.chat)
    if not users or m.out or m.author not in users:
        return False
    until = users[m.author]
    if until and until <= time.time():
        return False
    await bot.delete(m.chat, [m.id])
    return True
