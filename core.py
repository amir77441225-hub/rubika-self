# -*- coding: utf-8 -*-
"""هسته سلف‌بات روبیکا: وضعیت، ذخیره‌سازی، پولینگ HTTP و پخش پیام‌ها بین هندلرها."""
import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from api import APIError

log = logging.getLogger("rubika_self")

FA_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
DB_TAG = "#DB_RUBIKA_SELF"
GUID_RE = re.compile(r"^[ugcbs]0[0-9A-Za-z]{20,40}$")


def fa_to_en_digits(text):
    return (text or "").translate(FA_DIGITS)


def to_double_struck(text):
    return "".join("𝟘𝟙𝟚𝟛𝟜𝟝𝟞𝟟𝟠𝟡"[int(c)] if c.isdigit() and c.isascii() else c for c in text)


def strip_clock(name):
    parts = (name or "").rsplit(" ", 1)
    if len(parts) == 2 and re.fullmatch(r"[0-9𝟘-𝟡]+:[0-9𝟘-𝟡]+", parts[1]):
        return parts[0]
    return name or ""


def chat_kind(guid):
    return {"u0": "user", "g0": "group", "c0": "channel", "b0": "bot", "s0": "service"}.get((guid or "")[:2], "other")


@dataclass
class Msg:
    chat: str
    id: str
    text: str = ""
    author: str = ""
    out: bool = False
    reply_to: str = ""
    time: int = 0
    type: str = "Text"
    raw: dict = field(default_factory=dict)
    match: object = None
    auto_clean: bool = False

    @property
    def kind(self):
        return chat_kind(self.chat)

    @property
    def is_group(self):
        return self.kind == "group"

    @classmethod
    def from_raw(cls, chat, raw, owner):
        author = raw.get("author_object_guid") or ""
        return cls(chat=chat, id=str(raw.get("message_id") or ""), text=raw.get("text") or "",
                   author=author, out=(author == owner), reply_to=str(raw.get("reply_to_message_id") or ""),
                   time=int(raw.get("time") or 0), type=raw.get("type") or "Text", raw=raw)


class State:
    """تنظیمات ماندگار (همان کلیدهای نسخه تلگرام که روی روبیکا معنی دارن)."""
    KEYS = {
        "anti_delete_active": False, "anti_delete_targets": {}, "keyword_alert_active": False,
        "keywords": [], "reactions": {}, "ai_access": {}, "guests_enabled": True,
        "name_clock": None, "member_mutes": {}, "scheduled": [],
    }

    def __init__(self):
        for k, v in self.KEYS.items():
            setattr(self, k, json.loads(json.dumps(v)))

    def dump(self):
        return {k: getattr(self, k) for k in self.KEYS}

    def load(self, data):
        for k in self.KEYS:
            if k in (data or {}):
                setattr(self, k, data[k])


