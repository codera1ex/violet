# Licensed under the MIT License.
# Violet Music


import asyncio
import signal
import importlib
from contextlib import suppress

from violetmusic import (anon, app, config, db, logger,
                   stop, thumb, userbot, yt)
from violetmusic.core.dir import cleanup_stale_downloads
from violetmusic.core.perf import start_loop_monitor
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
    start_loop_monitor()
    await db.connect()
    await asyncio.gather(
        purge_expired_media_cache(),
        app.boot(),
        userbot.boot(),
        thumb.start(),
    )
    await anon.boot()

    for module in all_modules:
        importlib.import_module(f"violetmusic.plugins.{module}")
    logger.info(f"Loaded {len(all_modules)} modules.")

    from violetmusic.plugins.misc import start_background_tasks
    start_background_tasks()

    startup_io = []
    if getattr(config, "COOKIES_URL", None):
        startup_io.append(yt.save_cookies(getattr(config, "COOKIES_URL", None)))
    if yt.api:
        startup_io.append(yt.api.get_session())
    if startup_io:
        await asyncio.gather(*startup_io)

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
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
