# Licensed under the MIT License.
# Violet Music


import asyncio
import html
import os
import time
from collections import defaultdict, deque
from pathlib import Path

from ntgcalls import (ConnectionNotFound, TelegramServerError,
                      RTMPStreamingUnsupported, ConnectionError)
from pyrogram.types import Message
from pytgcalls import PyTgCalls, exceptions, types
from pytgcalls.pytgcalls_session import PyTgCallsSession

from violetmusic import (app, config, db, lang, logger,
                   queue, userbot, yt)
from violetmusic.core.perf import (
    MEDIA_SCHEDULER,
    PRIORITY_HIGH,
    PRIORITY_LOW,
    PRIORITY_MEDIUM,
    get_ffmpeg_diagnostics,
    playback_transition,
    record_cache_hit,
    record_cache_invalidation,
    record_cache_miss,
    record_metric,
    record_tg_cache_hit,
    record_tg_cache_miss,
    spawn_tracked_task,
    wait_for_playback_idle,
)
from violetmusic.core.youtube import sanitize_error
from violetmusic.helpers import Media, Track, buttons, utils


class TgCall(PyTgCalls):
    def __init__(self):
        self.clients = []
        self._history: dict[int, deque[str]] = defaultdict(lambda: deque(maxlen=30))
        self._title_history: dict[int, deque[str]] = defaultdict(lambda: deque(maxlen=30))
        self._consecutive_autoplay: dict[int, int] = defaultdict(int)
        self._staged_autoplay: dict[int, Track] = {}
        self._autoplay_prefetch_tasks: dict[int, asyncio.Task] = {}
        self._skip_votes: dict[int, tuple[str, set[int]]] = {}
        self.VOTE_SKIP_THRESHOLD = 3
        self._assistant_member_chats: set[int] = set()
        self._assistant_vc_connected: set[int] = set()
        self._vc_join_locks: dict[int, asyncio.Lock] = {}
        self._chat_generation: dict[int, int] = defaultdict(int)
        self._idle_leave_tasks: dict[int, asyncio.Task] = {}
        self._mute_leave_tasks: dict[int, asyncio.Task] = {}
        self._group_leave_tasks: dict[int, asyncio.Task] = {}
        self._active_playback_files: dict[str, int] = {}
        self._chat_active_file: dict[int, str] = {}
        self._tgcalls_pace_lock: asyncio.Lock | None = None
        self._tgcalls_pace_loop: asyncio.AbstractEventLoop | None = None
        self._last_tgcalls_play_ts: dict[int, float] = {}
        self._stream_started_at: dict[int, float] = {}
        self._stream_expected_sec: dict[int, int] = {}
        self.TG_CACHE_DL_TIMEOUT = 4.5
        self.TG_CACHE_PREFETCH_DL_TIMEOUT = 8.0
        self.AUTOPLAY_STAGE_B_SETTLE_SEC = 2.5

    async def _pace_tgcalls_play(self, client, min_interval: float = 0.06) -> None:
        loop = asyncio.get_running_loop()
        if self._tgcalls_pace_lock is None or self._tgcalls_pace_loop is not loop:
            self._tgcalls_pace_lock = asyncio.Lock()
            self._tgcalls_pace_loop = loop
        async with self._tgcalls_pace_lock:
            key = id(client)
            now = time.monotonic()
            last = self._last_tgcalls_play_ts.get(key, 0.0)
            wait = min_interval - (now - last)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_tgcalls_play_ts[key] = time.monotonic()
            if len(self._last_tgcalls_play_ts) > 64:
                self._last_tgcalls_play_ts.pop(next(iter(self._last_tgcalls_play_ts)), None)

    def _acquire_playback_file(self, chat_id: int, file_path: str | None) -> None:
        self._release_playback_file(chat_id)
        if not file_path or file_path.startswith(("http://", "https://")):
            return
        try:
            resolved = str(Path(file_path).resolve())
        except OSError:
            resolved = file_path
        self._active_playback_files[resolved] = self._active_playback_files.get(resolved, 0) + 1
        self._chat_active_file[chat_id] = resolved

    def _release_playback_file(self, chat_id: int) -> None:
        resolved = self._chat_active_file.pop(chat_id, None)
        if not resolved:
            return
        cnt = self._active_playback_files.get(resolved, 0) - 1
        if cnt > 0:
            self._active_playback_files[resolved] = cnt
        else:
            self._active_playback_files.pop(resolved, None)

    def is_file_in_use(self, file_path: str | Path) -> bool:
        try:
            resolved = str(Path(file_path).resolve())
        except OSError:
            resolved = str(file_path)
        if self._active_playback_files.get(resolved, 0) > 0:
            return True
        for staged in list(self._staged_autoplay.values()):
            sp = getattr(staged, "file_path", None)
            if sp and not sp.startswith(("http://", "https://")):
                try:
                    if str(Path(sp).resolve()) == resolved:
                        return True
                except OSError:
                    if sp == str(file_path):
                        return True
        for q in list(queue.queues.values()):
            for item in list(q):
                ip = getattr(item, "file_path", None)
                if ip and not ip.startswith(("http://", "https://")):
                    try:
                        if str(Path(ip).resolve()) == resolved:
                            return True
                    except OSError:
                        if ip == str(file_path):
                            return True
        return False

    def get_vc_join_lock(self, chat_id: int) -> asyncio.Lock:
        lock = self._vc_join_locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._vc_join_locks[chat_id] = lock
        return lock

    def get_generation(self, chat_id: int) -> int:
        return self._chat_generation[chat_id]

    def bump_generation(self, chat_id: int) -> int:
        self._chat_generation[chat_id] += 1
        return self._chat_generation[chat_id]

    def cancel_idle_leave(self, chat_id: int) -> None:
        task = self._idle_leave_tasks.pop(chat_id, None)
        if task is not None and not task.done():
            task.cancel()

    def schedule_idle_leave(self, chat_id: int, delay: int = 45) -> None:
        self.cancel_idle_leave(chat_id)

        async def _idle_leave() -> None:
            try:
                await asyncio.sleep(delay)
                async with utils.get_chat_lock(chat_id):
                    if await db.get_call(chat_id) or queue.get_queue(chat_id):
                        return
                    await self.stop(chat_id)
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                logger.debug("Idle VC leave error in %s: %s", chat_id, sanitize_error(ex))

        task = spawn_tracked_task(_idle_leave(), name=f"idle_leave:{chat_id}")
        self._idle_leave_tasks[chat_id] = task
        task.add_done_callback(
            lambda done_t, cid=chat_id: (
                self._idle_leave_tasks.pop(cid, None)
                if self._idle_leave_tasks.get(cid) is done_t
                else None
            )
        )

    def cancel_mute_leave(self, chat_id: int) -> None:
        task = self._mute_leave_tasks.pop(chat_id, None)
        if task is not None and not task.done():
            task.cancel()

    def schedule_mute_leave(self, chat_id: int, delay: int | None = None) -> None:
        existing = self._mute_leave_tasks.get(chat_id)
        if existing is not None and not existing.done():
            return
        wait_sec = (
            delay
            if delay is not None
            else getattr(config, "VC_MUTE_LEAVE_SECONDS", 150)
        )

        async def _mute_leave() -> None:
            try:
                await asyncio.sleep(wait_sec)
                async with utils.get_chat_lock(chat_id):
                    if not await db.get_call(chat_id):
                        return
                    logger.info("vc_auto_leave_muted chat_id=%s", chat_id)
                    await self.stop(chat_id)
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                logger.debug("Mute VC leave error in %s: %s", chat_id, sanitize_error(ex))

        task = spawn_tracked_task(_mute_leave(), name=f"mute_leave:{chat_id}")
        self._mute_leave_tasks[chat_id] = task
        task.add_done_callback(
            lambda done_t, cid=chat_id: (
                self._mute_leave_tasks.pop(cid, None)
                if self._mute_leave_tasks.get(cid) is done_t
                else None
            )
        )

    def handle_assistant_mute_state(self, chat_id: int, muted: bool) -> None:
        if muted:
            if chat_id in db.active_calls or chat_id in self._assistant_vc_connected:
                self.schedule_mute_leave(chat_id)
        else:
            self.cancel_mute_leave(chat_id)

    @staticmethod
    def _is_protected_chat(chat_id: int) -> bool:
        if chat_id >= 0:
            return True
        protected: set[int] = {0}
        for attr in ("STORAGE_CHANNEL_ID", "LOGGER_ID", "LOG_GROUP_ID"):
            val = getattr(config, attr, 0)
            if isinstance(val, int) and val != 0:
                protected.add(val)
        for attr in ("SUPPORT_CHAT", "SUPPORT_CHANNEL"):
            val = getattr(config, attr, None)
            if isinstance(val, int) and val != 0:
                protected.add(val)
        logger_id = getattr(app, "logger", 0)
        if isinstance(logger_id, int) and logger_id != 0:
            protected.add(logger_id)
        return chat_id in protected

    def cancel_group_leave(self, chat_id: int) -> None:
        task = self._group_leave_tasks.pop(chat_id, None)
        if task is not None and not task.done():
            task.cancel()

    def schedule_group_leave(self, chat_id: int, delay: int | None = None) -> None:
        if self._is_protected_chat(chat_id):
            return
        self.cancel_group_leave(chat_id)
        wait_sec = (
            delay
            if delay is not None
            else getattr(config, "ASSISTANT_LEAVE_INACTIVE_SECONDS", 1800)
        )

        async def _group_leave() -> None:
            try:
                await asyncio.sleep(wait_sec)
                if self._is_protected_chat(chat_id):
                    return
                async with utils.get_chat_lock(chat_id):
                    if (
                        await db.get_call(chat_id)
                        or queue.get_queue(chat_id)
                        or chat_id in self._assistant_vc_connected
                    ):
                        return
                    ub = await db.get_client(chat_id)
                    if not ub:
                        return
                    try:
                        await ub.leave_chat(chat_id)
                        self._assistant_member_chats.discard(chat_id)
                        logger.info("assistant_auto_leave_inactive chat_id=%s", chat_id)
                    except Exception as ex:
                        logger.debug(
                            "Assistant inactive leave skipped in %s: %s",
                            chat_id,
                            sanitize_error(ex),
                        )
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                logger.debug("Group leave error in %s: %s", chat_id, sanitize_error(ex))

        task = spawn_tracked_task(_group_leave(), name=f"group_leave:{chat_id}")
        self._group_leave_tasks[chat_id] = task
        task.add_done_callback(
            lambda done_t, cid=chat_id: (
                self._group_leave_tasks.pop(cid, None)
                if self._group_leave_tasks.get(cid) is done_t
                else None
            )
        )

    async def pause(self, chat_id: int) -> bool:
        client = await db.get_assistant(chat_id)
        await db.playing(chat_id, paused=True)
        return await client.pause(chat_id)

    async def resume(self, chat_id: int) -> bool:
        client = await db.get_assistant(chat_id)
        await db.playing(chat_id, paused=False)
        return await client.resume(chat_id)

    def cleanup_file(self, file_path: str | None) -> None:
        if not file_path or not isinstance(file_path, str):
            return
        try:
            downloads_dir = Path("downloads").resolve()
            cache_audio_dir = Path("downloads/cache_audio").resolve()
            target = Path(file_path).resolve()
            if downloads_dir not in target.parents:
                return
            if cache_audio_dir in target.parents or target == cache_audio_dir:
                return
            if any(
                item.file_path == file_path
                for q in queue.queues.values()
                for item in q
            ):
                return
            if target.is_file():
                os.remove(target)
        except OSError:
            pass

    def invalidate_autoplay(self, chat_id: int) -> None:
        self._staged_autoplay.pop(chat_id, None)
        task = self._autoplay_prefetch_tasks.pop(chat_id, None)
        if task is not None and not task.done():
            task.cancel()

    def _record_history(
        self,
        chat_id: int,
        video_id: str | None,
        title: str | None = None,
        max_chats: int = 512,
    ) -> None:
        if video_id:
            hist = self._history[chat_id]
            if video_id not in hist:
                hist.append(video_id)
            while len(self._history) > max_chats:
                self._history.pop(next(iter(self._history)), None)
        if title:
            norm_title = yt.normalize_title(title)
            if norm_title:
                thist = self._title_history[chat_id]
                if norm_title not in thist:
                    thist.append(norm_title)
                while len(self._title_history) > max_chats:
                    self._title_history.pop(next(iter(self._title_history)), None)

    def schedule_autoplay_prefetch(
        self, chat_id: int, current_media: Media | Track
    ) -> None:
        if not getattr(config, "PREFETCH_ENABLED", True):
            return
        if not current_media or not current_media.id or not current_media.title:
            return
        self._record_history(chat_id, current_media.id, current_media.title)
        if self._consecutive_autoplay[chat_id] >= getattr(config, "AUTOPLAY_MAX_CONSECUTIVE", 15):
            return
        existing = self._autoplay_prefetch_tasks.get(chat_id)
        if existing is not None and not existing.done():
            return

        expected_gen = self.get_generation(chat_id)

        async def _prefetch_autoplay() -> None:
            try:
                if not await self._has_human_listeners(chat_id):
                    return
                if not await db.get_autoplay(chat_id):
                    return
                await wait_for_playback_idle(timeout=2.0)
                if self.get_generation(chat_id) != expected_gen:
                    return
                candidates = await yt.search_related_candidates(
                    video_id=current_media.id or "",
                    title=current_media.title or "",
                    channel_name=getattr(current_media, "channel_name", None),
                    exclude_ids=set(self._history[chat_id]) | yt.get_cooldown_ids(),
                    exclude_titles=set(self._title_history[chat_id]),
                    video=current_media.video,
                    max_candidates=2,
                )
                if not candidates or self.get_generation(chat_id) != expected_gen:
                    return

                # Stage A: Lightweight cache lookup first (Local Disk -> SQLite -> Assistant fallback)
                for cand in candidates:
                    cached_path = await self.resolve_playable_path(cand, cache_only=True)
                    if self.get_generation(chat_id) != expected_gen:
                        return
                    if cached_path:
                        cand.file_path = cached_path
                        self._staged_autoplay[chat_id] = cand
                        logger.info(
                            "Autoplay Stage A cache-staged chat=%s id=%s",
                            chat_id,
                            cand.id,
                        )
                        return

                # Stage B: Uncached -> deferred Priority 2 (LOW) background transcode
                if self.AUTOPLAY_STAGE_B_SETTLE_SEC > 0:
                    await asyncio.sleep(self.AUTOPLAY_STAGE_B_SETTLE_SEC)
                await wait_for_playback_idle(timeout=4.0)
                if self.get_generation(chat_id) != expected_gen:
                    return
                if not await self._has_human_listeners(chat_id):
                    return
                top_cand = candidates[0]
                prepared = await self.resolve_playable_path(
                    top_cand,
                    use_prefetch_sem=True,
                    priority=PRIORITY_LOW,
                )
                if self.get_generation(chat_id) != expected_gen:
                    return
                if prepared:
                    top_cand.file_path = prepared
                    self._staged_autoplay[chat_id] = top_cand
                    logger.info(
                        "Autoplay Stage B prepared chat=%s id=%s",
                        chat_id,
                        top_cand.id,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                logger.debug("Autoplay prefetch error in chat=%s: %s", chat_id, sanitize_error(ex))

        task = spawn_tracked_task(_prefetch_autoplay(), name=f"ap_prefetch:{chat_id}")
        self._autoplay_prefetch_tasks[chat_id] = task
        task.add_done_callback(
            lambda done_t, cid=chat_id: (
                self._autoplay_prefetch_tasks.pop(cid, None)
                if self._autoplay_prefetch_tasks.get(cid) is done_t
                else None
            )
        )

    def clear_skip_votes(self, chat_id: int) -> None:
        self._skip_votes.pop(chat_id, None)

    def cast_skip_vote(
        self, chat_id: int, user_id: int, track_key: str
    ) -> tuple[str, int, int]:
        existing = self._skip_votes.get(chat_id)
        if not existing or existing[0] != track_key:
            voters: set[int] = set()
            self._skip_votes[chat_id] = (track_key, voters)
        else:
            voters = existing[1]

        if user_id in voters:
            return "already_voted", len(voters), self.VOTE_SKIP_THRESHOLD

        voters.add(user_id)
        count = len(voters)
        if count >= self.VOTE_SKIP_THRESHOLD:
            self._skip_votes.pop(chat_id, None)
            return "passed", count, self.VOTE_SKIP_THRESHOLD
        return "voted", count, self.VOTE_SKIP_THRESHOLD

    async def add_skip_vote(self, chat_id: int, user_id: int) -> tuple[bool, int, int]:
        curr = queue.get_current(chat_id)
        track_key = f"{curr.id}:{curr.title}" if curr else "none"
        status, count, req = self.cast_skip_vote(chat_id, user_id, track_key)
        return status == "passed", count, req

    async def stop(self, chat_id: int, *, schedule_group_leave: bool = True) -> None:
        self.bump_generation(chat_id)
        self.cancel_idle_leave(chat_id)
        self.cancel_mute_leave(chat_id)
        try:
            from violetmusic.plugins.misc import cancel_chat_prefetch
            cancel_chat_prefetch(chat_id)
        except Exception:
            pass

        client = await db.get_assistant(chat_id)
        queued_items = queue.get_queue(chat_id)
        queue.clear(chat_id)
        self.invalidate_autoplay(chat_id)
        self._consecutive_autoplay.pop(chat_id, None)
        self._skip_votes.pop(chat_id, None)
        self._assistant_vc_connected.discard(chat_id)
        self._stream_started_at.pop(chat_id, None)
        self._stream_expected_sec.pop(chat_id, None)
        self._release_playback_file(chat_id)
        self._chat_generation.pop(chat_id, None)
        vc_lock = self._vc_join_locks.get(chat_id)
        if vc_lock is not None and not vc_lock.locked():
            self._vc_join_locks.pop(chat_id, None)
        await db.remove_call(chat_id)
        await db.set_loop(chat_id, 0)

        try:
            await client.leave_call(chat_id, close=False)
        except Exception:
            pass

        for item in queued_items:
            self.cleanup_file(item.file_path)

        if schedule_group_leave and chat_id < 0:
            self.schedule_group_leave(chat_id)

    async def stop_all(self) -> None:
        for cid in list(self._mute_leave_tasks):
            self.cancel_mute_leave(cid)
        for cid in list(self._group_leave_tasks):
            self.cancel_group_leave(cid)
        for chat_id in list(db.active_calls):
            try:
                async with utils.get_chat_lock(chat_id):
                    await self.stop(chat_id, schedule_group_leave=False)
            except Exception:
                pass


    async def prewarm_call(self, chat_id: int) -> None:
        if chat_id in self._assistant_vc_connected or chat_id in db.active_calls:
            return
        try:
            ub = await db.get_client(chat_id)
            if ub:
                await ub.resolve_peer(chat_id)
                self._assistant_member_chats.add(chat_id)
            await db.get_assistant(chat_id)
        except Exception:
            pass

    ensure_assistant_ready = prewarm_call

    async def resolve_playable_path(
        self,
        media: Media | Track,
        use_prefetch_sem: bool = False,
        priority: int | None = None,
        cache_only: bool = False,
    ) -> str | None:
        t0 = time.perf_counter()
        if media.file_path:
            return media.file_path
        if not media.id:
            return None

        if not media.video:
            from violetmusic.helpers._media_cache import (
                CACHE_AUDIO_DIR,
                cleanup_partial_media_file,
                find_cached_audio_on_disk,
                get_tg_cached_audio,
                get_valid_cached_audio,
                invalidate_tg_cached_audio,
            )

            # Tier 1: Hot local disk cache (<1ms)
            if cached := find_cached_audio_on_disk(media.id):
                elapsed = (time.perf_counter() - t0) * 1000
                record_cache_hit()
                record_metric("resolve_ms", elapsed)
                spawn_tracked_task(
                    db.touch_media_cache(f"{media.id}:audio", time.time()),
                    name=f"touch_disk:{media.id}",
                )
                logger.info(
                    "resolve_playable_path cache_hit (%s) in %.0fms",
                    media.id,
                    elapsed,
                )
                return cached

            if cached := await get_valid_cached_audio(f"{media.id}:audio"):
                elapsed = (time.perf_counter() - t0) * 1000
                record_cache_hit()
                record_metric("resolve_ms", elapsed)
                logger.info(
                    "resolve_playable_path cache_hit (%s) in %.0fms",
                    media.id,
                    elapsed,
                )
                return cached

            # Tier 2: SQLite -> Telegram Storage recovery (Priority 1 MEDIUM)
            tg_row = await get_tg_cached_audio(media.id)
            if tg_row and (tg_row.get("tg_file_id") or (tg_row.get("tg_chat_id") and tg_row.get("tg_message_id"))):
                CACHE_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
                row_mime = (tg_row.get("media_type") or "").lower()
                ext = ".opus" if "opus" in row_mime else ".m4a"
                target_path = CACHE_AUDIO_DIR / f"{media.id}{ext}"
                dl_timeout = (
                    self.TG_CACHE_PREFETCH_DL_TIMEOUT
                    if use_prefetch_sem
                    else self.TG_CACHE_DL_TIMEOUT
                )
                downloaded = None
                timed_out = False

                async def _download_from_tg() -> str | None:
                    res = None
                    tg_chat_id = tg_row.get("tg_chat_id")
                    tg_msg_id = tg_row.get("tg_message_id")
                    if tg_chat_id and tg_msg_id and hasattr(app, "get_messages"):
                        try:
                            msg_obj = await app.get_messages(tg_chat_id, tg_msg_id)
                            if msg_obj and getattr(msg_obj, "audio", None):
                                res = await app.download_media(
                                    msg_obj,
                                    file_name=str(target_path),
                                )
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            res = None
                    if not res and tg_row.get("tg_file_id"):
                        res = await app.download_media(
                            tg_row["tg_file_id"],
                            file_name=str(target_path),
                        )
                    return res

                try:
                    async with MEDIA_SCHEDULER.slot(priority=PRIORITY_MEDIUM):
                        downloaded = await asyncio.wait_for(
                            _download_from_tg(),
                            timeout=dl_timeout,
                        )
                    if (
                        downloaded
                        and os.path.isfile(downloaded)
                        and os.path.getsize(downloaded) > 10240
                    ):
                        elapsed = (time.perf_counter() - t0) * 1000
                        record_tg_cache_hit()
                        record_metric("resolve_ms", elapsed)
                        spawn_tracked_task(
                            db.touch_tg_cached_audio(media.id),
                            name=f"touch_tg:{media.id}",
                        )
                        logger.info(
                            "resolve_playable_path tg_cache_hit (%s) in %.0fms",
                            media.id,
                            elapsed,
                        )
                        return str(downloaded)
                except asyncio.TimeoutError:
                    timed_out = True
                    await asyncio.to_thread(cleanup_partial_media_file, target_path)
                    logger.warning(
                        "tg_cache_timeout id=%s timeout=%.1fs elapsed=%.0fms; falling back to disk_dl",
                        media.id,
                        dl_timeout,
                        (time.perf_counter() - t0) * 1000,
                    )
                except asyncio.CancelledError:
                    await asyncio.to_thread(cleanup_partial_media_file, target_path)
                    raise
                except Exception as ex:
                    await asyncio.to_thread(cleanup_partial_media_file, target_path)
                    logger.debug(
                        "TG cache download failed for %s: %s",
                        media.id,
                        sanitize_error(ex),
                    )
                if not timed_out:
                    await asyncio.to_thread(cleanup_partial_media_file, target_path)
                    await invalidate_tg_cached_audio(media.id)
                    record_cache_invalidation()

            # Tier 3: Assistant (userbot) storage channel fallback on SQLite miss
            if assistant_path := await yt.search_assistant_storage_channel(
                media.id,
                title=media.title or "",
                duration=int(getattr(media, "duration_sec", 0) or 0),
            ):
                elapsed = (time.perf_counter() - t0) * 1000
                record_tg_cache_hit()
                record_metric("resolve_ms", elapsed)
                logger.info(
                    "resolve_playable_path assistant_cache_hit (%s) in %.0fms",
                    media.id,
                    elapsed,
                )
                return assistant_path

            record_tg_cache_miss()
        elif cached := yt._find_cached_file(media.id, media.video):
            elapsed = (time.perf_counter() - t0) * 1000
            record_cache_hit()
            record_metric("resolve_ms", elapsed)
            logger.info(
                "resolve_playable_path video_cache_hit (%s) in %.0fms",
                media.id,
                elapsed,
            )
            return cached

        if cache_only:
            return None

        # Tier 4: Cold YouTube extraction + 192k Opus EQ transcode + TG upload
        record_cache_miss()
        eff_priority = priority if priority is not None else (PRIORITY_LOW if use_prefetch_sem else PRIORITY_HIGH)
        track_title = media.title or ""
        track_artist = getattr(media, "channel_name", "") or ""
        track_dur = int(getattr(media, "duration_sec", 0) or 0)
        local_path, is_progressive = await yt.prepare_progressive_or_full(
            media.id,
            video=media.video,
            title=track_title,
            artist=track_artist,
            duration=track_dur,
            use_prefetch_sem=use_prefetch_sem,
            priority=eff_priority,
        )
        if (
            local_path
            and not local_path.startswith(("http://", "https://"))
            and (not os.path.isfile(local_path) or os.path.getsize(local_path) <= 10240)
        ):
            local_path = None
        setattr(media, "_is_progressive", is_progressive)
        elapsed = (time.perf_counter() - t0) * 1000
        if local_path:
            yt.clear_track_failure(media.id)
            record_metric("resolve_ms", elapsed)
        else:
            if not yt.is_track_in_cooldown(media.id):
                yt.record_track_failure(media.id, "resolve_failed")
        logger.info(
            "resolve_playable_path %s (%s) ok=%s cooldown=%s in %.0fms",
            "progressive_dl" if is_progressive else "disk_dl",
            media.id,
            bool(local_path),
            yt.is_track_in_cooldown(media.id),
            elapsed,
        )
        return local_path

    async def play_media(
        self,
        chat_id: int,
        message: Message,
        media: Media | Track,
        seek_time: int = 0,
        cmd_start_ts: float | None = None,
    ) -> None:
        t0 = time.perf_counter()
        self.cancel_idle_leave(chat_id)
        self.cancel_group_leave(chat_id)
        expected_gen = self.get_generation(chat_id)
        client = await db.get_assistant(chat_id)
        _lang = await lang.get_lang(chat_id)

        if not media.file_path:
            await utils.safe_edit_message(
                message, _lang["error_no_file"].format(config.SUPPORT_CHAT)
            )
            return await self.play_next(chat_id)

        is_remote = media.file_path.startswith(("http://", "https://"))
        if not is_remote and (not os.path.isfile(media.file_path) or os.path.getsize(media.file_path) <= 10240):
            logger.warning(
                "Invalid or empty local audio file in chat=%s (%s): %s",
                chat_id,
                media.id,
                media.file_path,
            )
            await utils.safe_edit_message(
                message, _lang["error_no_file"].format(config.SUPPORT_CHAT)
            )
            return await self.play_next(chat_id, allow_autoplay=False)

        def _warn_if_slow_tgcalls_play(
            src_label: str,
            was_active: bool,
            qual_name: str,
            elapsed_ms: float,
            lock_ms: float = 0.0,
            pace_ms: float = 0.0,
        ) -> None:
            if elapsed_ms > 500.0:
                diag = get_ffmpeg_diagnostics()
                logger.warning(
                    "Slow tgcalls_play detected chat=%s id=%s state=%s source=%s quality=%s elapsed=%.0fms lock=%.0fms pace=%.0fms live_ffmpeg=%s live_cpu=%s bg_ffmpeg=%s bg_pid=%s bg_cpu=%s loop_lag=%sms cores=%s",
                    chat_id,
                    media.id,
                    "active_switch" if was_active else "cold_join",
                    src_label,
                    qual_name,
                    elapsed_ms,
                    lock_ms,
                    pace_ms,
                    diag["live_ffmpeg"],
                    diag["live_cpu_pct"],
                    diag["active_ffmpeg"],
                    diag["pid"],
                    diag["cpu_pct"],
                    diag["loop_lag_ms"],
                    diag["cpu_per_core"],
                )

        quality_name = str(
            getattr(config, "VC_AUDIO_QUALITY", "HIGH") or "HIGH"
        ).strip().upper()
        audio_quality = getattr(
            types.AudioQuality, quality_name, types.AudioQuality.HIGH
        )
        effective_quality_name = (
            quality_name if hasattr(types.AudioQuality, quality_name) else "HIGH"
        )

        def _build_stream(path: str, remote_flag: bool) -> types.MediaStream:
            ff_parts = []
            if seek_time > 1:
                ff_parts.append(f"-ss {seek_time}")
            if remote_flag:
                ff_parts.append(
                    "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 2 -probesize 131072 -analyzeduration 500000"
                )
            else:
                ff_parts.append("-probesize 65536 -analyzeduration 250000")
            return types.MediaStream(
                media_path=path,
                audio_parameters=audio_quality,
                video_parameters=types.VideoQuality.HD_720p,
                audio_flags=types.MediaStream.Flags.REQUIRED,
                video_flags=(
                    types.MediaStream.Flags.AUTO_DETECT
                    if media.video
                    else types.MediaStream.Flags.IGNORE
                ),
                ffmpeg_parameters=" ".join(ff_parts) if ff_parts else None,
            )

        try:
            source_label = (
                "url"
                if is_remote
                else ("progressive_disk" if getattr(media, "_is_progressive", False) else "disk")
            )
            stream = _build_stream(media.file_path, is_remote)
            prep_ms = (time.perf_counter() - t0) * 1000
            tgcalls_play_ms = 0.0
            vc_lock_ms = 0.0
            peer_resolve_ms = 0.0
            pace_ms = 0.0
            t_lock_req = time.perf_counter()
            async with self.get_vc_join_lock(chat_id):
                vc_lock_ms = (time.perf_counter() - t_lock_req) * 1000
                if self.get_generation(chat_id) != expected_gen:
                    logger.debug("Skipping stale play_media in chat=%s (gen mismatch)", chat_id)
                    return
                was_connected = chat_id in self._assistant_vc_connected
                if not was_connected and chat_id not in self._assistant_member_chats:
                    t_peer = time.perf_counter()
                    try:
                        ub = await db.get_client(chat_id)
                        if ub and hasattr(ub, "resolve_peer"):
                            await ub.resolve_peer(chat_id)
                            self._assistant_member_chats.add(chat_id)
                    except Exception:
                        pass
                    peer_resolve_ms = (time.perf_counter() - t_peer) * 1000
                async with playback_transition():
                    if not (was_connected and seek_time > 0):
                        t_pace = time.perf_counter()
                        await self._pace_tgcalls_play(client)
                        pace_ms = (time.perf_counter() - t_pace) * 1000
                    t_tgcalls = time.perf_counter()
                    self._acquire_playback_file(chat_id, media.file_path)
                    try:
                        await client.play(
                            chat_id=chat_id,
                            stream=stream,
                            config=types.GroupCallConfig(auto_start=False),
                        )
                        tgcalls_play_ms = (time.perf_counter() - t_tgcalls) * 1000
                        _warn_if_slow_tgcalls_play(
                            source_label,
                            was_connected,
                            effective_quality_name,
                            tgcalls_play_ms,
                            vc_lock_ms,
                            pace_ms,
                        )
                    except (exceptions.NoActiveGroupCall, RTMPStreamingUnsupported):
                        self._release_playback_file(chat_id)
                        raise
                    except Exception as stream_err:
                        if not is_remote or not media.id:
                            self._release_playback_file(chat_id)
                            raise
                        logger.debug(
                            "Remote stream failed in %s (%s), falling back to local: %s",
                            chat_id,
                            media.id,
                            sanitize_error(stream_err),
                        )
                        yt._stream_url_cache.pop(f"{media.id}:{'v' if media.video else 'a'}", None)
                        local_path = await yt.download(
                            media.id,
                            video=media.video,
                            title=media.title or "",
                            artist=getattr(media, "channel_name", "") or "",
                        )
                        if not local_path or self.get_generation(chat_id) != expected_gen:
                            self._release_playback_file(chat_id)
                            raise
                        media.file_path = local_path
                        source_label = "disk"
                        t_pace2 = time.perf_counter()
                        await self._pace_tgcalls_play(client)
                        pace_ms += (time.perf_counter() - t_pace2) * 1000
                        self._acquire_playback_file(chat_id, local_path)
                        t_tgcalls = time.perf_counter()
                        await client.play(
                            chat_id=chat_id,
                            stream=_build_stream(local_path, False),
                            config=types.GroupCallConfig(auto_start=False),
                        )
                        tgcalls_play_ms = (time.perf_counter() - t_tgcalls) * 1000
                        _warn_if_slow_tgcalls_play(
                            source_label,
                            was_connected,
                            effective_quality_name,
                            tgcalls_play_ms,
                            vc_lock_ms,
                            pace_ms,
                        )
            self._assistant_vc_connected.add(chat_id)
            self._stream_started_at[chat_id] = time.monotonic()
            self._stream_expected_sec[chat_id] = int(getattr(media, "duration_sec", 0) or 0)
            record_metric("vc_join_ms", tgcalls_play_ms)
            if cmd_start_ts is not None:
                record_metric("cmd_to_audio_ms", (time.perf_counter() - cmd_start_ts) * 1000.0)

            if not seek_time:
                media.time = 1
                self._skip_votes.pop(chat_id, None)
                self._record_history(chat_id, media.id, media.title)
                if media.user != "✨ Autoplay":
                    self._consecutive_autoplay[chat_id] = 0
                await db.add_call(chat_id)
                self.invalidate_autoplay(chat_id)
                if len(queue.get_queue(chat_id)) > 1:
                    from violetmusic.plugins.misc import schedule_prefetch

                    schedule_prefetch(chat_id, lookahead=1)
                elif await db.get_autoplay(chat_id):
                    self.schedule_autoplay_prefetch(chat_id, media)
                total_ms = (time.perf_counter() - t0) * 1000
                record_metric("play_media_ms", total_ms)
                diag = get_ffmpeg_diagnostics()
                ext_tag = (
                    "remote"
                    if is_remote
                    else (Path(media.file_path).suffix.lstrip(".") or "file")
                )
                logger.info(
                    "play_media chat=%s id=%s source=%s/%s quality=%s prep=%.0fms lock=%.0fms peer=%.0fms pace=%.0fms tgcalls_play=%.0fms total=%.0fms live_ffmpeg=%s live_cpu=%s bg_ffmpeg=%s bg_pid=%s bg_cpu=%s loop_lag=%sms",
                    chat_id,
                    media.id,
                    source_label,
                    ext_tag,
                    effective_quality_name,
                    prep_ms,
                    vc_lock_ms,
                    peer_resolve_ms,
                    pace_ms,
                    tgcalls_play_ms,
                    total_ms,
                    diag["live_ffmpeg"],
                    diag["live_cpu_pct"],
                    diag["active_ffmpeg"],
                    diag["pid"],
                    diag["cpu_pct"],
                    diag["loop_lag_ms"],
                )

                _mood = yt.detect_mood(
                    f"{media.title or ''} {getattr(media, 'channel_name', '') or ''}"
                )
                _mood_labels = {
                    "sad": "Sad",
                    "romantic": "Romantic",
                    "chill_lofi": "Chill",
                    "party_upbeat": "Upbeat",
                    "neutral": "Balanced",
                }
                _safe_title = html.escape(media.title or "Unknown")
                _safe_url = html.escape(media.url or "", quote=True)
                _safe_user = (
                    media.user
                    if media.user and "<a " in media.user
                    else html.escape(str(media.user or "Unknown"))
                )
                _title_html = (
                    f"<a href='{_safe_url}'>{_safe_title}</a>"
                    if _safe_url
                    else f"<b>{_safe_title}</b>"
                )
                _ded_to_id = getattr(media, "dedicated_to_id", None)
                _ded_to_name = getattr(media, "dedicated_to_name", None)
                _ded_line = ""
                if _ded_to_id and _ded_to_name:
                    _ded_line = (
                        f'\n💌 <b>Dedicated to:</b> <a href="tg://user?id={_ded_to_id}">'
                        f"{html.escape(str(_ded_to_name))}</a>"
                    )
                text = (
                    "<blockquote>"
                    '<tg-emoji emoji-id="5368324170671202286">🎵</tg-emoji> <b><u>Now Playing</u></b>\n\n'
                    f'<tg-emoji emoji-id="5352809547619773282">▶</tg-emoji> <b>Title:</b> {_title_html}\n'
                    f'<tg-emoji emoji-id="5422649048436675690">⏱</tg-emoji> <b>Duration:</b> {html.escape(str(media.duration or "00:00"))} min\n'
                    f'<tg-emoji emoji-id="5420315771991497307">🎧</tg-emoji> <b>Vibe:</b> {_mood_labels.get(_mood, "Balanced")} · <i>Studio Audio</i>\n'
                    f'<tg-emoji emoji-id="5373034700037846260">👤</tg-emoji> <b>Requested by:</b> {_safe_user}'
                    f"{_ded_line}"
                    "</blockquote>"
                )
                async def _deliver_now_playing() -> None:
                    try:
                        keyboard = buttons.controls(
                            chat_id,
                            autoplay=await db.get_autoplay(chat_id),
                            vidid=media.id,
                        )
                        edited = await utils.safe_edit_message(
                            message, text, reply_markup=keyboard
                        )
                        if not edited:
                            sent = await utils.safe_send(
                                chat_id, text, reply_markup=keyboard
                            )
                            if sent:
                                media.message_id = sent.id
                    except asyncio.CancelledError:
                        raise
                    except Exception as ui_err:
                        logger.debug(
                            "Now Playing UI delivery failed in chat=%s: %s",
                            chat_id,
                            sanitize_error(ui_err),
                        )

                spawn_tracked_task(
                    _deliver_now_playing(),
                    name=f"now_playing:{chat_id}",
                )
        except FileNotFoundError:
            await utils.safe_edit_message(
                message, _lang["error_no_file"].format(config.SUPPORT_CHAT)
            )
            await self.play_next(chat_id, allow_autoplay=False)
        except exceptions.NoActiveGroupCall:
            logger.warning("NoActiveGroupCall in chat=%s", chat_id)
            self._assistant_vc_connected.discard(chat_id)
            await self.stop(chat_id)
            await utils.safe_edit_message(message, _lang["error_no_call"])
        except exceptions.NoAudioSourceFound:
            logger.warning("NoAudioSourceFound in chat=%s path=%s", chat_id, media.file_path)
            await utils.safe_edit_message(message, _lang["error_no_audio"])
            await self.play_next(chat_id, allow_autoplay=False)
        except (ConnectionError, ConnectionNotFound, TelegramServerError) as ntg_err:
            logger.warning(
                "NTgCalls transport error in chat=%s (%s): %s",
                chat_id,
                type(ntg_err).__name__,
                sanitize_error(ntg_err),
            )
            self._assistant_vc_connected.discard(chat_id)
            await self.stop(chat_id)
            await utils.safe_edit_message(message, _lang["error_tg_server"])
        except RTMPStreamingUnsupported as rtmp_err:
            logger.warning(
                "NTgCalls RTMP error in chat=%s: %s",
                chat_id,
                sanitize_error(rtmp_err),
            )
            self._assistant_vc_connected.discard(chat_id)
            await self.stop(chat_id)
            await utils.safe_edit_message(message, _lang["error_rtmp"])
        except Exception as ex:
            logger.warning("Playback failed in %s: %s", chat_id, sanitize_error(ex))
            if type(ex).__name__ in {
                "UserBannedInChannel",
                "ChatAdminRequired",
                "ChannelPrivate",
                "GroupcallForbidden",
                "ChatWriteForbidden",
                "PeerIdInvalid",
            }:
                self._assistant_vc_connected.discard(chat_id)
                await self.stop(chat_id)
                return
            await self.play_next(chat_id, allow_autoplay=False)


    async def replay(self, chat_id: int) -> None:
        if not await db.get_call(chat_id):
            return

        media = queue.get_current(chat_id)
        if not media:
            return
        _lang = await lang.get_lang(chat_id)
        is_remote = bool(media.file_path and media.file_path.startswith(("http://", "https://")))
        if not media.file_path or (not is_remote and not os.path.isfile(media.file_path)):
            media.file_path = None
            media.file_path = await self.resolve_playable_path(media)
        msg = await app.send_message(chat_id=chat_id, text=_lang["play_again"])
        media.message_id = msg.id
        await self.play_media(chat_id, msg, media)


    async def _has_human_listeners(self, chat_id: int) -> bool:
        try:
            client = await db.get_assistant(chat_id)
            ub = await db.get_client(chat_id)
            participants = await client.get_participants(chat_id)
            if not participants:
                logger.info(
                    "Autoplay listener check in chat=%s returned empty participants; assuming active",
                    chat_id,
                )
                return True
            ub_id = getattr(ub, "id", None)
            has_human = any(
                (getattr(p, "user_id", None) or getattr(getattr(p, "peer", None), "user_id", None)) != ub_id
                for p in participants
            )
            if not has_human:
                logger.info(
                    "Autoplay skipped in chat=%s: no human listeners in VC (participants=%d)",
                    chat_id,
                    len(participants),
                )
            return has_human
        except Exception as ex:
            logger.debug(
                "Autoplay listener check error in chat=%s (%s); assuming active",
                chat_id,
                sanitize_error(ex),
            )
            return True

    async def _try_autoplay(self, chat_id: int, last_media: Media | Track) -> bool:
        if not await self._has_human_listeners(chat_id):
            return False

        self._record_history(chat_id, last_media.id, last_media.title)

        staged = self._staged_autoplay.pop(chat_id, None)
        staged_ok = False
        chosen: Track | None = None
        msg = None
        tried_ids: set[str] = set()
        if last_media.id:
            tried_ids.add(last_media.id)

        if staged and staged.id:
            if yt.is_track_in_cooldown(staged.id):
                logger.info(
                    "Autoplay skipped staged candidate in cooldown chat=%s id=%s",
                    chat_id,
                    staged.id,
                )
            elif (
                staged.id not in self._history[chat_id]
                and not yt.is_duplicate_title(staged.title or "", set(self._title_history[chat_id]))
            ):
                tried_ids.add(staged.id)
                msg = await utils.safe_send(chat_id, "✨ Autoplay: loading next track...")
                if not msg:
                    logger.warning("Autoplay aborted in chat=%s: failed to send status message", chat_id)
                    return False
                staged.file_path = await self.resolve_playable_path(staged)
                if staged.file_path:
                    chosen = staged
                    staged_ok = True
                else:
                    if not yt.is_track_in_cooldown(staged.id):
                        yt.record_track_failure(staged.id, "autoplay_staged_failed")
                    logger.warning(
                        "Autoplay staged candidate failed to resolve in chat=%s: %s (%r); falling back to search",
                        chat_id,
                        staged.id,
                        staged.title,
                    )

        if not staged_ok:
            remaining_attempts = 5
            cooldown_ids = yt.get_cooldown_ids()

            async def _ensure_msg():
                nonlocal msg
                if not msg:
                    msg = await utils.safe_send(chat_id, "✨ Autoplay: loading next track...")
                    if not msg:
                        logger.warning("Autoplay aborted in chat=%s: failed to send status message", chat_id)
                return msg

            async def _try_resolve_batch(cands: list[Track]) -> Track | None:
                nonlocal remaining_attempts
                for cand in cands:
                    if remaining_attempts <= 0:
                        break
                    if not cand.id or cand.id in tried_ids or cand.id in cooldown_ids:
                        continue
                    tried_ids.add(cand.id)
                    remaining_attempts -= 1
                    cand.file_path = await self.resolve_playable_path(cand)
                    if cand.file_path:
                        return cand
                    if not yt.is_track_in_cooldown(cand.id):
                        yt.record_track_failure(cand.id, "autoplay_resolve_failed")
                    cooldown_ids.add(cand.id)
                    logger.warning(
                        "Autoplay candidate failed to resolve in chat=%s: %s (%r) (cooldown applied)",
                        chat_id,
                        cand.id,
                        cand.title,
                    )
                return None

            candidates = await yt.search_related_candidates(
                video_id=last_media.id or "",
                title=last_media.title or "",
                channel_name=getattr(last_media, "channel_name", None),
                exclude_ids=set(self._history[chat_id]) | tried_ids | cooldown_ids,
                exclude_titles=set(self._title_history[chat_id]),
                video=last_media.video,
                max_candidates=6,
            )
            if candidates:
                if not await _ensure_msg():
                    return False
                chosen = await _try_resolve_batch(candidates)

            if not chosen and remaining_attempts > 0 and (last_media.title or "").strip():
                recovery_candidates = await yt.search_related_candidates(
                    video_id="",
                    title=last_media.title or "",
                    channel_name=getattr(last_media, "channel_name", None),
                    exclude_ids=set(self._history[chat_id]) | tried_ids | cooldown_ids,
                    exclude_titles=set(self._title_history[chat_id]),
                    video=last_media.video,
                    max_candidates=min(4, remaining_attempts),
                )
                fresh_recovery = [
                    c
                    for c in recovery_candidates
                    if c.id and c.id not in tried_ids and c.id not in cooldown_ids
                ]
                if fresh_recovery:
                    logger.info(
                        "Autoplay retrying %d recovery candidate(s) in chat=%s after %d failure(s) (cooldown_excluded=%d)",
                        len(fresh_recovery),
                        chat_id,
                        len(candidates or ()),
                        len(cooldown_ids),
                    )
                    if not await _ensure_msg():
                        return False
                    chosen = await _try_resolve_batch(fresh_recovery)

            if not chosen:
                if not candidates:
                    logger.info(
                        "Autoplay skipped in chat=%s: search_related found no candidate for %r (%s)",
                        chat_id,
                        last_media.title,
                        last_media.id,
                    )
                    if msg:
                        await utils.safe_edit_message(msg, "✨ Autoplay couldn't find a related track.")
                    return False
                logger.warning(
                    "Autoplay failed in chat=%s: exhausted candidates (%d primary, budget_left=%d)",
                    chat_id,
                    len(candidates),
                    remaining_attempts,
                )
                if msg:
                    await utils.safe_edit_message(msg, "✨ Autoplay couldn't load a track.")
                return False

        logger.info(
            "Autoplay candidate resolved chat=%s id=%s title=%r (from %r)",
            chat_id,
            chosen.id,
            chosen.title,
            last_media.title,
        )
        chosen.user = "✨ Autoplay"
        chosen.message_id = msg.id
        self._consecutive_autoplay[chat_id] += 1
        queue.add(chat_id, chosen)

        await self.play_media(chat_id, msg, chosen)
        logger.info("Autoplay play dispatched chat=%s id=%s", chat_id, chosen.id)
        return True

    async def play_next(
        self,
        chat_id: int,
        allow_autoplay: bool = True,
        _fallback_depth: int = 0,
        bypass_loop: bool = False,
    ) -> None:
        t_tr = time.perf_counter()
        expected_gen = self.bump_generation(chat_id)
        try:
            from violetmusic.plugins.misc import cancel_chat_prefetch
            cancel_chat_prefetch(chat_id)
        except Exception:
            pass

        if loop := await db.get_loop(chat_id):
            if bypass_loop:
                await db.set_loop(chat_id, 0)
            else:
                await db.set_loop(chat_id, loop - 1)
                return await self.replay(chat_id)

        finished = queue.get_current(chat_id)
        media = queue.get_next(chat_id)
        self._release_playback_file(chat_id)
        if finished:
            self.cleanup_file(finished.file_path)

        if not media:
            autoplay_on = await db.get_autoplay(chat_id)
            max_consec = getattr(config, "AUTOPLAY_MAX_CONSECUTIVE", 15)
            logger.info(
                "Autoplay check chat=%s allow=%s enabled=%s consec=%d/%d finished_id=%s",
                chat_id,
                allow_autoplay,
                autoplay_on,
                self._consecutive_autoplay[chat_id],
                max_consec,
                getattr(finished, "id", None),
            )
            if (
                allow_autoplay
                and finished
                and finished.id
                and finished.title
                and autoplay_on
                and self._consecutive_autoplay[chat_id] < max_consec
            ):
                try:
                    if await self._try_autoplay(chat_id, finished):
                        record_metric("transition_ms", (time.perf_counter() - t_tr) * 1000.0)
                        return
                except Exception as ex:
                    logger.warning("Autoplay failed in chat=%s: %s", chat_id, sanitize_error(ex))
            elif autoplay_on:
                logger.info(
                    "Autoplay not triggered in chat=%s (allow=%s finished=%s id=%s consec=%d/%d)",
                    chat_id,
                    allow_autoplay,
                    bool(finished),
                    getattr(finished, "id", None),
                    self._consecutive_autoplay[chat_id],
                    max_consec,
                )
            self._skip_votes.pop(chat_id, None)
            await db.remove_call(chat_id)
            await db.set_loop(chat_id, 0)
            self.schedule_idle_leave(chat_id, delay=45)
            return

        try:
            if media.message_id:
                await app.delete_messages(
                    chat_id=chat_id,
                    message_ids=media.message_id,
                    revoke=True,
                )
                media.message_id = 0
        except Exception:
            pass

        _lang = await lang.get_lang(chat_id)
        msg = await app.send_message(chat_id=chat_id, text=_lang["play_next"])
        if not media.file_path:
            media.file_path = await self.resolve_playable_path(media)
            if self.get_generation(chat_id) != expected_gen:
                return
            if not media.file_path:
                await utils.safe_edit_message(
                    msg, _lang["error_no_file"].format(config.SUPPORT_CHAT)
                )
                if _fallback_depth < 2:
                    return await self.play_next(
                        chat_id,
                        allow_autoplay=allow_autoplay,
                        _fallback_depth=_fallback_depth + 1,
                    )
                return await self.stop(chat_id)

        media.message_id = msg.id
        await self.play_media(chat_id, msg, media)
        record_metric("transition_ms", (time.perf_counter() - t_tr) * 1000.0)


    async def ping(self) -> float:
        pings = [client.ping for client in self.clients]
        return round(sum(pings) / len(pings), 2)


    async def decorators(self, client: PyTgCalls) -> None:
        @client.on_update()
        async def update_handler(_, update: types.Update) -> None:
            if isinstance(update, types.StreamEnded):
                started_at = self._stream_started_at.pop(update.chat_id, None)
                expected_sec = self._stream_expected_sec.pop(update.chat_id, 0)
                elapsed_sec = (
                    max(0.0, time.monotonic() - started_at)
                    if started_at is not None
                    else None
                )
                if (
                    elapsed_sec is not None
                    and expected_sec >= 30
                    and elapsed_sec < (expected_sec - 10)
                ):
                    logger.warning(
                        "Premature StreamEnded chat=%s stream_type=%s elapsed=%.1fs expected=%ss",
                        update.chat_id,
                        getattr(update, "stream_type", None),
                        elapsed_sec,
                        expected_sec,
                    )
                else:
                    logger.info(
                        "StreamEnded received chat=%s stream_type=%s elapsed=%s",
                        update.chat_id,
                        getattr(update, "stream_type", None),
                        f"{elapsed_sec:.1f}s" if elapsed_sec is not None else "n/a",
                    )
                if update.stream_type in (
                    types.StreamEnded.Type.AUDIO,
                    getattr(types.StreamEnded.Type, "VIDEO", types.StreamEnded.Type.AUDIO),
                ):
                    try:
                        async with utils.get_chat_lock(update.chat_id):
                            await self.play_next(update.chat_id)
                    except Exception as ex:
                        logger.warning(
                            "StreamEnded play_next error in chat=%s: %s",
                            update.chat_id,
                            sanitize_error(ex),
                        )
            elif isinstance(update, types.ChatUpdate):
                status_enum = getattr(types.ChatUpdate, "Status", None)
                kicked = getattr(status_enum, "KICKED", None)
                left_group = getattr(status_enum, "LEFT_GROUP", None)
                closed_vc = getattr(status_enum, "CLOSED_VOICE_CHAT", None)
                muted_status = getattr(status_enum, "MUTED", None)
                unmuted_status = getattr(status_enum, "UNMUTED", None)
                if update.status is not None and update.status in (kicked, left_group):
                    self._assistant_member_chats.discard(update.chat_id)
                if update.status is not None and update.status in (kicked, left_group, closed_vc):
                    logger.warning(
                        "ChatUpdate ended VC chat=%s status=%s",
                        update.chat_id,
                        update.status,
                    )
                    self._assistant_vc_connected.discard(update.chat_id)
                    async with utils.get_chat_lock(update.chat_id):
                        await self.stop(update.chat_id)
                elif muted_status is not None and update.status == muted_status:
                    self.handle_assistant_mute_state(update.chat_id, True)
                elif unmuted_status is not None and update.status == unmuted_status:
                    self.handle_assistant_mute_state(update.chat_id, False)
                else:
                    logger.warning(
                        "Unhandled ChatUpdate chat=%s status=%s",
                        update.chat_id,
                        getattr(update, "status", None),
                    )
            else:
                participant_cls = getattr(types, "UpdatedGroupCallParticipant", None)
                if participant_cls is not None and isinstance(update, participant_cls):
                    participant = getattr(update, "participant", None)
                    p_uid = getattr(participant, "user_id", None)
                    ub = await db.get_client(update.chat_id)
                    if ub and p_uid == getattr(ub, "id", None):
                        is_muted = bool(
                            getattr(participant, "muted", False)
                            or getattr(participant, "muted_by_admin", False)
                        )
                        self.handle_assistant_mute_state(update.chat_id, is_muted)
                else:
                    details = {
                        attr: getattr(update, attr)
                        for attr in ("status", "error", "reason", "state", "stream_type")
                        if hasattr(update, attr)
                    }
                    logger.warning(
                        "Unhandled PyTgCalls update type=%s chat=%s details=%s",
                        type(update).__name__,
                        getattr(update, "chat_id", None),
                        details,
                    )


    @staticmethod
    def inspect_pytgcalls_audio_quality() -> dict[str, str]:
        requested = str(getattr(config, "VC_AUDIO_QUALITY", "HIGH") or "HIGH").strip().upper()
        if requested == "MEDIUM":
            logger.warning(
                "VC_AUDIO_QUALITY=MEDIUM may downgrade VC audio to mono; HIGH is recommended."
            )
        resolved = getattr(types.AudioQuality, requested, None)
        if resolved is None:
            logger.warning(
                "Invalid VC_AUDIO_QUALITY=%s for PyTgCalls; falling back to HIGH.",
                requested,
            )
            requested = "HIGH"
            resolved = getattr(types.AudioQuality, "HIGH", None)
        details: dict[str, str] = {"requested": requested, "resolved": str(resolved)}
        raw_val = getattr(resolved, "value", resolved)
        sr = getattr(raw_val, "bitrate", None) or getattr(resolved, "sample_rate", None)
        ch = getattr(raw_val, "channels", None) or getattr(resolved, "channels", None)
        if isinstance(raw_val, tuple) and len(raw_val) >= 2:
            sr, ch = raw_val[0], raw_val[1]
        if sr is not None or ch is not None:
            details["sample_rate_or_bitrate"] = str(sr)
            details["channels"] = str(ch)
        try:
            import pytgcalls as _ptg

            details["pytgcalls_version"] = str(getattr(_ptg, "__version__", "unknown"))
        except Exception:
            details["pytgcalls_version"] = "unknown"
        logger.info(
            "PyTgCalls audio_quality baseline: pytgcalls=%s quality=%s details=%s",
            details["pytgcalls_version"],
            details["requested"],
            details["resolved"],
        )
        return details

    async def boot(self) -> None:
        self.inspect_pytgcalls_audio_quality()
        PyTgCallsSession.notice_displayed = True
        for ub in userbot.clients:
            client = PyTgCalls(ub, cache_duration=100)
            await client.start()
            self.clients.append(client)
            await self.decorators(client)
        logger.info("PyTgCalls client(s) started.")
