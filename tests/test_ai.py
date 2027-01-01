# -*- coding: utf-8 -*-
"""تست لایه هوش مصنوعی؛ درخواست HTTP به Cloudflare کاملاً mock می‌شود (هیچ کلید واقعی استفاده نمی‌شود)."""
import asyncio
import json
import time
import unittest
from unittest import mock

from fakes import ALICE, BOB, GROUP, OWNER, make_bot, other_msg, owner_msg

import ai


def prov(n):
    return [{"name": f"حساب {i + 1}", "acc": f"acc{i + 1}", "tok": f"tok{i + 1}", "until": 0.0, "fails": 0,
             "calls": 0, "last_err": ""} for i in range(n)]


def text_reply(t):
    return {"choices": [{"message": {"role": "assistant", "content": t}}]}


def tool_reply(name, args, cid="c1"):
    return {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
        {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}}]}


class FakeCF:
    """جایگزین ai._cf_post: اسکریپت جواب‌ها و ثبت درخواست‌ها."""
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    async def __call__(self, url, token, body):
        self.requests.append((url, token, body))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.brain_holder = None
        self.bot, self.api = make_bot(with_ai=True)
        self.brain = self.bot.brain
        self.brain.providers = prov(2)
        ai.GLOBAL_GAP = 0

    def patch_cf(self, *responses):
        cf = FakeCF(*responses)
        p = mock.patch.object(ai, "_cf_post", cf)
        p.start()
        self.addCleanup(p.stop)
        return cf

    async def owner(self, text, chat=GROUP, reply_to=None):
        m = owner_msg(self.api, chat, text, reply_to)
        await self.bot.dispatch(m)
        return m

    def last_text(self):
        return self.api.called("send_text")[-1][2]


class TestProviders(Base):
    async def test_request_shape(self):
        cf = self.patch_cf(text_reply("سلام رفیق"))
        await self.owner("ربات سلام")
        url, tok, body = cf.requests[0]
        self.assertEqual(url, "https://api.cloudflare.com/client/v4/accounts/acc1/ai/v1/chat/completions")
        self.assertEqual(tok, "tok1")
        self.assertEqual(body["model"], "@cf/openai/gpt-oss-120b")
        self.assertEqual(body["temperature"], 0.8)
        self.assertTrue(body["tools"])
        self.assertIn("ربات امیر", body["messages"][0]["content"])
        self.assertTrue(self.last_text().startswith("🤖 سلام رفیق"))

    async def test_quota_429_skips_until_utc_midnight(self):
        cf = self.patch_cf(ai.HTTPStatusError(429, "rate limited"), text_reply("اوکی"))
        await self.owner("ربات چطوری")
        self.assertEqual([r[1] for r in cf.requests], ["tok1", "tok2"])
        self.assertEqual(self.brain.providers[0]["until"], ai.next_utc_midnight())
        self.assertEqual(self.brain.cur, 1)
        self.assertIn("کنار گذاشته", self.brain.status())
        # درخواست بعدی مستقیم سراغ حساب ۲ می‌ره
        cf.responses.append(text_reply("باز"))
        await self.owner("ربات دوباره")
        self.assertEqual(cf.requests[-1][1], "tok2")

    async def test_quota_text_and_4006(self):
        self.assertTrue(ai.is_quota_error(400, '{"errors":[{"code":4006,"message":"daily free allocation of neurons"}]}'))
        self.assertFalse(ai.is_quota_error(500, "oops"))
        self.assertEqual(ai.next_utc_midnight(86400 * 5 + 10), 86400 * 6)

    async def test_all_exhausted(self):
        for p in self.brain.providers:
            p["until"] = time.time() + 999
        self.patch_cf()
        await self.owner("ربات سلام")
        self.assertIn("سهمیه", self.last_text())

    async def test_400_raises_error(self):
        self.patch_cf(ai.HTTPStatusError(400, "bad request"))
        await self.owner("ربات سلام")
        self.assertIn("❌ خطا", self.last_text())

    async def test_network_error_falls_back(self):
        cf = self.patch_cf(asyncio.TimeoutError(), text_reply("رسیدم"))
        await self.owner("ربات سلام")
        self.assertEqual(len(cf.requests), 2)
        self.assertIn("رسیدم", self.last_text())

    async def test_no_providers(self):
        self.brain.providers = []
        await self.owner("ربات سلام")
        self.assertIn("CF_ACCOUNT_ID", self.last_text())

    def test_config_providers_env(self):
        from config import Config
        env = {"CF_ACCOUNT_ID": "a1", "CF_API_TOKEN": "t1", "CF_ACCOUNT_ID_2": "a2", "CF_API_TOKEN_2": "t2",
               "CF_ACCOUNT_ID_4": "a4", "CF_API_TOKEN_4": "t4", "CF_ACCOUNT_ID_3": "a3"}
        with mock.patch.dict("os.environ", env, clear=False):
            ps = Config.providers()
        self.assertEqual([p["acc"] for p in ps], ["a1", "a2", "a4"])


