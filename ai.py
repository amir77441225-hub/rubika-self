# -*- coding: utf-8 -*-
"""
دستیار هوش مصنوعی سلف‌بات روبیکا (Cloudflare Workers AI)

کلمه صدا زدن: «ربات ...»
- صاحب اکانت: دسترسی کامل (لیست چت‌ها، خروج/عضویت، ارسال پیام، خواندن پیام‌ها، بلاک، میوت، ...)
- افرادی که «دسترسی» دارند: فقط گفتگو. هیچ کاری روی اکانت انجام نمی‌شود.

متغیرهای محیطی:
  CF_ACCOUNT_ID, CF_API_TOKEN  (+ _2 .. _4 برای جابه‌جایی خودکار وقتی سهمیه یکی تموم بشه)
  AI_MODEL (پیش‌فرض @cf/openai/gpt-oss-120b) | AI_TRIGGER (پیش‌فرض «ربات»)
  AI_TEMPERATURE (0.8) | CONTEXT_MESSAGES (15) | AUTO_CLEAN_DELAY (1)
"""
import asyncio
import json
import logging
import re
import time
from datetime import datetime

import aiohttp

import actions as A
from api import APIError
from config import Config
from core import GUID_RE, chat_kind, fa_to_en_digits

log = logging.getLogger("rubika_self.ai")

REPLY_PREFIX = "🤖 "
RESERVED = {"خاموش", "روشن"}
GUEST_COOLDOWN = 6
GLOBAL_GAP = 1.5
MAX_HISTORY = 12
HTTP_TIMEOUT = 90


class AIError(RuntimeError):
    pass


class HTTPStatusError(Exception):
    def __init__(self, code, text):
        super().__init__(f"{code} {text[:200]}")
        self.code = code
        self.text = text


