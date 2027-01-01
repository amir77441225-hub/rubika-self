# -*- coding: utf-8 -*-
import base64
import json
import unittest

from fakes import ALICE, GROUP, OWNER, make_bot, other_msg, owner_msg

import core
import handlers
import session

ROUTES = {
    "هلپ": "help_cmd", "وضعیت": "status_cmd", "محاسبه ۲ ضربدر ۳": "calc_cmd",
    "روشن همه": "all_on", "خاموش همه": "all_off",
    "ضد حذف روشن": "anti_toggle", "ضد حذف خاموش": "anti_toggle", "اد حذف": "anti_add",
    "حذف اد": "anti_rem", "لیست اد حذف": "anti_list",
    "هشدار سلام": "alert_add", "حذف هشدار سلام": "alert_rem", "لیست هشدار": "alert_list",
    "اطلاعات": "info_cmd", "اطلاعات @alice": "info_cmd",
    "اسپم ۱ ۳ سلام": "spam_cmd", "پاکسازی ۱۰": "clear_cmd", "پاکسازی همه ۱۰": "clear_cmd",
    "دزدی": "steal_cmd", "دزدی https://t.me/x/1": "steal_link",
    "ساعت خودکار": "clock_cmd", "ساعت خودکار خاموش": "clock_cmd",
    "واکنش ۱ اینجا ❤️ 👍": "react_add", "واکنش مختلف @alice 🔥": "react_add",
    "حذف واکنش اینجا": "react_rem", "لیست واکنش": "react_list", "ری‌اکشن 👍": "react_one",
    "خورشید": "animation_cmd", "تفنگ": "animation_cmd",
    "پین": "pin_cmd", "آنپین": "unpin_cmd", "پاک": "del_cmd", "بلاک": "block_cmd", "آنبلاک @alice": "unblock_cmd",
    "میوت": "mute_chat_cmd", "آنمیوت": "mute_chat_cmd", "سین": "seen_cmd", "سین همه": "seen_cmd",
    "جستجو سلام": "search_cmd", "حذف تاریخچه": "history_cmd", "یادآوری ۵ نون بخر": "remind_cmd",
    "زمان‌دار ۲ سلام": "sched_cmd", "لیست زمان‌دار": "sched_list", "حذف زمان‌دار": "sched_del",
    "کیک": "kick_cmd", "اخراج": "kick_cmd", "بن": "ban_cmd", "رفع بن": "unban_cmd",
    "سکوت ۱۰": "silence_cmd", "سکوت": "silence_cmd", "رفع سکوت": "unsilence_cmd",
    "ربات سلام": "ai_owner", "ربات": "ai_owner", "ربات خاموش": "ai_owner",
    "دسترسی": "grant_access", "دسترسی @alice": "grant_access", "حذف دسترسی": "revoke_access",
    "لیست دسترسی": "list_access", "حذف حافظه": "clear_memory", "حذف حافظه همه": "clear_memory",
    "وضعیت حساب‌ها": "providers_cmd", "وضعیت حساب ها": "providers_cmd",
}


class TestRouting(unittest.TestCase):
    def setUp(self):
        self.bot, self.api = make_bot(with_ai=True)
        self.bot.brain.providers = []

    def route(self, text):
        for rx, fn in self.bot.commands:
            if rx.match(text):
                return fn.__name__
        return None

    def test_all_routes(self):
        for text, name in ROUTES.items():
            with self.subTest(text=text):
                self.assertEqual(self.route(text), name)

    def test_non_commands(self):
        for t in ["سلام", "رباتیک", "هلپ کن", "پاکسازی", "منشن", "اسپم"]:
            with self.subTest(t=t):
                self.assertIsNone(self.route(t))


class TestDispatchRules(unittest.IsolatedAsyncioTestCase):
    async def test_only_owner_outgoing_runs_commands(self):
        bot, api = make_bot()
        m = other_msg(api, GROUP, "وضعیت", ALICE)
        self.assertIsNone(await bot.dispatch(m))
        self.assertFalse(api.called("send_text"))
        m = owner_msg(api, GROUP, "وضعیت")
        self.assertEqual(await bot.dispatch(m), "status_cmd")
        self.assertEqual(len(api.called("send_text")), 1)

    async def test_own_bot_reply_not_reprocessed(self):
        bot, api = make_bot()
        mid = await bot.send(GROUP, "وضعیت")
        m = core.Msg.from_raw(GROUP, api.store[GROUP][int(mid)], OWNER)
        self.assertIsNone(await bot.dispatch(m))

    async def test_echo_by_text_guard(self):
        bot, api = make_bot()
        bot.recent_sent.append((GROUP, "هلپ", __import__("time").time()))
        m = owner_msg(api, GROUP, "هلپ")
        self.assertIsNone(await bot.dispatch(m))


class TestHelpers(unittest.TestCase):
    def test_digits_and_clock(self):
        self.assertEqual(core.fa_to_en_digits("۱۲۳"), "123")
        self.assertEqual(core.to_double_struck("12:05"), "𝟙𝟚:𝟘𝟝")
        self.assertEqual(core.strip_clock("علی 𝟙𝟚:𝟘𝟝"), "علی")
        self.assertEqual(core.strip_clock("علی رضا"), "علی رضا")

    def test_math(self):
        self.assertEqual(handlers.safe_eval(handlers.parse_persian_math("دو ضربدر پنج")), 10)
        self.assertEqual(handlers.safe_eval(handlers.parse_persian_math("۱۰ تقسیم بر ۴")), 2.5)
        with self.assertRaises(Exception):
            handlers.safe_eval("__import__('os')")
        with self.assertRaises(Exception):
            handlers.safe_eval("9**99999")

    def test_session_decode(self):
        val = base64.b64encode(json.dumps(["98912", "auth", "u0x", "agent", "KEY"]).encode()).decode()
        self.assertEqual(session.decode_session(val)[2], "u0x")
        for bad in ["", "notbase64!!", base64.b64encode(b'{"a":1}').decode(),
                    base64.b64encode(json.dumps(["p", "", "g", "a", ""]).encode()).decode()]:
            with self.assertRaises(session.SessionError):
                session.decode_session(bad)

    def test_build_client_accepts_session(self):
        val = base64.b64encode(json.dumps(["98912", "a" * 32, "u0x", "agent", "KEY"]).encode()).decode()
        c = session.build_client(val)
        self.assertEqual(c.session.information()[2], "u0x")

    def test_msg_from_raw(self):
        m = core.Msg.from_raw(GROUP, {"message_id": "5", "text": "hi", "author_object_guid": OWNER,
                                      "reply_to_message_id": "3", "time": "10"}, OWNER)
        self.assertTrue(m.out)
        self.assertEqual((m.id, m.reply_to, m.kind), ("5", "3", "group"))


if __name__ == "__main__":
    unittest.main()
