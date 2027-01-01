# -*- coding: utf-8 -*-
import asyncio
import unittest

from fakes import ALICE, BOB, GROUP, OWNER, make_bot

from api import APIError, RubikaAPI


def chat(guid, last, ts="t1"):
    return {"object_guid": guid, "last_message_id": str(last), "time_string": ts}


class TestPolling(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot, self.api = make_bot()
        self.api.add(GROUP, "old", ALICE, mid=100, t=1000)
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 100, "t0")], "new_state": 5000,
                                             "timestamp": 5005})
        await self.bot.init_polling()

    async def poll(self):
        res = await self.bot.poll_once()
        await asyncio.sleep(0.01)
        return res

    async def test_baseline_not_reprocessed(self):
        self.assertEqual(self.bot.known_last[GROUP], 100)
        self.assertEqual(self.bot.state, 5000)
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 100, "t0")], "new_state": 5003})
        self.assertEqual(await self.poll(), [])

    async def test_new_messages_dispatched_in_order_and_commands_run(self):
        self.api.add(GROUP, "سلام", ALICE, mid=101, t=5006)
        self.api.add(GROUP, "وضعیت", OWNER, mid=102, t=5007)
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 102, "t1")], "new_state": 5010})
        got = await self.poll()
        self.assertEqual([m.id for m in got], ["101", "102"])
        self.assertEqual(self.bot.known_last[GROUP], 102)
        self.assertIn(("status_cmd", GROUP, "102"), self.bot.handled)
        self.assertEqual(self.bot.state, 5010)
        # state overlap is sent back
        self.assertEqual(self.api.called("chats_updates")[-1][1], 5000 - self.bot.OVERLAP)
        # دوباره همون آپدیت → چیزی دوباره اجرا نمی‌شه
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 102, "t1")], "new_state": 5013})
        n = len(self.bot.handled)
        await self.poll()
        self.assertEqual(len(self.bot.handled), n)

    async def test_bot_reply_not_treated_as_command(self):
        self.api.add(GROUP, "هلپ", OWNER, mid=101, t=5006)
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 101, "t1")], "new_state": 5010})
        await self.poll()
        self.assertEqual(sum(1 for h in self.bot.handled if h[0] == "help_cmd"), 1)
        reply_id = max(self.api.store[GROUP])
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, reply_id, "t2")], "new_state": 5013})
        await self.poll()
        self.assertEqual(sum(1 for h in self.bot.handled if h[0] == "help_cmd"), 1)

    async def test_first_seen_chat_only_new_messages(self):
        self.api.add(BOB, "قدیمی", BOB, mid=50, t=10)
        self.api.add(BOB, "جدید", BOB, mid=51, t=5008)
        self.api.chats_updates_queue.append({"chats": [chat(BOB, 51)], "new_state": 5010})
        got = await self.poll()
        self.assertEqual([m.text for m in got], ["جدید"])

    async def test_only_chats_filter(self):
        self.bot.cfg.only_chats = {OWNER}
        self.api.add(GROUP, "وضعیت", OWNER, mid=101, t=5006)
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 101, "t1")], "new_state": 5010})
        self.assertEqual(await self.poll(), [])
        self.assertFalse([c for c in self.api.calls if c[0] in ("messages_after", "messages_updates")
                          and c[1] == GROUP])

    async def test_anti_delete_reports_to_saved(self):
        self.bot.st.anti_delete_active = True
        self.bot.st.anti_delete_targets = {GROUP: "گروه تست"}
        self.api.add(GROUP, "پیام حساس", ALICE, mid=101, t=5006)
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 101, "t1")], "new_state": 5010})
        await self.poll()
        self.api.messages_updates_map[GROUP] = {"updated_messages": [
            {"action": "Delete", "message_id": "101"}, {"action": "Delete", "message_id": "55"}], "new_state": 5012}
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 101, "t2")], "new_state": 5013})
        await self.poll()
        reports = [c for c in self.api.called("send_text") if c[1] == OWNER]
        self.assertEqual(len(reports), 1)
        self.assertIn("پیام حساس", reports[0][2])
        self.assertIn("حذف شد", reports[0][2])
        # همون Delete دوباره تو آپدیت بعدی میاد → گزارش تکراری نه
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 101, "t3")], "new_state": 5016})
        await self.poll()
        self.assertEqual(len([c for c in self.api.called("send_text") if c[1] == OWNER]), 1)

    async def test_anti_delete_respects_targets_and_toggle(self):
        self.api.add(GROUP, "x", ALICE, mid=101, t=5006)
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 101, "t1")], "new_state": 5010})
        await self.poll()
        self.api.messages_updates_map[GROUP] = {"updated_messages": [{"action": "Delete", "message_id": "101"}],
                                                "new_state": 5012}
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 101, "t2")], "new_state": 5013})
        await self.poll()       # خاموش
        self.assertFalse([c for c in self.api.called("send_text") if c[1] == OWNER])

    async def test_sender_target_and_edit_updates_cache(self):
        self.bot.st.anti_delete_active = True
        self.bot.st.anti_delete_targets = {ALICE: "آلیس"}
        self.api.add(GROUP, "اول", ALICE, mid=101, t=5006)
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 101, "t1")], "new_state": 5010})
        await self.poll()
        self.api.messages_updates_map[GROUP] = {"updated_messages": [
            {"action": "Edit", "message_id": "101", "message": {"message_id": "101", "text": "ویرایش‌شده"}}],
            "new_state": 5012}
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 101, "t2")], "new_state": 5013})
        await self.poll()
        self.assertEqual(self.bot.cache[GROUP]["101"].text, "ویرایش‌شده")
        self.api.messages_updates_map[GROUP] = {"updated_messages": [{"action": "Delete", "message_id": "101"}],
                                                "new_state": 5015}
        self.api.chats_updates_queue.append({"chats": [chat(GROUP, 101, "t3")], "new_state": 5016})
        await self.poll()
        self.assertIn("ویرایش‌شده", [c for c in self.api.called("send_text") if c[1] == OWNER][-1][2])

    async def test_poll_forever_survives_errors(self):
        calls = {"n": 0}
        orig = self.bot.poll_once

        async def flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                raise APIError("getChatsUpdates", "TIMEOUT")
            if calls["n"] >= 3:
                self.bot.running = False
            return await orig()
        self.bot.poll_once = flaky
        self.bot.cfg.poll_interval = 0.001
        await asyncio.wait_for(self.bot.poll_forever(), 5)
        self.assertGreaterEqual(calls["n"], 3)


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.guid = OWNER
        self.n = 0

    async def builder(self, name, input=None, dict=False):
        self.n += 1
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class TestAPIRetries(unittest.IsolatedAsyncioTestCase):
    async def test_retry_on_none_and_network(self):
        c = FakeClient([None, ConnectionError("x"), {"ok": 1}])
        api = RubikaAPI(c, retries=3, backoff=0)
        self.assertEqual(await api.call("getChatsUpdates", {}), {"ok": 1})
        self.assertEqual(c.n, 3)

    async def test_no_retry_on_api_error(self):
        from rubpy import exceptions
        c = FakeClient([exceptions.InvalidInput({"status": "ERROR_GENERIC", "status_det": "INVALID_INPUT"})])
        api = RubikaAPI(c, retries=3, backoff=0)
        with self.assertRaises(APIError) as ctx:
            await api.call("banGroupMember", {})
        self.assertEqual(ctx.exception.status_det, "INVALID_INPUT")
        self.assertEqual(c.n, 1)

    async def test_gives_up(self):
        c = FakeClient([None, None, None])
        with self.assertRaises(APIError):
            await RubikaAPI(c, retries=3, backoff=0).call("x", {})


if __name__ == "__main__":
    unittest.main()