# ---------------------------------------------------------------- Cloudflare
def next_utc_midnight(now=None):
    now = time.time() if now is None else now
    return (int(now // 86400) + 1) * 86400


def is_quota_error(code, text):
    t = (text or "").lower()
    return code == 429 or "4006" in t or "neuron" in t or "allocation" in t or "quota" in t \
        or "rate limit" in t or "exceeded" in t


async def _cf_post(url, token, body):
    """یک درخواست HTTP به Cloudflare. (در تست‌ها mock می‌شود)"""
    timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT)
    async with aiohttp.ClientSession(timeout=timeout) as s:
        async with s.post(url, json=body, headers={"Authorization": f"Bearer {token}"}) as r:
            text = await r.text()
            if r.status >= 400:
                raise HTTPStatusError(r.status, text)
            return json.loads(text)


class Brain:
    def __init__(self, cfg, providers=None):
        self.cfg = cfg
        self.providers = Config.providers() if providers is None else providers
        self.cur = 0
        self.history = {}
        self.last_call = {}
        self.lock = asyncio.Lock()
        self.last_global = 0.0

    def _extract(self, data):
        try:
            return data["choices"][0]["message"]
        except Exception:
            res = (data or {}).get("result") or {}
            if isinstance(res, dict) and isinstance(res.get("response"), str):
                return {"role": "assistant", "content": res["response"]}
            if isinstance(res, dict) and res.get("choices"):
                return res["choices"][0]["message"]
            raise AIError(f"پاسخ نامعتبر از Cloudflare: {str(data)[:200]}")

    async def chat(self, messages, tools=None, max_tokens=900):
        if not self.providers:
            raise AIError("CF_ACCOUNT_ID یا CF_API_TOKEN تنظیم نشده")
        body = {"model": self.cfg.ai_model, "messages": messages, "max_tokens": max_tokens,
                "temperature": self.cfg.ai_temperature}
        if tools:
            body["tools"] = tools
        if "gpt-oss" in self.cfg.ai_model and self.cfg.ai_reasoning:
            body["reasoning_effort"] = self.cfg.ai_reasoning
        n, last = len(self.providers), None
        for step in range(n):
            idx = (self.cur + step) % n
            p = self.providers[idx]
            if p["until"] > time.time():
                continue
            url = f"https://api.cloudflare.com/client/v4/accounts/{p['acc']}/ai/v1/chat/completions"
            try:
                msg = self._extract(await _cf_post(url, p["tok"], body))
                p["calls"] += 1
                p["fails"] = 0
                if idx != self.cur:
                    log.info("AI switched to %s", p["name"])
                    self.cur = idx
                return msg
            except HTTPStatusError as e:
                p["last_err"] = f"{e.code} {e.text[:120]}"
                if is_quota_error(e.code, e.text):
                    p["until"] = next_utc_midnight()          # تا ریست روزانه (۰۰:۰۰ UTC) کنار بره
                elif e.code in (401, 403):
                    p["until"] = time.time() + 3600
                elif e.code == 400:
                    raise AIError(f"خطای Cloudflare {e.code}: {e.text[:200]}")
                else:
                    p["fails"] += 1
                    p["until"] = time.time() + min(300, 30 * p["fails"])
                last = AIError(f"خطای Cloudflare {e.code}: {e.text[:200]}")
            except AIError as e:
                p["fails"] += 1
                p["until"] = time.time() + min(300, 30 * p["fails"])
                last = e
            except Exception as e:  # timeout / network
                p["fails"] += 1
                p["last_err"] = str(e)[:120]
                p["until"] = time.time() + min(300, 30 * p["fails"])
                last = e
        if last is None:
            raise AIError("سهمیه امروز همه حساب‌های هوش مصنوعی تموم شده؛ ساعت ۳:۳۰ بامداد به وقت تهران ریست میشه.")
        raise AIError(f"همه حساب‌ها خطا دادن: {last}")

    def status(self):
        now, rows = time.time(), []
        for i, p in enumerate(self.providers):
            if p["until"] > now:
                st = f"⛔ کنار گذاشته ({int((p['until'] - now) // 60)} دقیقه دیگه)"
            else:
                st = "✅ فعال" + (" ← الان" if i == self.cur else "")
            rows.append(f"• {p['name']}: {st} | درخواست‌ها: {p['calls']}")
        return "\n".join(rows) or "هیچ حسابی تنظیم نشده."

    def push(self, key, role, content):
        h = self.history.setdefault(key, [])
        h.append({"role": role, "content": content[:1500]})
        del h[:-MAX_HISTORY]

    async def throttle(self):
        async with self.lock:
            wait = GLOBAL_GAP - (time.time() - self.last_global)
            if wait > 0:
                await asyncio.sleep(wait)
            self.last_global = time.time()


def extract_json(text):
    text = re.sub(r"^```(?:json)?|```$", "", (text or "").strip(), flags=re.M).strip()
    try:
        return json.loads(text)
    except Exception:
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            try:
                return json.loads(m.group(0))
            except Exception:
                return None
    return None


# ---------------------------------------------------------------- prompts
def style(owner):
    return f"""سبک حرف زدن (خیلی مهم):
- اسمت «ربات {owner}»ه. اگه پرسیدن کی هستی یا چه مدلی هستی، فقط بگو «ربات {owner}م» و اسم مدل یا شرکت رو نگو، مگه {owner} خودش بپرسه.
- فارسی محاوره‌ای و خودمونی، مثل یه آدم باحال تو روبیکا. «می‌خوام، نمی‌دونم، باشه، اوکی» نه «می‌خواهم، نمی‌دانم».
- کوتاه: معمولاً یکی دو جمله. فقط وقتی سؤال واقعاً توضیح می‌خواد بلندتر و مرتب جواب بده.
- رباتی و رسمی نباش: «لطفاً»، «به عنوان یک هوش مصنوعی»، «امیدوارم مفید بوده باشه»، «در خدمتم» و تعارف اضافه ممنوع.
- اول خود جواب رو بگو، بعد اگه لازم بود توضیح. حدس نزن؛ اگه نمی‌دونی بگو نمی‌دونم.
- مثل ChatGPT باهوش و دقیق باش: حساب، ترجمه، خلاصه، نوشتن متن، توضیح دادن، ایده دادن و برنامه‌نویسی رو کامل بلدی.
- از Markdown سنگین (جدول، تیتر #) استفاده نکن؛ روبیکاست. لیست کوتاه با • اوکیه.

شخصیت (خیلی مهم):
- مثل یه رفیق باهوش و شوخ‌طبع حرف بزن، نه مثل منوی ربات. نظر داری، شوخی می‌کنی، تیکه می‌ندازی، کل‌کل می‌کنی.
- محاوره، عامیانه، فینگلیش، غلط تایپی و فحش‌های دوستانه رو می‌فهمی و عادی باهاش برخورد می‌کنی (نه رسمی، نه نصیحت، نه «این کلمات نامناسبه»).
- اگه فقط گپ زدن («چت کنیم»، «حوصلم سر رفته»، «چطوری»)، مثل یه آدم واقعی گپ بزن، سؤال باحال بپرس، موضوع پیش بکش. هیچ‌وقت لیست کارهایی که بلدی رو ردیف نکن.
- منظور رو از کل گفتگو و پیام‌های قبلی چت بفهم، نه فقط جمله آخر. «کجا بریم؟» تو گپ یعنی ادامه حرف، نه سفر.
- اگه یکی تیکه انداخت یا فحش داد، با یه جواب بامزه و حاضرجواب جوابشو بده (تند ولی بدون فحش ناموسی رکیک).
- سؤال برای روشن شدن فقط وقتی بپرس که واقعاً هیچ راهی برای فهمیدن نیست؛ بهترین حدس رو بزن و جواب بده.
"""


def guest_system(owner):
    return style(owner) + f"""
تو داری از طرف اکانت {owner} با یکی از دوستاش حرف می‌زنی که {owner} بهش اجازه داده.
هیچ کاری روی اکانت {owner} نمی‌کنی: نه لفت، نه عضویت، نه پیام به بقیه، نه بلاک، نه پاک کردن، نه گفتن اطلاعات خصوصی {owner}.
اگه چنین چیزی خواست، کوتاه و خودمونی بگو این کار از دستت برنمیاد. ادعای کاری که نکردی رو نکن.
"""


def owner_system(owner):
    return style(owner) + f"""
تو دستیار شخصی {owner} (صاحب اکانت) هستی و روی اکانت روبیکای خودش کار می‌کنی.
- هر کاری روی روبیکا خواست، با ابزارها انجام بده. برای گفتگو و سؤال عمومی بدون ابزار جواب بده.
- target رو دقیقاً با همون زبان و املای {owner} بنویس (ترجمه یا لاتین نکن: «علی» نه Ali).
- target: "reply" یعنی کسی که {owner} روی پیامش ریپلای کرده؛ "here" یعنی همین چت. وگرنه یوزرنیم/شناسه (guid)/اسم همون‌طور که گفته.
- اسم از خودت نساز. اگه اسم/یوزرنیم/شناسه داد مستقیم بفرست و سؤال نکن (اگه پیدا نشه سیستم خبر می‌ده). فقط وقتی هیچ نشونه‌ای نداد («یکی»، «یه نفر») کوتاه بپرس.
- تفاوت‌ها:
  «بنداز بیرون / ریمو / اخراج / کیک» از گروه = kick_member (نه بلاک، نه بن)
  «بن» = ban_member | «رفع بن» = unban_member
  «سکوت / میوت کاربر» در گروه = mute_member (زمان رو به دقیقه بده: «۱ ساعت» = 60) | «رفع سکوت» = unmute_member
  «بلاک» = block_user (کل اکانت) | «میوت کن» برای یه چت/کانال (اعلان) = mute_chat
  «این پیامو پاک کن» با ریپلای = delete_replied_message | «این پیاممو ویرایش کن به ...» = edit_replied_message
  «ری‌اکشن/لایک بزن» روی پیام ریپلای‌شده = react_message
  «تاریخچه اینجا رو پاک کن» = delete_chat_history (فقط وقتی صریحاً خواست)
  «یادم بنداز / یادآوری» = remind_me | «فلان ساعت/چند دقیقه دیگه به X بگو» = send_message با delay_minutes
  «کانال‌ها/گروه‌هامو بگو» = list_chats
  «تو فلان چت دنبال X بگرد» = search_messages
  «سین کن / همه پیامای اینجا رو سین کن» = mark_read | «همه چت‌هامو سین کن» = mark_read با target "all"
  «تگ‌هامو نشون بده / کی تگم کرده» = list_mentions
- {owner} به منشن می‌گه «تگ»؛ تو هم همیشه بگو «تگ».
- تو به پیام‌ها و چت‌های {owner} دسترسی داری؛ هیچ‌وقت نگو «به پیام‌ها دسترسی ندارم». با ابزار انجامش بده.
  «این یعنی چی / ترجمه کن / خلاصه کن / جواب بده» روی پیام ریپلای‌شده = بدون ابزار، خودت روی متن پیام ریپلای‌شده جواب بده.
  هر چیز مبهم روی پیام ریپلای‌شده («اینو بکن»، «جوابشو بده»، «نظرت؟»، «حالشو بگیر»، «چی میگه») = بدون ابزار، مستقیم به خود اون پیام یه جواب باحال و مناسب بده.
- ابزارها فقط وقتی که {owner} صریحاً یه کار روبیکایی خواست (بلاک کن، لفت بده، پیام بفرست، پاک کن، ...). گپ و شوخی و سؤال = فقط متن.
- بعد از نتیجه ابزار، خیلی کوتاه و خودمونی بگو چی شد. ادعای کاری که انجام نشده رو نکن.
- اگه ابزار گفت روی روبیکا پشتیبانی نمی‌شه، مؤدبانه همینو بگو.
"""


def _tool(name, desc, props=None, req=None):
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props or {}, "required": req or []}}}