class TestOwnerFlow(Base):
    async def test_context_includes_replied_and_recent(self):
        other_msg(self.api, GROUP, "پیام قبلی", BOB)
        r = other_msg(self.api, GROUP, "نظرت چیه؟", ALICE)
        cf = self.patch_cf(text_reply("خوبه"))
        await self.owner("ربات", reply_to=r.id)
        body = cf.requests[0][2]
        sys, user = body["messages"][0]["content"], body["messages"][-1]["content"]
        self.assertIn("پیام قبلی", sys)
        self.assertIn("نظرت چیه؟", user)
        self.assertIn(ALICE, user)
        self.assertIn("«تگ»", sys)

    async def test_bare_trigger(self):
        self.patch_cf()
        await self.owner("ربات")
        self.assertIn("جانم", self.last_text())

    async def test_guest_toggle(self):
        await self.owner("ربات خاموش")
        self.assertFalse(self.bot.st.guests_enabled)
        await self.owner("ربات روشن")
        self.assertTrue(self.bot.st.guests_enabled)

    async def test_history_kept(self):
        cf = self.patch_cf(text_reply("یک"), text_reply("دو"))
        await self.owner("ربات اول")
        await self.owner("ربات دوم")
        msgs = cf.requests[1][2]["messages"]
        self.assertTrue(any(m["role"] == "assistant" and m["content"] == "یک" for m in msgs))


