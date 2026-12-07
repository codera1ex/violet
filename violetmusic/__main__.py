# Licensed under the MIT License.
# Violet Music


import asyncio
import signal
import importlib
from contextlib import suppress

from violetmusic import (anon, app, config, db, logger,
                   stop, thumb, userbot, yt)
from violetmusic.core.dir import cleanup_stale_downloads
from violetmusic.helpers._media_cache import purge_expired_media_cache
from violetmusic.plugins import all_modules


async def graceful_stop() -> None:
    await stop()


async def idle():
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGABRT):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)
    await stop_event.wait()

async def main():
    cleanup_stale_downloads()
    await db.connect()
    await purge_expired_media_cache()
    await app.boot()
    await userbot.boot()
    await anon.boot()
    await thumb.start()

    for module in all_modules:
        importlib.import_module(f"violetmusic.plugins.{module}")
    logger.info(f"Loaded {len(all_modules)} modules.")

    if config.COOKIES_URL:
        await yt.save_cookies(config.COOKIES_URL)
    if yt.api: await yt.api.get_session()

    sudoers = await db.get_sudoers()
    app.sudoers.update(sudoers)
    app.bl_users.update(await db.get_blacklisted())
    logger.info(f"Loaded {len(app.sudoers)} sudo users.")

    try:
        await idle()
    finally:
        await graceful_stop()


if __name__ == "__main__":
    try:
        asyncio.get_event_loop().run_until_complete(main())
    except KeyboardInterrupt:
        pass