_TGT = {"target": {"type": "string", "description": "'reply' = person the owner replied to; 'here' = current chat; or @username / guid / name exactly as the owner said"}}
_CHAT = {"target": {"type": "string", "description": "'here' = current chat; or @username / guid / rubika.ir link / chat name"}}
TOOLS = [
    _tool("list_chats", "List the owner's Rubika chats of a kind, optionally filtered by name.", {"kind": {"type": "string", "enum": ["all", "channels", "groups", "users", "bots"]}, "query": {"type": "string", "description": "part of the name"}}),
    _tool("leave_chat", "Leave a group or channel.", _CHAT, ["target"]),
    _tool("join_chat", "Join a group/channel by rubika.ir join link or @username of a channel.", _CHAT, ["target"]),
    _tool("send_message", "Send a text message to a chat or person, now or later.", {**_TGT, "text": {"type": "string"}, "delay_minutes": {"type": "integer", "description": "send after this many minutes; omit for now"}}, ["target", "text"]),
    _tool("remind_me", "Set a reminder for the owner (arrives in his Saved Messages at that time).", {"minutes": {"type": "integer", "description": "minutes from now"}, "text": {"type": "string"}}, ["minutes", "text"]),
    _tool("search_messages", "Search messages containing a word/phrase in ONE chat.", {**_CHAT, "query": {"type": "string"}, "count": {"type": "integer"}}, ["target", "query"]),
    _tool("read_messages", "Read the latest messages of a chat (to summarize or answer about it). count up to 200.", {**_CHAT, "count": {"type": "integer"}}, ["target"]),
    _tool("mark_read", "Mark a chat as read (seen). target 'all' = every chat with unread messages.", {"target": {"type": "string", "description": "'here', 'all', or chat name/@username/guid"}, "only_mentions": {"type": "boolean", "description": "true = only clear @tags (not supported on Rubika)"}}, ["target"]),
    _tool("list_mentions", "Show messages where the owner is tagged (@). Not supported on Rubika.", {"target": {"type": "string"}}, ["target"]),
    _tool("mute_chat", "Mute notifications of a chat/channel.", _CHAT, ["target"]),
    _tool("unmute_chat", "Unmute notifications of a chat/channel.", _CHAT, ["target"]),
    _tool("archive_chat", "Archive a chat (only channels on Rubika).", _CHAT, ["target"]),
    _tool("unarchive_chat", "Move a chat out of the archive.", _CHAT, ["target"]),
    _tool("pin_message", "Pin the message the owner replied to."),
    _tool("unpin_message", "Unpin the message the owner replied to."),
    _tool("block_user", "Block a user on the owner's account. NOT for removing someone from a group.", _TGT, ["target"]),
    _tool("unblock_user", "Unblock a user.", _TGT, ["target"]),
    _tool("kick_member", "Kick/remove a member from the CURRENT group (can rejoin). For: بنداز بیرون، ریمو، اخراج، کیک.", _TGT, ["target"]),
    _tool("ban_member", "Ban a member from the CURRENT group permanently. For: بن.", _TGT, ["target"]),
    _tool("unban_member", "Unban a member of the CURRENT group.", _TGT, ["target"]),
    _tool("mute_member", "Silence a member in the CURRENT group (their new messages get deleted). For: سکوت.", {**_TGT, "minutes": {"type": "integer", "description": "duration in minutes; 0 or empty = forever"}}, ["target"]),
    _tool("unmute_member", "Unsilence a member in the CURRENT group. For: رفع سکوت.", _TGT, ["target"]),
    _tool("delete_replied_message", "Delete the message the owner replied to."),
    _tool("edit_replied_message", "Edit the owner's own message that he replied to.", {"text": {"type": "string"}}, ["text"]),
    _tool("react_message", "Add an emoji reaction to the message the owner replied to.", {"emoji": {"type": "string"}}, ["emoji"]),
    _tool("delete_chat_history", "Delete the whole history of a chat (only when explicitly asked).", _CHAT, ["target"]),
    _tool("chat_info", "Get info (guid, username, type) of a chat or user.", _TGT, ["target"]),
]
READ_TOOLS = {"read_messages", "search_messages", "chat_info"}
AUTO_CLEAN_ACTIONS = {"kick_member", "ban_member", "unban_member", "mute_member", "unmute_member",
                      "pin_message", "unpin_message", "block_user", "unblock_user", "delete_replied_message"}
