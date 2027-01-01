# -*- coding: utf-8 -*-
import asyncio
import json
import time
import unittest
from unittest import mock

from fakes import ALICE, BOB, CHANNEL, GROUP, OWNER, make_bot, other_msg, owner_msg

import actions as A
import handlers
from api import APIError


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot, self.api = make_bot()

    async def run_cmd(self, text, chat=GROUP, reply_to=None):
        m = owner_msg(self.api, chat, text, reply_to)
        name = await self.bot.dispatch(m)
        await asyncio.sleep(0)
        return name, m

    def last_text(self):
        return self.api.called("send_text")[-1][2]


class TestGeneral(Base):
    async def test_help(self):
        await self.run_cmd("هلپ")
        t = self.last_text()
        self.assertIn("ربات", t)
        self.assertIn("ضد حذف", t)
        self.assertNotIn("منشن", t)

    async def test_status_and_calc(self):
        await self.run_cmd("وضعیت")
        self.assertIn("ضد حذف", self.last_text())
        await self.run_cmd("محاسبه دو ضربدر پنج")
        self.assertIn("10", self.last_text())
        await self.run_cmd("محاسبه abc")
        self.assertIn("خطا", self.last_text())

    async def test_all_on_off(self):
        await self.run_cmd("روشن همه")
        self.assertTrue(self.bot.st.anti_delete_active and self.bot.st.keyword_alert_active)
        await self.run_cmd("خاموش همه")
        self.assertFalse(self.bot.st.anti_delete_active or self.bot.st.keyword_alert_active)

    async def test_persistence_file(self):
        await self.run_cmd("هشدار کلمه")
        with open(self.bot.cfg.data_file, encoding="utf-8") as f:
            self.assertIn("کلمه", json.load(f)["keywords"])


class TestSavedDB(Base):
    async def test_db_mirror_in_saved(self):
        import os
        from core import DB_TAG
        self.bot.cfg.db_in_saved = True
        self.bot.st.keywords = ["a**b"]
        await self.bot.save_db()
        sent = self.api.called("send_text")[-1]
        self.assertEqual(sent[1], OWNER)
        self.assertTrue(sent[2].startswith(DB_TAG))
        await self.bot.save_db()
        self.assertEqual(self.api.called("edit_text")[-1][2], self.bot.db_msg_id)
        os.remove(self.bot.cfg.data_file)
        from fakes import make_config
        from core import Bot
        bot2 = Bot(self.api, make_config(db_in_saved=True), OWNER)
        await bot2.load_db()
        self.assertEqual(bot2.st.keywords, ["a**b"])


class TestAntiDeleteCommands(Base):
    async def test_add_remove_list(self):
        r = other_msg(self.api, GROUP, "hi", ALICE)
        await self.run_cmd("اد حذف", reply_to=r["message_id"] if isinstance(r, dict) else r.id)
        self.assertIn(ALICE, self.bot.st.anti_delete_targets)
        await self.run_cmd("اد حذف @alice نامعلوم_xyz")
        self.assertTrue(any("پیدا نشد" in c[2] for c in self.api.called("send_text")))
        await self.run_cmd("لیست اد حذف")
        self.assertIn(ALICE, self.last_text())
        await self.run_cmd(f"حذف اد {ALICE}")
        self.assertNotIn(ALICE, self.bot.st.anti_delete_targets)
        await self.run_cmd("ضد حذف روشن")
        self.assertTrue(self.bot.st.anti_delete_active)


class TestAlerts(Base):
    async def test_keyword_alert(self):
        await self.run_cmd("هشدار فوری")
        m = other_msg(self.api, GROUP, "یه چیز فوری", BOB)
        await self.bot.dispatch(m)
        self.assertEqual(self.api.called("send_text")[-1][1], OWNER)
        self.assertIn("هشدار", self.last_text())
        await self.run_cmd("حذف هشدار فوری")
        self.assertEqual(self.bot.st.keywords, [])
        n = len(self.api.called("send_text"))
        await self.bot.dispatch(other_msg(self.api, GROUP, "فوری", BOB))
        self.assertEqual(len(self.api.called("send_text")), n)


