# Licensed under the MIT License.
# Violet Music


import time
import asyncio
import logging
from logging.handlers import RotatingFileHandler

try:
    import uvloop
    uvloop.install()
    import asyncio as _aio
    try:
        _aio.get_event_loop()
    except RuntimeError:
        _aio.set_event_loop(_aio.new_event_loop())
except ImportError:
    pass

logging.basicConfig(
    format="[%(asctime)s - %(levelname)s] - %(name)s: %(message)s",
    datefmt="%d-%b-%y %H:%M:%S",
    handlers=[
        RotatingFileHandler("log.txt", maxBytes=10485760, backupCount=5),
        logging.StreamHandler(),
    ],
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.ERROR)
logging.getLogger("ntgcalls").setLevel(logging.CRITICAL)
logging.getLogger("pyrogram").setLevel(logging.ERROR)
logging.getLogger("pytgcalls").setLevel(logging.ERROR)
logger = logging.getLogger(__name__)


__version__ = "3.0.2"

from config import Config

config = Config()
config.check()
tasks = []
boot = time.time()

from violetmusic.core.bot import Bot
app = Bot()

from violetmusic.core.dir import ensure_dirs
ensure_dirs()

from violetmusic.core.userbot import Userbot
userbot = Userbot()

from violetmusic.core.mongo import MongoDB
db = MongoDB()

from violetmusic.core.lang import Language
lang = Language()

from violetmusic.core.telegram import Telegram
from violetmusic.core.youtube import YouTube
tg = Telegram()
yt = YouTube()

from violetmusic.helpers import Queue, Thumbnail
queue = Queue()
thumb = Thumbnail()

from violetmusic.core.calls import TgCall
anon = TgCall()


async def stop() -> None:
    logger.info("Stopping...")
    try:
        from violetmusic.plugins.misc import cancel_prefetch_tasks
        cancel_prefetch_tasks()
    except Exception:
        pass

    try:
        from violetmusic.core.perf import cancel_all_tracked_tasks, stop_loop_monitor
        await stop_loop_monitor()
        await cancel_all_tracked_tasks()
    except Exception:
        pass

    for task in tasks:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass

    for coro in (
        anon.stop_all,
        app.exit,
        userbot.exit,
        db.close,
        thumb.close,
    ):
        try:
            await coro()
        except Exception:
            pass
    if yt.api and yt.api.session:
        try:
            await yt.api.session.close()
        except Exception:
            pass

    logger.info("Stopped.\n")