class Bot:
    def __init__(self, api, config, owner_guid):
        self.api = api
        self.cfg = config
        self.owner = owner_guid
        self.saved = owner_guid            # Saved Messages = چت با خودِ اکانت
        self.st = State()
        self.tz = ZoneInfo(config.tz)
        self.commands = []                 # (regex, func)
        self.watchers = []                 # func(bot, msg) روی هر پیام جدید
        self.delete_watchers = []          # func(bot, chat, mid)
        self.cache = {}                    # chat -> {mid: Msg}
        self.sent_ids = set()
        self.recent_sent = []              # (chat, text, ts)
        self.known_last = {}               # chat -> last processed message_id (int)
        self.chat_ts = {}                  # chat -> time_string
        self.msg_state = {}                # chat -> state برای getMessagesUpdates
        self.seen_deleted = set()
        self.seen_edits = set()
        self.state = 0
        self.server_start = 0
        self.running = True
        self.db_msg_id = None
        self.reaction_ids = dict(DEFAULT_REACTIONS)
        self.owner_name = config.owner_name or "صاحب اکانت"
        self.tasks = set()
        self.handled = []                  # لاگ دستورات اجراشده (برای تست)

    # ---------------------------------------------------------------- registry
    def command(self, pattern):
        rx = re.compile(pattern, re.S)

        def deco(fn):
            self.commands.append((rx, fn))
            return fn
        return deco

    def spawn(self, coro):
        t = asyncio.ensure_future(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return t

    # ---------------------------------------------------------------- storage
    async def load_db(self):
        data = None
        if os.path.exists(self.cfg.data_file):
            try:
                with open(self.cfg.data_file, encoding="utf-8") as f:
                    data = json.load(f)
            except Exception as e:
                log.warning("data file unreadable: %s", e)
        if self.cfg.db_in_saved:
            try:
                for m in await self.api.messages_before(self.saved, "9" * 18, 50):
                    t = m.get("text") or ""
                    if t.startswith(DB_TAG):
                        self.db_msg_id = str(m.get("message_id"))
                        if data is None:
                            data = json.loads(t[len(DB_TAG):].strip() or "{}")
                        break
            except Exception as e:
                log.warning("db load from saved failed: %s", e)
        if data:
            self.st.load(data)

    async def save_db(self):
        data = self.st.dump()
        try:
            with open(self.cfg.data_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        except Exception as e:
            log.warning("data file write failed: %s", e)
        if not self.cfg.db_in_saved:
            return
        text = f"{DB_TAG} " + json.dumps(data, ensure_ascii=False)
        try:
            if self.db_msg_id:
                await self.api.edit_text(self.saved, self.db_msg_id, text, md=False)
            else:
                self.db_msg_id = await self.send(self.saved, text, md=False)
        except Exception as e:
            log.warning("db save to saved failed: %s", e)

    # ---------------------------------------------------------------- sending
    async def send(self, chat, text, reply_to=None, md=True):
        text = (text or "").strip() or "👍"
        self.recent_sent.append((chat, text, time.time()))
        self.recent_sent = [x for x in self.recent_sent if time.time() - x[2] < 60][-100:]
        mid = await self.api.send_text(chat, text, reply_to) if md else \
            await self.api.send_text(chat, text, reply_to, md=False)
        if mid:
            self.sent_ids.add(str(mid))
        return mid

    async def reply(self, msg, text):
        return await self.send(msg.chat, text, reply_to=msg.id)

    async def edit(self, chat, mid, text):
        return await self.api.edit_text(chat, mid, text)

    async def delete(self, chat, ids):
        try:
            return await self.api.delete(chat, ids)
        except Exception as e:
            log.warning("delete failed: %s", e)

    async def replied(self, msg):
        """پیام ریپلای‌شده (Msg) یا None."""
        if not msg.reply_to:
            return None
        cached = self.cache.get(msg.chat, {}).get(msg.reply_to)
        if cached:
            return cached
        try:
            ms = await self.api.messages_by_id(msg.chat, [msg.reply_to])
        except Exception:
            return None
        return Msg.from_raw(msg.chat, ms[0], self.owner) if ms else None

    def now(self):
        return datetime.now(self.tz)

    def _is_own_echo(self, m):
        if m.id in self.sent_ids:
            return True
        for chat, text, ts in self.recent_sent:
            if chat == m.chat and time.time() - ts < 20 and text.replace("**", "").replace("`", "").strip() == m.text.strip():
                return True
        return False

    # ---------------------------------------------------------------- dispatch
    async def dispatch(self, m):
        own_echo = m.out and self._is_own_echo(m)
        for w in self.watchers:
            try:
                await w(self, m, own_echo)
            except Exception as e:
                log.warning("watcher %s: %s", getattr(w, "__name__", w), e)
        if not m.out or own_echo:
            return None
        text = (m.text or "").strip()
        for rx, fn in self.commands:
            mt = rx.match(text)
            if mt:
                m.match = mt
                self.handled.append((fn.__name__, m.chat, m.id))
                try:
                    await fn(self, m)
                except Exception as e:
                    log.exception("command %s failed", fn.__name__)
                    try:
                        await self.reply(m, f"❌ خطا: {e}")
                    except Exception:
                        pass
                return fn.__name__
        return None

    # ---------------------------------------------------------------- polling
    def _allowed(self, chat):
        return not self.cfg.only_chats or chat in self.cfg.only_chats

    async def init_polling(self):
        cu = await self.api.chats_updates(int(time.time()) - 150)
        self.state = int(cu.get("new_state") or time.time())
        self.server_start = int(cu.get("timestamp") or self.state)
        for c in cu.get("chats") or []:
            g = c.get("object_guid")
            if not g:
                continue
            self.known_last[g] = int(c.get("last_message_id") or 0)
            self.chat_ts[g] = c.get("time_string")
            self.msg_state[g] = self.state
        if self.saved not in self.known_last and self._allowed(self.saved):
            try:
                ms = await self.api.messages_before(self.saved, "9" * 18, 1)
                self.known_last[self.saved] = max([int(x.get("message_id") or 0) for x in ms] or [0])
                self.msg_state[self.saved] = self.state
            except Exception as e:
                log.warning("saved baseline failed: %s", e)

    OVERLAP = 30

    async def poll_once(self):
        cu = await self.api.chats_updates(max(0, self.state - self.OVERLAP))
        new_state = int(cu.get("new_state") or self.state)
        dispatched = []
        for c in cu.get("chats") or []:
            g = c.get("object_guid")
            if not g or not self._allowed(g):
                continue
            last = int(c.get("last_message_id") or 0)
            known = self.known_last.get(g)
            fresh = []
            try:
                if known is None:
                    raw = await self.api.messages_before(g, last, 20) if last else []
                    fresh = [x for x in raw if int(x.get("time") or 0) >= self.server_start]
                elif last > known:
                    fresh = await self.api.messages_after(g, known, 50)
            except APIError as e:
                log.warning("fetch %s: %s", g[:6], e)
                continue
            base = known or 0
            fresh = sorted((x for x in fresh if int(x.get("message_id") or 0) > base),
                           key=lambda x: int(x.get("message_id")))
            if last or fresh:
                self.known_last[g] = max([base, last] + [int(x["message_id"]) for x in fresh])
            for raw in fresh:
                m = Msg.from_raw(g, raw, self.owner)
                self._cache(m)
                dispatched.append(m)
                self.spawn(self.dispatch(m))
            ts = c.get("time_string")
            if ts != self.chat_ts.get(g) or g not in self.msg_state:
                self.chat_ts[g] = ts
                await self._check_msg_updates(g)
        self.state = new_state
        return dispatched

    def _cache(self, m):
        if m.out and m.id in self.sent_ids:
            return
        box = self.cache.setdefault(m.chat, {})
        box[m.id] = m
        while len(box) > 200:
            box.pop(next(iter(box)))

    async def _check_msg_updates(self, g):
        st = self.msg_state.get(g, self.state)
        try:
            mu = await self.api.messages_updates(g, max(0, st - self.OVERLAP))
        except APIError as e:
            log.warning("msg updates %s: %s", g[:6], e)
            return
        self.msg_state[g] = int(mu.get("new_state") or st)
        for u in mu.get("updated_messages") or []:
            act, mid = u.get("action"), str(u.get("message_id") or "")
            if not mid:
                continue
            if act == "Delete":
                if (g, mid) in self.seen_deleted:
                    continue
                self.seen_deleted.add((g, mid))
                for w in self.delete_watchers:
                    try:
                        await w(self, g, mid)
                    except Exception as e:
                        log.warning("delete watcher: %s", e)
            elif act == "Edit":
                msg = u.get("message") or {}
                key = (g, mid, msg.get("text"))
                if key in self.seen_edits:
                    continue
                self.seen_edits.add(key)
                old = self.cache.get(g, {}).get(mid)
                if old is not None and msg.get("text") is not None:
                    old.text = msg.get("text")

    async def poll_forever(self):
        fails = 0
        while self.running:
            try:
                await self.poll_once()
                fails = 0
                await asyncio.sleep(self.cfg.poll_interval)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                fails += 1
                log.warning("poll error (%s): %s", fails, e)
                await asyncio.sleep(min(30, self.cfg.poll_interval * (2 ** min(fails, 4))))


DEFAULT_REACTIONS = {"❤": "1", "❤️": "1", "👍": "2", "👎": "3", "🔥": "4", "🥰": "5", "👏": "6",
                     "😁": "7", "🤔": "8", "🤯": "9", "😱": "10", "🤬": "11", "😢": "12", "🎉": "13",
                     "🤩": "14", "🤮": "15", "💩": "16", "🙏": "17", "👌": "18", "🕊": "19", "🤡": "20",
                     "🥱": "21", "🇮🇷": "74"}