class TestInfo(Base):
    async def test_info_reply_and_username(self):
        r = other_msg(self.api, GROUP, "hi", ALICE)
        await self.run_cmd("اطلاعات", reply_to=r.id)
        self.assertIn(ALICE, self.last_text())
        await self.run_cmd("اطلاعات @alice")
        self.assertIn("@alice", self.last_text())
        await self.run_cmd("اطلاعات")
        self.assertIn("ریپلای", self.last_text())


class TestSpamClear(Base):
    async def test_spam_models(self):
        await self.run_cmd("اسپم ۱ ۳ ۰ سلام")
        await asyncio.sleep(0.05)
        spam = [c for c in self.api.called("send_text") if c[2] == "سلام"]
        self.assertEqual(len(spam), 3)
        await self.run_cmd("اسپم ۲ ۳ هی")
        await asyncio.sleep(0.6)
        self.assertTrue(any(c[2].startswith("هی هی هی") for c in self.api.called("send_text")))

    async def test_clear_only_mine(self):
        for i in range(3):
            owner_msg(self.api, GROUP, f"m{i}")
            other_msg(self.api, GROUP, f"o{i}")
        with mock.patch("asyncio.sleep", new=mock.AsyncMock()):
            await self.run_cmd("پاکسازی ۲")
        deleted = [i for c in self.api.called("delete") for i in c[2]]
        authors = {self.api.store[GROUP].get(int(i), {"author_object_guid": "gone"})["author_object_guid"] for i in deleted}
        remaining_mine = [r for r in self.api.store[GROUP].values() if r["author_object_guid"] == OWNER and r["text"].startswith("m")]
        self.assertEqual(len(remaining_mine), 1)
        self.assertEqual(authors, {"gone"})


class TestSteal(Base):
    async def test_steal_text_and_link(self):
        r = other_msg(self.api, GROUP, "راز", ALICE)
        await self.run_cmd("دزدی", reply_to=r.id)
        sent = self.api.called("send_text")[-1]
        self.assertEqual(sent[1], OWNER)
        self.assertIn("راز", sent[2])
        raw = self.api.add(GROUP, "", ALICE, type_="FileInline")
        await self.run_cmd("دزدی", reply_to=raw["message_id"])
        self.assertEqual(self.api.called("forward")[-1], ("forward", GROUP, OWNER, [raw["message_id"]]))
        await self.run_cmd("دزدی https://t.me/c/1/2")
        self.assertIn("پشتیبانی نمی‌شه", self.last_text())


class TestClock(Base):
    async def test_clock_on_off(self):
        self.api.first_name = "امیر"
        await self.run_cmd("ساعت خودکار")
        self.assertRegex(self.api.first_name, r"^امیر [𝟘-𝟡]{2}:[𝟘-𝟡]{2}$")
        await self.run_cmd("ساعت خودکار خاموش")
        self.assertEqual(self.api.first_name, "امیر")


class TestReactions(Base):
    async def test_auto_react(self):
        await self.run_cmd("واکنش ۱ اینجا 👍", chat=CHANNEL)
        self.assertIn(CHANNEL, self.bot.st.reactions)
        m = other_msg(self.api, CHANNEL, "پست", ALICE)
        await self.bot.dispatch(m)
        self.assertEqual(self.api.called("react")[-1], ("react", CHANNEL, m.id, "2"))
        await self.run_cmd("واکنش ۱ اینجا 🦄", chat=CHANNEL)
        self.assertIn("نیستن", self.last_text())
        await self.run_cmd("لیست واکنش")
        self.assertIn(CHANNEL, self.last_text())
        await self.run_cmd(f"حذف واکنش {CHANNEL}")
        self.assertEqual(self.bot.st.reactions, {})

    async def test_react_one(self):
        r = other_msg(self.api, GROUP, "x", ALICE)
        await self.run_cmd("ری‌اکشن ❤️", reply_to=r.id)
        self.assertEqual(self.api.called("react")[-1][3], "1")