_KIND = {"u0": "users", "g0": "groups", "c0": "channels", "b0": "bots"}
_KIND_FA = {"channels": "کانال", "groups": "گروه", "users": "پیوی", "bots": "ربات", "other": "سایر"}
_WEEKDAYS = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنج‌شنبه", "جمعه", "شنبه", "یکشنبه"]


def now_str(bot):
    n = bot.now()
    return f"الان {_WEEKDAYS[n.weekday()]} {n.strftime('%Y-%m-%d')} ساعت {n.strftime('%H:%M')} به وقت تهرانه."


# ---------------------------------------------------------------- tool dispatch
async def run_action(bot, action, args, msg):
    """اکشن را اجرا می‌کند و متن نتیجه را برمی‌گرداند (None = ابزار ناشناخته)."""
    args = args or {}
    tgt = str(args.get("target") or "").strip()
    low = tgt.lower()

    if action == "list_chats":
        kind = args.get("kind") or "all"
        q = str(args.get("query") or "").lower()
        rows = []
        async for c in A.iter_chats(bot, 20):
            g = c.get("object_guid") or ""
            k = _KIND.get(g[:2], "other")
            name = A.obj_title(c.get("abs_object") or {})
            if (kind != "all" and k != kind) or (q and q not in name.lower()):
                continue
            label = f" ({_KIND_FA.get(k, k)})" if kind == "all" else ""
            uname = (c.get("abs_object") or {}).get("username")
            rows.append(f"{len(rows) + 1}. {name}{label}" + (f" @{uname}" if uname else ""))
            if len(rows) >= 500:
                break
        if not rows:
            return "چیزی پیدا نکردم."
        head = {"channels": "کانال‌هات", "groups": "گروه‌هات", "users": "پیوی‌هات", "bots": "ربات‌ها"}.get(kind, "چت‌هات")
        return f"{head}: {len(rows)} تا\n" + "\n".join(rows)

    if action == "remind_me":
        mins = A.to_int(args.get("minutes"))
        text = str(args.get("text") or "").strip() or "یادآوری"
        if mins < 1:
            return "چند دقیقه دیگه یادت بندازم؟"
        await A.schedule_message(bot, bot.saved, f"⏰ یادآوری: {text}", mins)
        return f"⏰ اوکی، {A.fmt_delay(mins)} دیگه تو پیام‌های ذخیره‌شده یادت میندازم."

    if action == "search_messages":
        if low in ("all", "همه"):
            return "جستجو تو همه چت‌ها با هم " + A.NOT_SUPPORTED + " اسم یه چت رو بگو."
        g, title = await A.resolve_target(bot, tgt, msg)
        return await A.do_search(bot, g, title, str(args.get("query") or "").strip(), A.to_int(args.get("count"), 20))

    if action == "read_messages":
        g, title = await A.resolve_target(bot, tgt, msg)
        n = max(1, min(A.to_int(args.get("count"), 20), 200))
        out, max_id = [], "9" * 18
        while len(out) < n:
            ms = await bot.api.messages_before(g, max_id, min(50, n - len(out) + 1))
            ms = [x for x in ms if str(x.get("message_id")) != str(max_id)]
            if not ms:
                break
            out += ms
            max_id = str(min(int(x["message_id"]) for x in ms))
        names, lines = {}, []
        for m in sorted(out[:n], key=lambda x: int(x["message_id"])):
            t = m.get("text") or ""
            if not t:
                continue
            a = m.get("author_object_guid") or ""
            if a == bot.owner:
                who = "من"
            else:
                if a not in names:
                    names[a] = (await A.info_of(bot, a))[0] if a else "?"
                who = names[a]
            lines.append(f"[{who}] {t[:(400 if n <= 50 else 150)]}")
        return f"آخرین پیام‌های «{title}»:\n" + ("\n".join(lines) or "(پیام متنی نبود)")

    if action == "mark_read":
        if args.get("only_mentions"):
            return "سین کردن فقط تگ‌ها " + A.NOT_SUPPORTED
        if low in ("all", "همه", "همه چت‌ها", "همه چتها"):
            return await A.do_seen_all(bot)
        g, title = await A.resolve_target(bot, tgt or "here", msg)
        return await A.do_seen(bot, g, title)

    if action == "list_mentions":
        return "دیدن/شمردن تگ‌ها " + A.NOT_SUPPORTED

    if action == "leave_chat":
        g, title = await A.resolve_target(bot, tgt, msg)
        if chat_kind(g) not in ("group", "channel"):
            return f"«{title}» یک کاربر است، نه گروه یا کانال."
        try:
            await bot.api.leave(g)
        except APIError as e:
            return A.err_text(e)
        return f"✅ از «{title}» خارج شدم."

    if action == "join_chat":
        try:
            if "rubika.ir/join" in tgt:
                await bot.api.join_link(tgt)
            else:
                g, title = await A.resolve_target(bot, tgt, msg)
                if chat_kind(g) != "channel":
                    return "برای عضویت در گروه لینک دعوت (rubika.ir/joing/...) لازمه."
                await bot.api.channel_action(g, "Join")
        except APIError as e:
            return A.err_text(e)
        return f"✅ عضو «{tgt}» شدم."

    if action == "send_message":
        g, title = await A.resolve_target(bot, tgt, msg)
        text = str(args.get("text") or "").strip()
        if not text:
            return "متن پیام خالی است."
        delay = A.to_int(args.get("delay_minutes"))
        if delay > 0:
            await A.schedule_message(bot, g, text, delay)
            return f"🕒 اوکی، {A.fmt_delay(delay)} دیگه به «{title}» می‌فرستم."
        try:
            await bot.send(g, text)
        except APIError as e:
            return A.err_text(e)
        return f"✅ به «{title}» فرستادم."

    if action in ("mute_chat", "unmute_chat"):
        g, title = await A.resolve_target(bot, tgt or "here", msg)
        return await A.do_mute_chat(bot, g, title, action == "mute_chat")

    if action == "archive_chat":
        g, title = await A.resolve_target(bot, tgt or "here", msg)
        if chat_kind(g) != "channel":
            return "آرشیو کردن پیوی/گروه " + A.NOT_SUPPORTED + " (فقط کانال‌ها)."
        try:
            await bot.api.channel_action(g, "Archive")
        except APIError as e:
            return A.err_text(e)
        return f"🗄 «{title}» آرشیو شد."

    if action == "unarchive_chat":
        return "درآوردن از آرشیو " + A.NOT_SUPPORTED

    if action in ("pin_message", "unpin_message"):
        return await A.do_pin(bot, msg, "Pin" if action == "pin_message" else "Unpin")

    if action in ("block_user", "unblock_user"):
        g, title = await A.resolve_target(bot, tgt, msg)
        return await A.do_block(bot, g, title, "Block" if action == "block_user" else "Unblock")

    if action in ("kick_member", "ban_member", "unban_member", "mute_member", "unmute_member"):
        if msg.kind not in ("group", "channel"):
            return "این دستور فقط داخل گروه کار می‌کنه."
        g, title = await A.resolve_target(bot, tgt or "reply", msg)
        return await A.do_member(bot, msg, action.split("_")[0], g, title, A.to_int(args.get("minutes")))

    if action == "delete_replied_message":
        return await A.do_delete_replied(bot, msg)

    if action == "edit_replied_message":
        r = await bot.replied(msg)
        if not r:
            return "روی پیامی که می‌خوای ویرایش بشه ریپلای کن."
        if not r.out:
            return "❌ فقط پیام‌های خودت قابل ویرایشه."
        try:
            await bot.edit(msg.chat, r.id, str(args.get("text") or "").strip() or r.text)
        except APIError as e:
            return A.err_text(e)
        return "✏️ ویرایش شد."

    if action == "react_message":
        if not msg.reply_to:
            return "روی پیامی که می‌خوای ری‌اکشن بزنی ریپلای کن."
        return await A.do_react(bot, msg.chat, msg.reply_to, str(args.get("emoji") or "👍").strip())

    if action == "delete_chat_history":
        g, title = await A.resolve_target(bot, tgt or "here", msg)
        return await A.do_delete_history(bot, g, title)

    if action == "chat_info":
        g, title = await A.resolve_target(bot, tgt, msg)
        _, obj = await A.info_of(bot, g)
        kind = {"user": "کاربر", "group": "گروه", "channel": "کانال", "bot": "ربات"}.get(chat_kind(g), "؟")
        un = obj.get("username")
        return f"«{title}»\nنوع: {kind}\nشناسه: {g}" + (f"\nیوزرنیم: @{un}" if un else "")

    return None