class TestToolDispatch(Base):
    async def run_tool(self, name, args, reply_to=None, chat=GROUP, follow=None):
        resp = [tool_reply(name, args)] + ([text_reply(follow)] if follow else [])
        cf = self.patch_cf(*resp)
        m = await self.owner("ربات کار", chat=chat, reply_to=reply_to)
        return cf, m

    async def test_block_user_with_reply_and_autoclean(self):
        r = other_msg(self.api, GROUP, "x", ALICE)
        cf, m = await self.run_tool("block_user", {"target": "reply"}, reply_to=r.id)
        self.assertEqual(self.api.called("block")[-1], ("block", ALICE, "Block"))
        self.assertIn("بلاک شد", self.api.called("send_text")[-1][2])
        self.assertIn(m.id, self.api.called("delete")[-1][2])         # auto-clean
        self.assertEqual(len(cf.requests), 1)                         # نتیجه ساده: بدون درخواست دوم

    async def test_send_message_now_and_delayed(self):
        await self.run_tool("send_message", {"target": "@alice", "text": "سلام"})
        self.assertIn((ALICE, "سلام"), [(c[1], c[2]) for c in self.api.called("send_text")])
        await self.run_tool("send_message", {"target": "@alice", "text": "بعدا", "delay_minutes": 10})
        self.assertEqual(self.bot.st.scheduled[-1]["chat"], ALICE)

    async def test_remind_me(self):
        await self.run_tool("remind_me", {"minutes": 3, "text": "قرص"})
        self.assertEqual(self.bot.st.scheduled[-1]["chat"], OWNER)
        self.assertIn("یادت میندازم", self.last_text())

    async def test_read_messages_gets_followup(self):
        other_msg(self.api, GROUP, "خبر مهم", BOB)
        cf, _ = await self.run_tool("read_messages", {"target": "here", "count": 5}, follow="خلاصه: خبر مهم")
        self.assertEqual(len(cf.requests), 2)
        tool_msg = cf.requests[1][2]["messages"][-1]
        self.assertEqual(tool_msg["role"], "tool")
        self.assertIn("خبر مهم", tool_msg["content"])
        self.assertIn("خلاصه", self.last_text())

    async def test_member_actions(self):
        r = other_msg(self.api, GROUP, "x", BOB)
        await self.run_tool("kick_member", {"target": "reply"}, reply_to=r.id)
        self.assertEqual([c[3] for c in self.api.called("ban_member")], ["Set", "Unset"])
        await self.run_tool("mute_member", {"target": "reply", "minutes": 60}, reply_to=r.id)
        self.assertIn(BOB, self.bot.st.member_mutes[GROUP])

    async def test_mute_chat_pin_seen(self):
        await self.run_tool("mute_chat", {"target": "here"})
        self.assertEqual(self.api.called("set_chat_action")[-1][2], "Mute")
        r = other_msg(self.api, GROUP, "x", BOB)
        await self.run_tool("pin_message", {}, reply_to=r.id)
        self.assertEqual(self.api.called("pin")[-1][3], "Pin")
        await self.run_tool("mark_read", {"target": "here"})
        self.assertTrue(self.api.called("seen"))

    async def test_unsupported_tools_polite(self):
        for name, args in [("list_mentions", {"target": "all"}), ("mark_read", {"target": "here", "only_mentions": True}),
                           ("archive_chat", {"target": "here"}), ("unarchive_chat", {"target": "here"}),
                           ("search_messages", {"target": "all", "query": "x"})]:
            with self.subTest(name=name):
                cf, _ = await self.run_tool(name, args, follow="x" if name in ai.READ_TOOLS else None)
                res = cf.requests[-1][2]["messages"][-1]["content"] if len(cf.requests) > 1 else self.last_text()
                self.assertIn("پشتیبانی نمی‌شه", res)
                self.assertNotIn("منشن", self.last_text())

    async def test_unknown_tool_and_lookup_error(self):
        await self.run_tool("fly_to_moon", {})
        self.assertIn("وجود ندارد", self.last_text())
        await self.run_tool("block_user", {"target": "ناشناس_زیاد"})
        self.assertIn("پیدا نکردم", self.last_text())

    async def test_react_and_edit(self):
        r = other_msg(self.api, GROUP, "x", BOB)
        await self.run_tool("react_message", {"emoji": "🔥"}, reply_to=r.id)
        self.assertEqual(self.api.called("react")[-1][3], "4")
        mine = owner_msg(self.api, GROUP, "غلط")
        await self.run_tool("edit_replied_message", {"text": "درست"}, reply_to=mine.id)
        self.assertEqual(self.api.called("edit_text")[-1], ("edit_text", GROUP, mine.id, "درست"))

    async def test_every_tool_dispatches(self):
        """هر ابزار تعریف‌شده یک شاخه در run_action دارد (None برنمی‌گرداند)."""
        r = other_msg(self.api, GROUP, "x", BOB)
        m = owner_msg(self.api, GROUP, "ربات", reply_to=r.id)
        self.api.chat_list = [{"object_guid": GROUP, "abs_object": {"title": "گروه تست"}}]
        defaults = {"target": "here", "text": "t", "query": "q", "minutes": 1, "emoji": "👍"}
        for t in ai.TOOLS:
            name = t["function"]["name"]
            with self.subTest(tool=name):
                args = dict(defaults)
                if name in ("block_user", "unblock_user", "kick_member", "ban_member", "unban_member",
                            "mute_member", "unmute_member", "chat_info"):
                    args["target"] = "reply"
                try:
                    res = await ai.run_action(self.bot, name, args, m)
                except LookupError:
                    res = "lookup"
                self.assertIsNotNone(res)


