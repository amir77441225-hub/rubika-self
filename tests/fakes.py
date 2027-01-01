# -*- coding: utf-8 -*-
"""کلاینت ساختگی روبیکا برای تست‌ها (بدون شبکه)."""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api import APIError  # noqa: E402
from config import Config  # noqa: E402
from core import Bot, Msg  # noqa: E402

OWNER = "u0OWNER0000000000000000000000000"
ALICE = "u0ALICE0000000000000000000000000"
BOB = "u0BOB000000000000000000000000000"
GROUP = "g0GROUP0000000000000000000000000"
CHANNEL = "c0CHAN00000000000000000000000000"


class FakeAPI:
    def __init__(self):
        self.calls = []
        self.store = {}            # chat -> {mid(int): raw}
        self.next_id = 1000
        self.names = {OWNER: {"user_guid": OWNER, "first_name": "امیر"},
                      ALICE: {"user_guid": ALICE, "first_name": "آلیس", "username": "alice"},
                      BOB: {"user_guid": BOB, "first_name": "باب"},
                      GROUP: {"group_guid": GROUP, "group_title": "گروه تست"},
                      CHANNEL: {"channel_guid": CHANNEL, "channel_title": "کانال تست"}}
        self.fail = {}             # method -> APIError to raise
        self.chats_updates_queue = []
        self.messages_updates_map = {}
        self.chat_list = []
        self.search_result = []
        self.first_name = "امیر"

    def _rec(self, name, *args):
        self.calls.append((name,) + args)
        if name in self.fail:
            raise self.fail[name]

    def called(self, name):
        return [c for c in self.calls if c[0] == name]

    def add(self, chat, text, author, reply_to=None, mid=None, t=2000000000, type_="Text"):
        mid = mid or self.next_id
        self.next_id = max(self.next_id, int(mid)) + 1
        raw = {"message_id": str(mid), "text": text, "author_object_guid": author, "time": str(t), "type": type_}
        if reply_to:
            raw["reply_to_message_id"] = str(reply_to)
        self.store.setdefault(chat, {})[int(mid)] = raw
        return raw

    # ---- messages
    async def send_text(self, guid, text, reply_to=None, md=True):
        self._rec("send_text", guid, text, reply_to)
        raw = self.add(guid, text, OWNER, reply_to)
        return raw["message_id"]

    async def edit_text(self, guid, mid, text, md=True):
        self._rec("edit_text", guid, str(mid), text)
        return {}

    async def delete(self, guid, ids, scope="Global"):
        ids = [str(i) for i in (ids if isinstance(ids, (list, tuple, set)) else [ids]) if i]
        self._rec("delete", guid, ids)
        for i in ids:
            self.store.get(guid, {}).pop(int(i), None)
        return {}

    async def forward(self, src, dst, ids):
        self._rec("forward", src, dst, list(ids))
        return {}

    async def messages_by_id(self, guid, ids):
        self._rec("messages_by_id", guid, list(ids))
        box = self.store.get(guid, {})
        return [box[int(i)] for i in ids if int(i) in box]

    async def messages_after(self, guid, min_id, limit=50):
        self._rec("messages_after", guid, str(min_id))
        box = self.store.get(guid, {})
        return [box[k] for k in sorted(box) if k > int(min_id)][:limit]

    async def messages_before(self, guid, max_id, limit=20):
        self._rec("messages_before", guid, str(max_id), limit)
        box = self.store.get(guid, {})
        return [box[k] for k in sorted(box, reverse=True) if k <= int(max_id)][:limit]

    async def pin(self, guid, mid, action="Pin"):
        self._rec("pin", guid, str(mid), action)

    async def react(self, guid, mid, rid, action="Add"):
        self._rec("react", guid, str(mid), str(rid))

    async def search(self, guid, text):
        self._rec("search", guid, text)
        return list(self.search_result)

    # ---- chats
    async def chats_updates(self, state):
        self._rec("chats_updates", state)
        if self.chats_updates_queue:
            return self.chats_updates_queue.pop(0)
        return {"chats": [], "new_state": state + 3, "timestamp": state + 5}

    async def messages_updates(self, guid, state):
        self._rec("messages_updates", guid, state)
        return self.messages_updates_map.get(guid, {"updated_messages": [], "new_state": state + 3})

    async def get_chats(self, start_id=None):
        self._rec("get_chats", start_id)
        return {"chats": self.chat_list, "has_continue": False}

    async def seen(self, seen_list):
        self._rec("seen", seen_list)

    async def set_chat_action(self, guid, action):
        self._rec("set_chat_action", guid, action)

    async def delete_history(self, guid, last):
        self._rec("delete_history", guid, str(last))

    async def block(self, guid, action="Block"):
        self._rec("block", guid, action)

    async def ban_member(self, chat, member, action="Set"):
        self._rec("ban_member", chat, member, action)

    async def leave(self, guid):
        self._rec("leave", guid)

    async def channel_action(self, guid, action):
        self._rec("channel_action", guid, action)

    async def join_link(self, link):
        self._rec("join_link", link)

    # ---- users
    async def me(self):
        self._rec("me")
        return {"user": {"user_guid": OWNER, "first_name": self.first_name}}

    async def info(self, guid):
        self._rec("info", guid)
        obj = self.names.get(guid)
        if not obj:
            raise APIError("getInfo", "INVALID_INPUT")
        key = {"u0": "user", "g0": "group", "c0": "channel", "b0": "bot"}[guid[:2]]
        return {key: obj}

    async def by_username(self, username):
        self._rec("by_username", username)
        for g, o in self.names.items():
            if o.get("username") == username.lstrip("@"):
                return {"exist": True, "type": "User", "user": o}
        return {"exist": False}

    async def update_profile(self, first_name):
        self._rec("update_profile", first_name)
        self.first_name = first_name

    async def reactions(self):
        return []


def make_config(**over):
    os.environ.setdefault("TZ_NAME", "Asia/Tehran")
    cfg = Config()
    cfg.data_file = os.path.join(tempfile.mkdtemp(), "data.json")
    cfg.db_in_saved = False
    cfg.name_clock = False
    cfg.auto_clean_delay = 0
    cfg.poll_interval = 0
    cfg.only_chats = set()
    for k, v in over.items():
        setattr(cfg, k, v)
    return cfg


def make_bot(with_ai=False, brain=None, **over):
    import handlers
    api = FakeAPI()
    bot = Bot(api, make_config(**over), OWNER)
    bot.owner_name = "امیر"
    handlers.register(bot)
    if with_ai:
        import ai
        ai.register(bot, brain)
    return bot, api


def owner_msg(api, chat, text, reply_to=None):
    raw = api.add(chat, text, OWNER, reply_to)
    return Msg.from_raw(chat, raw, OWNER)


def other_msg(api, chat, text, author=ALICE, reply_to=None):
    raw = api.add(chat, text, author, reply_to)
    return Msg.from_raw(chat, raw, OWNER)