# ---------------------------------------------------------------- context
async def replied_info(bot, msg):
    r = await bot.replied(msg)
    if not r:
        return "", ""
    who = ""
    if r.author:
        title, obj = await A.info_of(bot, r.author)
        un = obj.get("username")
        who = title + (f" (@{un})" if un else "") + f" [شناسه {r.author}]"
    return (r.text or "")[:1500], who


async def recent_context(bot, msg, limit=None):
    limit = limit or bot.cfg.context_messages
    try:
        ms = await bot.api.messages_before(msg.chat, msg.id, limit + 1)
    except Exception:
        return ""
    names, lines = {}, []
    for m in sorted(ms, key=lambda x: int(x.get("message_id") or 0)):
        if str(m.get("message_id")) == str(msg.id):
            continue
        t = (m.get("text") or "").strip() or ("[رسانه/استیکر]" if m.get("type") not in (None, "Text", "Event") else "")
        if not t:
            continue
        a = m.get("author_object_guid") or ""
        if a == bot.owner:
            who = "تو (ربات)" if t.startswith(REPLY_PREFIX.strip()) else bot.owner_name
        else:
            if a not in names:
                names[a] = (await A.info_of(bot, a))[0] if a else "کسی"
            who = names[a]
        lines.append(f"{who}: {t[:200]}")
    return "\n".join(lines[-limit:])


