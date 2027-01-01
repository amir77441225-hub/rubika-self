# -*- coding: utf-8 -*-
"""سلف‌بات روبیکا — اجرا: python main.py"""
import asyncio
import logging
import sys

import ai
import handlers
from api import RubikaAPI
from config import Config
from core import Bot
from health import start_health
from session import SessionError, build_client

log = logging.getLogger("rubika_self")


async def build_bot(cfg, client=None):
    client = client or build_client(cfg.session)
    await client.start()
    api = RubikaAPI(client)
    me = (await api.me()).get("user") or {}
    bot = Bot(api, cfg, client.guid or me.get("user_guid"))
    from core import strip_clock
    bot.owner_name = cfg.owner_name or strip_clock(me.get("first_name") or "").strip() or "صاحب اکانت"
    try:
        for r in await api.reactions():
            if r.get("emoji_char") and r.get("reaction_id"):
                bot.reaction_ids[r["emoji_char"]] = str(r["reaction_id"])
    except Exception as e:
        log.warning("reactions list: %s", e)
    handlers.register(bot)
    ai.register(bot)
    await bot.load_db()
    await bot.init_polling()
    return bot, client


async def run(cfg):
    runner = await start_health(cfg.port)
    log.info("health server on :%s", cfg.port)
    bot, client = await build_bot(cfg)
    log.info("✅ سلف‌بات روبیکا روشن شد (%s)", bot.owner_name)
    bot.spawn(handlers.scheduler_loop(bot))
    bot.spawn(handlers.name_clock_loop(bot))
    try:
        await bot.poll_forever()
    finally:
        bot.running = False
        await runner.cleanup()
        try:
            await client.connection.close()
        except Exception:
            pass


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("rubpy").setLevel(logging.WARNING)
    cfg = Config()
    try:
        asyncio.run(run(cfg))
    except SessionError as e:
        print(f"❌ {e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