class TestGuests(Base):
    async def test_grant_list_revoke(self):
        r = other_msg(self.api, GROUP, "x", ALICE)
        await self.owner("دسترسی", reply_to=r.id)
        self.assertIn(ALICE, self.bot.st.ai_access)
        await self.owner("لیست دسترسی")
        self.assertIn(ALICE, self.last_text())
        await self.owner(f"حذف دسترسی {ALICE}")
        self.assertNotIn(ALICE, self.bot.st.ai_access)
        await self.owner("دسترسی @alice")
        self.assertIn(ALICE, self.bot.st.ai_access)
        await self.owner("حذف دسترسی @alice")
        self.assertNotIn(ALICE, self.bot.st.ai_access)
        await self.owner(f"دسترسی {OWNER}")
        self.assertIn("دسترسی کامل", self.last_text())
        await self.owner(f"دسترسی {GROUP}")
        self.assertIn("فقط به کاربر", self.last_text())

    async def test_guest_chat_only_no_tools(self):
        self.bot.st.ai_access[ALICE] = "آلیس"
        cf = self.patch_cf(text_reply("سلام آلیس"))
        m = other_msg(self.api, GROUP, "ربات بلاکش کن", ALICE)
        await self.bot.dispatch(m)
        self.assertNotIn("tools", cf.requests[0][2])
        self.assertFalse(self.api.called("block"))
        self.assertEqual(self.api.called("send_text")[-1][3], m.id)
        self.assertIn("سلام آلیس", self.last_text())

    async def test_guest_without_access_or_disabled_or_cooldown(self):
        cf = self.patch_cf(text_reply("a"), text_reply("b"))
        await self.bot.dispatch(other_msg(self.api, GROUP, "ربات سلام", BOB))
        self.assertEqual(len(cf.requests), 0)
        self.bot.st.ai_access[ALICE] = "آلیس"
        self.bot.st.guests_enabled = False
        await self.bot.dispatch(other_msg(self.api, GROUP, "ربات سلام", ALICE))
        self.assertEqual(len(cf.requests), 0)
        self.bot.st.guests_enabled = True
        await self.bot.dispatch(other_msg(self.api, GROUP, "ربات سلام", ALICE))
        await self.bot.dispatch(other_msg(self.api, GROUP, "ربات دوباره", ALICE))   # cooldown
        self.assertEqual(len(cf.requests), 1)

    async def test_guest_json_reply_stripped(self):
        self.bot.st.ai_access[ALICE] = "آلیس"
        self.patch_cf(text_reply('{"reply": "فقط متن"}'))
        await self.bot.dispatch(other_msg(self.api, GROUP, "ربات هی", ALICE))
        self.assertEqual(self.last_text(), "🤖 فقط متن")

    async def test_memory_and_status(self):
        self.brain.history[(GROUP, "owner")] = [{"role": "user", "content": "x"}]
        self.brain.history[(BOB, "owner")] = [{"role": "user", "content": "y"}]
        await self.owner("حذف حافظه")
        self.assertNotIn((GROUP, "owner"), self.brain.history)
        await self.owner("حذف حافظه همه")
        self.assertEqual(self.brain.history, {})
        await self.owner("وضعیت حساب‌ها")
        self.assertIn("حساب 1", self.last_text())


class TestHealth(unittest.IsolatedAsyncioTestCase):
    async def test_health_ok(self):
        import aiohttp
        from health import start_health
        runner = await start_health(18765, "127.0.0.1")
        try:
            async with aiohttp.ClientSession() as s:
                async with s.get("http://127.0.0.1:18765/") as r:
                    self.assertEqual((r.status, await r.text()), (200, "OK"))
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    unittest.main()