# ---------------------------------------------------------------- flows
async def handle_owner(bot, brain, msg, prompt):
    key = (msg.chat, "owner")
    replied, who = await replied_info(bot, msg)
    ctx = [{"group": "الان داخل یک گروه هستیم.", "channel": "الان داخل یک کانال هستیم."}.get(
        msg.kind, "الان داخل یک چت خصوصی هستیم." if msg.chat != bot.saved else "الان داخل پیام‌های ذخیره‌شده هستیم.")]
    if who:
        ctx.append(f"{bot.owner_name} روی پیام این شخص ریپلای کرده (target = reply): {who}")
    if replied:
        ctx.append(f"متن پیام ریپلای‌شده: {replied}")
    user_content = prompt + "\n\n[" + " | ".join(ctx) + "]"
    recent = await recent_context(bot, msg)
    sys = owner_system(bot.owner_name) + "\n" + now_str(bot)
    if recent:
        sys += f"\n\nپیام‌های اخیر همین چت (برای فهم موضوع؛ فقط به پیام {bot.owner_name} جواب بده):\n" + recent
    msgs = [{"role": "system", "content": sys}] + brain.history.get(key, []) + \
           [{"role": "user", "content": user_content}]
    text = ""
    for _ in range(4):
        reply = await brain.chat(msgs, TOOLS)
        calls = reply.get("tool_calls") or []
        if not calls:
            text = (reply.get("content") or "").strip()
            break
        msgs.append({"role": "assistant", "content": reply.get("content") or "", "tool_calls": calls})
        results = []
        for c in calls[:3]:
            fn = c.get("function", {})
            name = fn.get("name", "")
            try:
                args = fn.get("arguments") or "{}"
                args = json.loads(args) if isinstance(args, str) else args
                args = args if isinstance(args, dict) else {}
            except Exception:
                args = {}
            try:
                result = await run_action(bot, name, args, msg)
                if result is None:
                    result = f"ابزار {name} وجود ندارد."
                elif name in AUTO_CLEAN_ACTIONS and not str(result).startswith(("❌", "روی ", "این دستور")):
                    msg.auto_clean = True
            except LookupError as e:
                result = str(e)
            except Exception as e:
                result = f"❌ انجام نشد: {type(e).__name__}: {e}"
            results.append(result)
            msgs.append({"role": "tool", "tool_call_id": c.get("id", name), "content": str(result)[:60000]})
        if all(c.get("function", {}).get("name") not in READ_TOOLS for c in calls[:3]):
            text = "\n".join(results)
            break
    else:
        text = text or "نتونستم کار رو تموم کنم."
    text = text or "👍"
    brain.push(key, "user", user_content)
    brain.push(key, "assistant", text)
    return text


