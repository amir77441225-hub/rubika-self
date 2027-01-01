# -*- coding: utf-8 -*-
"""لایه نازک روی rubpy: فراخوانی خام متدهای روبیکا با تلاش مجدد (HTTP گاهی ناپایداره)."""
import asyncio
import logging
import random
import time

log = logging.getLogger("rubika_self.api")

RETRYABLE_DET = {"TOO_REQUESTS", "SERVER_ERROR", "ERROR_TRY_AGAIN", "INTERNAL_PROBLEM"}


class APIError(Exception):
    def __init__(self, method, status_det, raw=None):
        super().__init__(f"{method}: {status_det}")
        self.method = method
        self.status_det = status_det or "UNKNOWN"
        self.raw = raw


def _det(exc):
    arg = exc.args[0] if exc.args else None
    if isinstance(arg, dict):
        return arg.get("status_det") or arg.get("status")
    return type(exc).__name__.upper()


class RubikaAPI:
    def __init__(self, client, retries=3, backoff=1.0):
        self.client = client
        self.retries = retries
        self.backoff = backoff

    async def call(self, method, data=None):
        last = None
        for attempt in range(self.retries):
            try:
                res = await self.client.builder(method, input=data or {}, dict=True)
                if res is None:
                    raise ConnectionError("empty response")
                return res
            except Exception as e:  # noqa
                det = _det(e)
                name = type(e).__name__
                retry = isinstance(e, (ConnectionError, asyncio.TimeoutError, OSError)) or \
                    det in RETRYABLE_DET or name in ("TooRequests", "ServerError")
                if not retry:
                    raise APIError(method, det, e)
                last = e
                log.warning("%s failed (%s/%s): %s", method, attempt + 1, self.retries, det)
                await asyncio.sleep(self.backoff * (2 ** attempt))
        raise APIError(method, _det(last) if last else "FAILED", last)

    # ---------------------------------------------------------------- messages
    def _md(self, text):
        try:
            return self.client.markdown.to_metadata(text)
        except Exception:
            return {"text": text}

    async def send_text(self, guid, text, reply_to=None, md=True):
        data = {"object_guid": guid, "rnd": random.randint(100000, 999999999)}
        data.update(self._md(text) if md else {"text": text})
        if reply_to:
            data["reply_to_message_id"] = str(reply_to)
        res = await self.call("sendMessage", data)
        mu = (res or {}).get("message_update") or {}
        return str(mu.get("message_id") or "")

    async def edit_text(self, guid, message_id, text, md=True):
        data = {"object_guid": guid, "message_id": str(message_id)}
        data.update(self._md(text) if md else {"text": text})
        return await self.call("editMessage", data)

    async def delete(self, guid, ids, scope="Global"):
        ids = [str(i) for i in (ids if isinstance(ids, (list, tuple, set)) else [ids]) if i]
        if not ids:
            return None
        return await self.call("deleteMessages", {"object_guid": guid, "message_ids": ids, "type": scope})

    async def forward(self, src, dst, ids):
        return await self.call("forwardMessages", {"from_object_guid": src, "to_object_guid": dst,
                                                   "message_ids": [str(i) for i in ids],
                                                   "rnd": random.randint(100000, 999999999)})

    async def messages_by_id(self, guid, ids):
        res = await self.call("getMessagesByID", {"object_guid": guid, "message_ids": [str(i) for i in ids]})
        return res.get("messages") or []

    async def messages_after(self, guid, min_id, limit=50):
        res = await self.call("getMessages", {"object_guid": guid, "sort": "FromMin",
                                              "min_id": str(min_id), "limit": limit})
        return res.get("messages") or []

    async def messages_before(self, guid, max_id, limit=20):
        res = await self.call("getMessages", {"object_guid": guid, "sort": "FromMax",
                                              "max_id": str(max_id), "limit": limit})
        return res.get("messages") or []

    async def pin(self, guid, mid, action="Pin"):
        return await self.call("setPinMessage", {"object_guid": guid, "message_id": str(mid), "action": action})

    async def react(self, guid, mid, reaction_id, action="Add"):
        return await self.call("actionOnMessageReaction", {"object_guid": guid, "message_id": str(mid),
                                                           "action": action, "reaction_id": str(reaction_id)})

    async def search(self, guid, text):
        res = await self.call("searchChatMessages", {"object_guid": guid, "search_text": text, "type": "Text"})
        return [str(x) for x in (res.get("message_ids") or [])]

    # ---------------------------------------------------------------- chats
    async def chats_updates(self, state):
        return await self.call("getChatsUpdates", {"state": int(state)})

    async def messages_updates(self, guid, state):
        return await self.call("getMessagesUpdates", {"object_guid": guid, "state": int(state)})

    async def get_chats(self, start_id=None):
        return await self.call("getChats", {"start_id": start_id})

    async def seen(self, seen_list):
        return await self.call("seenChats", {"seen_list": seen_list})

    async def set_chat_action(self, guid, action):
        return await self.call("setActionChat", {"object_guid": guid, "action": action})

    async def delete_history(self, guid, last_message_id):
        return await self.call("deleteChatHistory", {"object_guid": guid, "last_message_id": str(last_message_id)})

    async def block(self, user_guid, action="Block"):
        return await self.call("setBlockUser", {"user_guid": user_guid, "action": action})

    async def ban_member(self, chat_guid, member_guid, action="Set"):
        if chat_guid.startswith("c0"):
            return await self.call("banChannelMember", {"channel_guid": chat_guid, "member_guid": member_guid,
                                                        "action": action})
        return await self.call("banGroupMember", {"group_guid": chat_guid, "member_guid": member_guid,
                                                  "action": action})

    async def leave(self, guid):
        if guid.startswith("c0"):
            return await self.call("joinChannelAction", {"channel_guid": guid, "action": "Remove"})
        return await self.call("leaveGroup", {"group_guid": guid})

    async def channel_action(self, guid, action):
        return await self.call("joinChannelAction", {"channel_guid": guid, "action": action})

    async def join_link(self, link):
        if "joinc/" in link or "/channel/" in link:
            return await self.call("joinChannelByLink", {"hash_link": link.rstrip("/").split("/")[-1]})
        return await self.call("joinGroup", {"hash_link": link.rstrip("/").split("/")[-1]})

    # ---------------------------------------------------------------- users / info
    async def me(self):
        return await self.call("getUserInfo", {"user_guid": self.client.guid})

    async def info(self, guid):
        if guid.startswith("u0"):
            return await self.call("getUserInfo", {"user_guid": guid})
        if guid.startswith("g0"):
            return await self.call("getGroupInfo", {"group_guid": guid})
        if guid.startswith("c0"):
            return await self.call("getChannelInfo", {"channel_guid": guid})
        if guid.startswith("b0"):
            return await self.call("getBotInfo", {"bot_guid": guid})
        raise APIError("getInfo", "INVALID_GUID")

    async def by_username(self, username):
        return await self.call("getObjectByUsername", {"username": username.lstrip("@")})

    async def update_profile(self, first_name):
        return await self.call("updateProfile", {"first_name": first_name, "updated_parameters": ["first_name"]})

    async def reactions(self):
        res = await self.call("getAvailableReactions", {})
        return res.get("reactions") or []


def now():
    return time.time()