class TestAnimation(Base):
    async def test_animation_edits_then_deletes(self):
        handlers.ANIMATION_DELAY, handlers.ANIMATION_DURATION = 0.001, 0.02
        try:
            _, m = await self.run_cmd("خورشید")
        finally:
            handlers.ANIMATION_DELAY, handlers.ANIMATION_DURATION = 1.0, 30
        self.assertGreaterEqual(len(self.api.called("edit_text")), 2)
        self.assertEqual(self.api.called("delete")[-1], ("delete", GROUP, [m.id]))


class TestChatManagement(Base):
    async def test_pin_unpin_autoclean(self):
        r = other_msg(self.api, GROUP, "x", ALICE)
        _, m = await self.run_cmd("پین", reply_to=r.id)
        self.assertEqual(self.api.called("pin")[-1], ("pin", GROUP, r.id, "Pin"))
        self.assertIn(m.id, self.api.called("delete")[-1][2])     # پاک شدن دستور + جواب
        await self.run_cmd("آنپین", reply_to=r.id)
        self.assertEqual(self.api.called("pin")[-1][3], "Unpin")

    async def test_pin_without_reply_not_cleaned(self):
        await self.run_cmd("پین")
        self.assertFalse(self.api.called("delete"))

    async def test_block_unblock(self):
        r = other_msg(self.api, GROUP, "x", ALICE)
        await self.run_cmd("بلاک", reply_to=r.id)
        self.assertEqual(self.api.called("block")[-1], ("block", ALICE, "Block"))
        await self.run_cmd("آنبلاک @alice")
        self.assertEqual(self.api.called("block")[-1], ("block", ALICE, "Unblock"))
        await self.run_cmd(f"بلاک {GROUP}")
        self.assertIn("کاربر نیست", self.api.called("send_text")[-1][2])

    async def test_mute_chat_seen_search_history(self):
        await self.run_cmd("میوت")
        self.assertEqual(self.api.called("set_chat_action")[-1], ("set_chat_action", GROUP, "Mute"))
        await self.run_cmd("آنمیوت")
        self.assertEqual(self.api.called("set_chat_action")[-1][2], "Unmute")
        await self.run_cmd("سین")
        self.assertIn(GROUP, self.api.called("seen")[-1][1])
        self.api.chat_list = [{"object_guid": ALICE, "count_unseen": 2, "last_message_id": "77"},
                              {"object_guid": BOB, "count_unseen": 0, "last_message_id": "5"}]
        await self.run_cmd("سین همه")
        self.assertEqual(self.api.called("seen")[-1][1], {ALICE: "77"})
        hit = other_msg(self.api, GROUP, "کلید", ALICE)
        self.api.search_result = [hit.id]
        await self.run_cmd("جستجو کلید")
        self.assertIn("کلید", self.last_text())
        await self.run_cmd("حذف تاریخچه")
        self.assertEqual(self.api.called("delete_history")[-1][1], GROUP)

    async def test_delete_replied(self):
        r = other_msg(self.api, GROUP, "x", ALICE)
        await self.run_cmd("پاک", reply_to=r.id)
        self.assertEqual(self.api.called("delete")[0], ("delete", GROUP, [r.id]))

    async def test_no_access_error_is_polite(self):
        self.api.fail["pin"] = APIError("setPinMessage", "NO_ACCESS")
        r = other_msg(self.api, GROUP, "x", ALICE)
        await self.run_cmd("پین", reply_to=r.id)
        self.assertIn("ادمین", self.last_text())