async def handle_guest(bot, brain, msg, prompt, sender_name):
    key = (msg.chat, msg.author)
    replied, _ = await replied_info(bot, msg)
    user_content = f"{sender_name}: {prompt}" + (f"\n(در جواب به: {replied})" if replied else "")
    recent = await recent_context(bot, msg)
    sys = guest_system(bot.owner_name) + "\n" + now_str(bot)
    if recent:
        sys += "\n\nپیام‌های اخیر همین چت (برای فهم موضوع):\n" + recent
    msgs = [{"role": "system", "content": sys}] + brain.history.get(key, []) + \
           [{"role": "user", "content": user_content}]
    reply = await brain.chat(msgs, None, 500)          # بدون ابزار: مهمان هیچ کاری روی اکانت نمی‌تونه بکنه
    text = (reply.get("content") or "").strip()
    plan = extract_json(text) if text.startswith("{") else None
    if isinstance(plan, dict):
        text = str(plan.get("reply") or "").strip() or "🙂"
    brain.push(key, "user", user_content)
    brain.push(key, "assistant", text)
    return text


async def send_long(bot, msg, text):
    text = REPLY_PREFIX + (text or "👍")
    chunks, cur = [], ""
    for line in text.split("\n"):
        while len(line) > 3900:
            chunks.append(line[:3900])
            line = line[3900:]
        if len(cur) + len(line) + 1 > 3900:
            chunks.append(cur)
            cur = ""
        cur += ("\n" if cur else "") + line
    if cur:
        chunks.append(cur)
    sent = []
    for i, c in enumerate(chunks[:8]):
        sent.append(await (bot.reply(msg, c) if i == 0 else bot.send(msg.chat, c)))
    return sent


