# -*- coding: utf-8 -*-
"""سرور کوچک HTTP برای health check هاست‌ها (جواب: OK)."""
from aiohttp import web


async def start_health(port, host="0.0.0.0"):
    async def ok(_request):
        return web.Response(text="OK")

    app = web.Application()
    app.router.add_get("/", ok)
    app.router.add_get("/health", ok)
    app.router.add_head("/", ok)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    return runner