class TestAdmin(Base):
    async def test_kick_ban_unban(self):
        r = other_msg(self.api, GROUP, "x", ALICE)
        await self.run_cmd("کیک", reply_to=r.id)
        self.assertEqual([c[3] for c in self.api.called("ban_member")], ["Set", "Unset"])
        await self.run_cmd("بن", reply_to=r.id)
        self.assertEqual(self.api.called("ban_member")[-1], ("ban_member", GROUP, ALICE, "Set"))
        await self.run_cmd("رفع بن", reply_to=r.id)
        self.assertEqual(self.api.called("ban_member")[-1][3], "Unset")

    async def test_kick_outside_group(self):
        r = other_msg(self.api, ALICE, "x", ALICE)
        await self.run_cmd("کیک", chat=ALICE, reply_to=r.id)
        self.assertIn("فقط داخل گروه", self.last_text())
        self.assertFalse(self.api.called("ban_member"))

    async def test_timed_mute(self):
        r = other_msg(self.api, GROUP, "x", BOB)
        await self.run_cmd("سکوت ۱۰", reply_to=r.id)
        until = self.bot.st.member_mutes[GROUP][BOB]
        self.assertAlmostEqual(until, time.time() + 600, delta=5)
        spam = other_msg(self.api, GROUP, "spam", BOB)
        await self.bot.dispatch(spam)
        self.assertEqual(self.api.called("delete")[-1], ("delete", GROUP, [spam.id]))
        ok = other_msg(self.api, GROUP, "ok", ALICE)
        n = len(self.api.called("delete"))
        await self.bot.dispatch(ok)
        self.assertEqual(len(self.api.called("delete")), n)
        # منقضی شدن
        self.bot.st.member_mutes[GROUP][BOB] = time.time() - 1
        await A.run_due(self.bot)
        self.assertNotIn(GROUP, self.bot.st.member_mutes)
        await self.run_cmd("سکوت", reply_to=r.id)
        self.assertEqual(self.bot.st.member_mutes[GROUP][BOB], 0)
        await self.run_cmd("رفع سکوت", reply_to=r.id)
        self.assertNotIn(GROUP, self.bot.st.member_mutes)


class TestScheduler(Base):
    async def test_reminder_and_scheduled(self):
        await self.run_cmd("یادآوری ۵ نون بخر")
        await self.run_cmd("زمان‌دار ۱ سلام بچه‌ها")
        self.assertEqual(len(self.bot.st.scheduled), 2)
        await self.run_cmd("لیست زمان‌دار")
        self.assertIn("نون بخر", self.last_text())
        for s in self.bot.st.scheduled:
            s["at"] = time.time() - 1
        due = await A.run_due(self.bot)
        self.assertEqual(len(due), 2)
        sent = {(c[1], c[2]) for c in self.api.called("send_text")}
        self.assertIn((OWNER, "⏰ یادآوری: نون بخر"), sent)
        self.assertIn((GROUP, "سلام بچه‌ها"), sent)
        self.assertEqual(self.bot.st.scheduled, [])

    async def test_sched_delete(self):
        await self.run_cmd("زمان‌دار ۵ الف")
        await self.run_cmd("زمان‌دار ۶ ب")
        await self.run_cmd("حذف زمان‌دار ۱")
        self.assertEqual([s["text"] for s in self.bot.st.scheduled], ["ب"])
        await self.run_cmd("حذف زمان‌دار")
        self.assertEqual(self.bot.st.scheduled, [])


class TestResolve(Base):
    async def test_resolve_variants(self):
        m = owner_msg(self.api, GROUP, "x")
        self.assertEqual((await A.resolve_target(self.bot, "here", m))[0], GROUP)
        self.assertEqual((await A.resolve_target(self.bot, "@alice", m))[0], ALICE)
        self.assertEqual((await A.resolve_target(self.bot, "https://rubika.ir/alice", m))[0], ALICE)
        self.assertEqual((await A.resolve_target(self.bot, BOB, m))[0], BOB)
        self.api.chat_list = [{"object_guid": CHANNEL, "abs_object": {"title": "اخبار روز"}},
                              {"object_guid": GROUP, "abs_object": {"title": "اخبار ورزشی"}}]
        self.assertEqual((await A.resolve_target(self.bot, "کانال اخبار روز", m))[0], CHANNEL)
        with self.assertRaises(LookupError):
            await A.resolve_target(self.bot, "اخبار", m)
        with self.assertRaises(LookupError):
            await A.resolve_target(self.bot, "reply", m)


if __name__ == "__main__":
    unittest.main()
