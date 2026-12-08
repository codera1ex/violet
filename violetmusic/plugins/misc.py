# Licensed under the MIT License.
# Violet Music


import time
import asyncio

from pyrogram import enums, errors, filters, types

from violetmusic import anon, app, config, db, lang, logger, queue, tasks, userbot, yt
from violetmusic.core.perf import spawn_tracked_task, wait_for_playback_idle
from violetmusic.helpers import buttons, utils
from violetmusic.helpers._media_cache import find_cached_audio_on_disk, media_cache_cleanup_loop


_prefetch_tasks: dict[int, asyncio.Task] = {}
_idle_since: dict[int, float] = {}


def cancel_chat_prefetch(chat_id: int) -> None:
    task = _prefetch_tasks.pop(chat_id, None)
    if task is not None and not task.done():
        task.cancel()


def cancel_prefetch_tasks() -> None:
    for task in list(_prefetch_tasks.values()):
        if not task.done():
            task.cancel()
    _prefetch_tasks.clear()


async def _prefetch_upcoming(chat_id: int, lookahead: int = 1) -> None:
    try:
        upcoming = queue.get_queue(chat_id)[1 : 1 + lookahead]
        for track in upcoming:
            if not await db.get_call(chat_id):
                break
            if not track or track.file_path or not track.id or track.user == "✨ Autoplay":
                continue
            if disk_cached := find_cached_audio_on_disk(track.id):
                track.file_path = disk_cached
                continue
            await wait_for_playback_idle(timeout=4.0)
            if not await db.get_call(chat_id):
                break
            try:
                local_path = await anon.resolve_playable_path(
                    track, use_prefetch_sem=True
                )
                if local_path:
                    track.file_path = local_path
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                logger.debug("Prefetch failed for %s in %s: %s", track.id, chat_id, ex)
    except asyncio.CancelledError:
        raise
    except Exception as ex:
        logger.debug("Prefetch loop error in %s: %s", chat_id, ex)


def schedule_prefetch(chat_id: int, lookahead: int = 1) -> None:
    if not getattr(config, "PREFETCH_ENABLED", True):
        return
    if len(queue.get_queue(chat_id)) <= 1:
        return
    task = _prefetch_tasks.get(chat_id)
    if task is not None and not task.done():
        return
    task = spawn_tracked_task(
        _prefetch_upcoming(chat_id, lookahead=lookahead),
        name=f"prefetch:{chat_id}",
    )
    _prefetch_tasks[chat_id] = task
    task.add_done_callback(
        lambda done_task, cid=chat_id: (
            _prefetch_tasks.pop(cid, None)
            if _prefetch_tasks.get(cid) is done_task
            else None
        )
    )


_schedule_prefetch = schedule_prefetch


@app.on_message(filters.video_chat_started, group=19)
@app.on_message(filters.video_chat_ended, group=20)
async def _watcher_vc(_, m: types.Message):
    async with utils.get_chat_lock(m.chat.id):
        await anon.stop(m.chat.id)


async def auto_leave():
    while True:
        await asyncio.sleep(3600)
        for ub in userbot.clients:
            try:
                chats = [dialog.chat.id async for dialog in ub.get_dialogs()
                            if dialog.chat.type in [
                                enums.ChatType.GROUP, enums.ChatType.SUPERGROUP,
                            ]][-20:]
                for chat in chats:
                    if chat in [app.logger, -1001686672798, -1001549206010]:
                        continue
                    if chat in db.active_calls:
                        continue
                    await ub.leave_chat(chat)
                    await asyncio.sleep(7)
            except asyncio.CancelledError:
                raise
            except errors.FloodWait as fw:
                await asyncio.sleep(float(getattr(fw, "value", 5) or 5) + 1.0)
                continue
            except Exception:
                continue


async def track_time():
    while True:
        await asyncio.sleep(1)
        for chat_id in list(db.active_calls):
            if not await db.playing(chat_id):
                continue
            media = queue.get_current(chat_id)
            if not media:
                continue
            media.time += 1


async def update_timer(length=10):
    while True:
        await asyncio.sleep(7)
        for chat_id in list(db.active_calls):
            if not await db.playing(chat_id):
                continue
            try:
                media = queue.get_current(chat_id)
                if not media or not media.duration_sec or not media.time:
                    continue
                remaining = media.duration_sec - media.time
                if remaining <= 30 and len(queue.get_queue(chat_id)) > 1:
                    schedule_prefetch(chat_id, lookahead=1)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass


async def check_empty_vc(chat_id: int, grace_period: int = 60) -> None:
    try:
        client = await db.get_assistant(chat_id)
        ub = await db.get_client(chat_id)
        media = queue.get_current(chat_id)
        participants = await client.get_participants(chat_id)
    except Exception:
        return

    ub_id = getattr(ub, "id", None)
    non_assistant = [
        p for p in participants if getattr(p, "user_id", None) != ub_id
    ]
    is_paused = not await db.playing(chat_id)
    is_empty = len(non_assistant) == 0

    if not is_empty and not is_paused:
        _idle_since.pop(chat_id, None)
        return

    now = time.monotonic()
    started = _idle_since.setdefault(chat_id, now)
    if now - started < grace_period:
        return

    _idle_since.pop(chat_id, None)
    async with utils.get_chat_lock(chat_id):
        if not await db.get_call(chat_id):
            return
        _lang = await lang.get_lang(chat_id)
        if media and media.message_id:
            await utils.safe_edit_reply_markup(
                chat_id=chat_id,
                message_id=media.message_id,
                reply_markup=buttons.controls(
                    chat_id=chat_id, status=_lang["stopped"], remove=True
                ),
            )
        await anon.stop(chat_id)
        await utils.safe_send(chat_id, _lang["auto_left"])


async def vc_watcher(sleep: int = 10, grace_period: int | None = None):
    grace = grace_period if grace_period is not None else getattr(config, "VC_IDLE_GRACE", 60)
    while True:
        await asyncio.sleep(sleep)
        active = set(db.active_calls)
        for stale_chat in list(_idle_since):
            if stale_chat not in active:
                _idle_since.pop(stale_chat, None)
        for chat_id in list(active):
            try:
                await check_empty_vc(chat_id, grace_period=grace)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
        active_ids = active | {cid for cid, q in queue.queues.items() if q}
        utils.prune_chat_locks(active_chat_ids=active_ids)


_bg_tasks_started = False


def start_background_tasks() -> list[asyncio.Task]:
    global _bg_tasks_started
    if _bg_tasks_started and any(not t.done() for t in tasks):
        return tasks
    _bg_tasks_started = True
    if getattr(config, "AUTO_END", True):
        tasks.append(asyncio.create_task(vc_watcher(), name="vc_watcher"))
    if getattr(config, "AUTO_LEAVE", True):
        tasks.append(asyncio.create_task(auto_leave(), name="auto_leave"))
    tasks.append(asyncio.create_task(track_time(), name="track_time"))
    tasks.append(asyncio.create_task(update_timer(), name="update_timer"))
    tasks.append(asyncio.create_task(media_cache_cleanup_loop(), name="media_cache_cleanup"))
    return tasks