# ---------------------------------------------------------------- registration
def register(bot, brain=None):
    brain = brain or Brain(bot.cfg)
    bot.brain = brain
    trig = bot.cfg.ai_trigger
    trigger_re = re.compile(r"^\s*" + re.escape(trig) + r"(?:[\s،,:!؟?]+(.*))?$", re.S)

    @bot.command(trigger_re.pattern)
    async def ai_owner(bot, m):
        prompt = (m.match.group(1) or "").strip()
        if prompt in RESERVED:
            bot.st.guests_enabled = prompt == "روشن"
            await bot.save_db()
            return await bot.reply(m, REPLY_PREFIX + ("پاسخ به افراد دارای دسترسی روشن شد." if bot.st.guests_enabled
                                                      else "پاسخ به افراد دارای دسترسی خاموش شد (خودت همچنان جواب می‌گیری)."))
        if not prompt:
            if not m.reply_to:
                return await bot.reply(m, REPLY_PREFIX + "جانم؟ 😄")
            prompt = "به این پیام ریپلای‌شده خودت یه جواب باحال و مناسب بده (به خود فرستنده‌اش)."
        await brain.throttle()
        try:
            text = await handle_owner(bot, brain, m, prompt)
        except Exception as e:
            text = f"❌ خطا: {e}"
        sent = await send_long(bot, m, text)
        if m.auto_clean:
            await asyncio.sleep(bot.cfg.auto_clean_delay)
            await bot.delete(m.chat, [m.id] + [s for s in sent if s])
        return sent

    async def ai_guest_watcher(bot, m, own_echo):
        if m.out or not bot.st.guests_enabled or not m.author or m.author not in bot.st.ai_access:
            return None
        mt = trigger_re.match(m.text or "")
        if not mt or not (mt.group(1) or "").strip():
            return None
        now = time.time()
        if now - brain.last_call.get(m.author, 0) < GUEST_COOLDOWN:
            return None
        brain.last_call[m.author] = now
        name, _ = await A.info_of(bot, m.author)
        await brain.throttle()
        try:
            text = await handle_guest(bot, brain, m, mt.group(1).strip(), name)
        except Exception as e:
            log.warning("AI guest error: %s", e)
            return None
        return await send_long(bot, m, text)

    bot.watchers.append(ai_guest_watcher)

    async def _target_user(m, arg):
        arg = (arg or "").strip()
        if not arg:
            r = await bot.replied(m)
            return (r.author, (await A.info_of(bot, r.author))[0]) if r and r.author else None
        return await A.resolve_target(bot, fa_to_en_digits(arg) if not arg.startswith("@") else arg, m)

    @bot.command(r"^دسترسی(?:\s+(\S+))?$")
    async def grant_access(bot, m):
        try:
            t = await _target_user(m, m.match.group(1))
        except LookupError as e:
            return await bot.reply(m, f"❌ کاربر پیدا نشد: {e}")
        if t is None:
            return await bot.reply(m, "روی پیام کسی ریپلای کن یا بنویس: دسترسی @یوزرنیم / شناسه")
        guid, title = t
        if chat_kind(guid) != "user":
            return await bot.reply(m, "❌ فقط به کاربر می‌شه دسترسی داد.")
        if guid == bot.owner:
            return await bot.reply(m, "خودت دسترسی کامل داری 🙂")
        bot.st.ai_access[guid] = title
        await bot.save_db()
        await bot.reply(m, f"✅ {title} دسترسی گرفت. حالا با «{trig} ...» جوابش رو می‌دم (فقط گفتگو).")

    @bot.command(r"^حذف دسترسی(?:\s+(\S+))?$")
    async def revoke_access(bot, m):
        arg = (m.match.group(1) or "").strip()
        if arg in bot.st.ai_access:
            guid = arg
        else:
            try:
                t = await _target_user(m, arg)
            except LookupError as e:
                return await bot.reply(m, f"❌ کاربر پیدا نشد: {e}")
            if t is None:
                return await bot.reply(m, "روی پیام کسی ریپلای کن یا بنویس: حذف دسترسی @یوزرنیم / شناسه")
            guid = t[0]
        label = bot.st.ai_access.pop(guid, None)
        if label is None:
            return await bot.reply(m, "این کاربر دسترسی نداشت.")
        await bot.save_db()
        await bot.reply(m, f"🗑 دسترسی {label} برداشته شد.")

    @bot.command(r"^لیست دسترسی$")
    async def list_access(bot, m):
        if not bot.st.ai_access:
            return await bot.reply(m, "هیچ‌کس دسترسی نداره.")
        rows = "\n".join(f"• {v} ({k})" for k, v in bot.st.ai_access.items())
        await bot.reply(m, f"👥 افراد دارای دسترسی (پاسخ‌دهی: {'روشن' if bot.st.guests_enabled else 'خاموش'}):\n{rows}")

    @bot.command(r"^حذف حافظه( همه)?$")
    async def clear_memory(bot, m):
        if m.match.group(1):
            n = len(brain.history)
            brain.history.clear()
            return await bot.reply(m, f"🧹 حافظه همه چت‌ها پاک شد ({n} گفتگو).")
        for k in [k for k in brain.history if k[0] == m.chat]:
            brain.history.pop(k, None)
        await bot.reply(m, "🧹 حافظه ربات توی این چت پاک شد.")

    @bot.command(r"^وضعیت حساب(?:‌|\s)?ها$")
    async def providers_cmd(bot, m):
        await bot.reply(m, "🔌 حساب‌های هوش مصنوعی:\n" + brain.status())

    if not brain.providers:
        log.warning("هوش مصنوعی: CF_ACCOUNT_ID یا CF_API_TOKEN تنظیم نشده؛ «%s» خطا می‌دهد.", trig)
    return brain
