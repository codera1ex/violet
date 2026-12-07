# Licensed under the MIT License.
# Violet Music


import asyncio
import os
import time
from collections import defaultdict, deque
from pathlib import Path

from ntgcalls import (ConnectionNotFound, TelegramServerError,
                      RTMPStreamingUnsupported, ConnectionError)
from pyrogram.errors import (ChatSendMediaForbidden, ChatSendPhotosForbidden,
                             MessageIdInvalid)
from pyrogram.types import InputMediaPhoto, Message
from pytgcalls import PyTgCalls, exceptions, types
from pytgcalls.pytgcalls_session import PyTgCallsSession

from violetmusic import (app, config, db, lang, logger,
                   queue, thumb, userbot, yt)
from violetmusic.helpers import Media, Track, buttons, utils


class TgCall(PyTgCalls):
    def __init__(self):
        self.clients = []
        self._history: dict[int, deque[str]] = defaultdict(lambda: deque(maxlen=30))
        self._title_history: dict[int, deque[str]] = defaultdict(lambda: deque(maxlen=30))
        self._consecutive_autoplay: dict[int, int] = defaultdict(int)
        self._staged_autoplay: dict[int, Track] = {}
        self._autoplay_prefetch_tasks: dict[int, asyncio.Task] = {}
        self._skip_votes: dict[int, set[int]] = defaultdict(set)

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

    def schedule_autoplay_prefetch(
        self, chat_id: int, current_media: Media | Track
    ) -> None:
        if not current_media or not current_media.id or not current_media.title:
            return
        if len(queue.get_queue(chat_id)) > 1:
            return
        if chat_id in self._staged_autoplay:
            return
        existing = self._autoplay_prefetch_tasks.get(chat_id)
        if existing is not None and not existing.done():
            return

        async def _prefetch_autoplay() -> None:
            try:
                if (
                    not await db.get_call(chat_id)
                    or not await db.get_autoplay(chat_id)
                    or len(queue.get_queue(chat_id)) > 1
                    or self._consecutive_autoplay[chat_id] >= config.AUTOPLAY_MAX_CONSECUTIVE
                ):
                    return
                candidate = await yt.search_related(
                    video_id=current_media.id or "",
                    title=current_media.title or "",
                    channel_name=getattr(current_media, "channel_name", None),
                    exclude_ids=set(self._history[chat_id]),
                    exclude_titles=set(self._title_history[chat_id]),
                    video=current_media.video,
                )
                if not candidate:
                    return
                if (
                    not await db.get_call(chat_id)
                    or not await db.get_autoplay(chat_id)
                    or len(queue.get_queue(chat_id)) > 1
                ):
                    return
                self._staged_autoplay[chat_id] = candidate
                if not candidate.video and candidate.id:
                    yt.schedule_background_cache(
                        candidate.id,
                        title=candidate.title or "",
                        artist=candidate.channel_name or "",
                    )
                logger.info(
                    "Autoplay pre-staged in chat=%s: %r (%s)",
                    chat_id,
                    candidate.title,
                    candidate.id,
                )
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                logger.debug("Autoplay prefetch error in %s: %s", chat_id, ex)

        task = asyncio.create_task(_prefetch_autoplay())
        self._autoplay_prefetch_tasks[chat_id] = task
        task.add_done_callback(
            lambda done_task, cid=chat_id: (
                self._autoplay_prefetch_tasks.pop(cid, None)
                if self._autoplay_prefetch_tasks.get(cid) is done_task
                else None
            )
        )

    async def add_skip_vote(self, chat_id: int, user_id: int) -> tuple[bool, int, int]:
        human_count = 1
        try:
            client = await db.get_assistant(chat_id)
            ub = await db.get_client(chat_id)
            participants = await client.get_participants(chat_id)
            ub_id = getattr(ub, "id", None)
            counted = sum(1 for p in participants if getattr(p, "user_id", None) != ub_id)
            if counted > 0:
                human_count = counted
        except Exception:
            human_count = 1

        required = max(1, (human_count // 2) + 1) if human_count > 1 else 1
        self._skip_votes[chat_id].add(user_id)
        current = len(self._skip_votes[chat_id])
        return current >= required, current, required

    async def stop(self, chat_id: int) -> None:
        client = await db.get_assistant(chat_id)
        queued_items = queue.get_queue(chat_id)
        queue.clear(chat_id)
        self.invalidate_autoplay(chat_id)
        self._consecutive_autoplay.pop(chat_id, None)
        self._skip_votes.pop(chat_id, None)
        await db.remove_call(chat_id)
        await db.set_loop(chat_id, 0)

        try:
            await client.leave_call(chat_id, close=False)
        except Exception:
            pass

        for item in queued_items:
            self.cleanup_file(item.file_path)

    async def stop_all(self) -> None:
        for chat_id in list(db.active_calls):
            try:
                async with utils.get_chat_lock(chat_id):
                    await self.stop(chat_id)
            except Exception:
                pass


    async def prewarm_call(self, chat_id: int) -> None:
        if chat_id in db.active_calls:
            return
        try:
            ub = await db.get_client(chat_id)
            if ub:
                await ub.resolve_peer(chat_id)
            await db.get_assistant(chat_id)
        except Exception:
            pass

    async def resolve_playable_path(self, media: Media | Track) -> str | None:
        t0 = time.perf_counter()
        if media.file_path:
            return media.file_path
        if not media.id:
            return None

        if not media.video:
            from violetmusic.helpers._media_cache import get_valid_cached_audio

            if cached := await get_valid_cached_audio(f"{media.id}:audio"):
                logger.info(
                    "resolve_playable_path cache_hit (%s) in %.0fms",
                    media.id,
                    (time.perf_counter() - t0) * 1000,
                )
                return cached
        elif cached := yt._find_cached_file(media.id, media.video):
            logger.info(
                "resolve_playable_path video_cache_hit (%s) in %.0fms",
                media.id,
                (time.perf_counter() - t0) * 1000,
            )
            return cached

        track_title = media.title or ""
        track_artist = getattr(media, "channel_name", "") or ""
        stream_url = await yt.get_stream_url(media.id, video=media.video)
        if stream_url:
            if not media.video:
                yt.schedule_background_cache(
                    media.id, title=track_title, artist=track_artist
                )
            logger.info(
                "resolve_playable_path stream_url (%s) in %.0fms",
                media.id,
                (time.perf_counter() - t0) * 1000,
            )
            return stream_url

        local_path = await yt.download(
            media.id, video=media.video, title=track_title, artist=track_artist
        )
        logger.info(
            "resolve_playable_path fallback_dl (%s) in %.0fms",
            media.id,
            (time.perf_counter() - t0) * 1000,
        )
        return local_path

    async def play_media(
        self,
        chat_id: int,
        message: Message,
        media: Media | Track,
        seek_time: int = 0,
    ) -> None:
        t0 = time.perf_counter()
        client = await db.get_assistant(chat_id)
        _lang = await lang.get_lang(chat_id)

        if not media.file_path:
            await utils.safe_edit_message(
                message, _lang["error_no_file"].format(config.SUPPORT_CHAT)
            )
            return await self.play_next(chat_id)

        thumb_task: asyncio.Task[str] | None = None
        if config.THUMB_GEN and not seek_time and isinstance(media, Track):
            thumb_task = asyncio.create_task(thumb.generate(media))

        def _build_stream(path: str) -> types.MediaStream:
            return types.MediaStream(
                media_path=path,
                audio_parameters=types.AudioQuality.HIGH,
                video_parameters=types.VideoQuality.HD_720p,
                audio_flags=types.MediaStream.Flags.REQUIRED,
                video_flags=(
                    types.MediaStream.Flags.AUTO_DETECT
                    if media.video
                    else types.MediaStream.Flags.IGNORE
                ),
                ffmpeg_parameters=f"-ss {seek_time}" if seek_time > 1 else None,
            )

        is_remote = media.file_path.startswith(("http://", "https://"))
        try:
            t_play = time.perf_counter()
            try:
                await client.play(
                    chat_id=chat_id,
                    stream=_build_stream(media.file_path),
                    config=types.GroupCallConfig(auto_start=False),
                )
            except (exceptions.NoActiveGroupCall, RTMPStreamingUnsupported):
                raise
            except Exception:
                if not is_remote or not media.id:
                    raise
                local_path = await yt.download(
                    media.id,
                    video=media.video,
                    title=media.title or "",
                    artist=getattr(media, "channel_name", "") or "",
                )
                if not local_path:
                    raise
                media.file_path = local_path
                await client.play(
                    chat_id=chat_id,
                    stream=_build_stream(local_path),
                    config=types.GroupCallConfig(auto_start=False),
                )
            play_ms = (time.perf_counter() - t_play) * 1000

            if not seek_time:
                media.time = 1
                self._skip_votes.pop(chat_id, None)
                if media.id and (
                    not self._history[chat_id] or self._history[chat_id][-1] != media.id
                ):
                    self._history[chat_id].append(media.id)
                if media.title:
                    norm_title = yt.normalize_title(media.title)
                    if norm_title and (
                        not self._title_history[chat_id]
                        or self._title_history[chat_id][-1] != norm_title
                    ):
                        self._title_history[chat_id].append(norm_title)
                if media.user != "✨ Autoplay":
                    self._consecutive_autoplay[chat_id] = 0
                await db.add_call(chat_id)
                self.invalidate_autoplay(chat_id)
                from violetmusic.plugins.misc import schedule_prefetch

                schedule_prefetch(chat_id, lookahead=2)
                if len(queue.get_queue(chat_id)) <= 1 and await db.get_autoplay(chat_id):
                    self.schedule_autoplay_prefetch(chat_id, media)
                logger.info(
                    "play_media chat=%s id=%s client_play=%.0fms total=%.0fms",
                    chat_id,
                    media.id,
                    play_ms,
                    (time.perf_counter() - t0) * 1000,
                )

                _thumb = (
                    (await thumb_task if thumb_task else config.DEFAULT_THUMB)
                    if config.THUMB_GEN
                    else None
                )
                text = _lang["play_media"].format(
                    media.url,
                    media.title,
                    media.duration,
                    media.user,
                )
                keyboard = buttons.controls(chat_id)
                try:
                    if _thumb:
                        await message.edit_media(
                            media=InputMediaPhoto(
                                media=_thumb,
                                caption=text,
                            ),
                            reply_markup=keyboard,
                        )
                    else:
                        await message.edit_text(text, reply_markup=keyboard)
                except (ChatSendMediaForbidden, ChatSendPhotosForbidden, MessageIdInvalid):
                    if _thumb:
                        sent = await app.send_photo(
                            chat_id=chat_id,
                            photo=_thumb,
                            caption=text,
                            reply_markup=keyboard,
                        )
                    else:
                        sent = await app.send_message(
                            chat_id=chat_id,
                            text=text,
                            reply_markup=keyboard,
                        )
                    media.message_id = sent.id
        except FileNotFoundError:
            if thumb_task and not thumb_task.done():
                thumb_task.cancel()
            await utils.safe_edit_message(
                message, _lang["error_no_file"].format(config.SUPPORT_CHAT)
            )
            await self.play_next(chat_id)
        except exceptions.NoActiveGroupCall:
            if thumb_task and not thumb_task.done():
                thumb_task.cancel()
            await self.stop(chat_id)
            await utils.safe_edit_message(message, _lang["error_no_call"])
        except exceptions.NoAudioSourceFound:
            if thumb_task and not thumb_task.done():
                thumb_task.cancel()
            await utils.safe_edit_message(message, _lang["error_no_audio"])
            await self.play_next(chat_id)
        except (ConnectionError, ConnectionNotFound, TelegramServerError):
            if thumb_task and not thumb_task.done():
                thumb_task.cancel()
            await self.stop(chat_id)
            await utils.safe_edit_message(message, _lang["error_tg_server"])
        except RTMPStreamingUnsupported:
            if thumb_task and not thumb_task.done():
                thumb_task.cancel()
            await self.stop(chat_id)
            await utils.safe_edit_message(message, _lang["error_rtmp"])
        except Exception as ex:
            if thumb_task and not thumb_task.done():
                thumb_task.cancel()
            logger.warning("Playback failed in %s: %s", chat_id, ex)
            await self.play_next(chat_id)


    async def replay(self, chat_id: int) -> None:
        if not await db.get_call(chat_id):
            return

        media = queue.get_current(chat_id)
        _lang = await lang.get_lang(chat_id)
        msg = await app.send_message(chat_id=chat_id, text=_lang["play_again"])
        media.message_id = msg.id
        await self.play_media(chat_id, msg, media)


    async def _has_human_listeners(self, chat_id: int) -> bool:
        try:
            client = await db.get_assistant(chat_id)
            ub = await db.get_client(chat_id)
            participants = await client.get_participants(chat_id)
            ub_id = getattr(ub, "id", None)
            return any(getattr(p, "user_id", None) != ub_id for p in participants)
        except Exception:
            return True

    async def _try_autoplay(self, chat_id: int, last_media: Media | Track) -> bool:
        if not await self._has_human_listeners(chat_id):
            return False

        staged = self._staged_autoplay.pop(chat_id, None)
        next_track: Track | None = None
        if staged and staged.id:
            norm_staged = yt.normalize_title(staged.title or "")
            if (
                staged.id not in self._history[chat_id]
                and (not norm_staged or norm_staged not in self._title_history[chat_id])
            ):
                next_track = staged

        if not next_track:
            next_track = await yt.search_related(
                video_id=last_media.id or "",
                title=last_media.title or "",
                channel_name=getattr(last_media, "channel_name", None),
                exclude_ids=set(self._history[chat_id]),
                exclude_titles=set(self._title_history[chat_id]),
                video=last_media.video,
            )
        if not next_track:
            return False

        logger.info(
            "Autoplay selected in chat=%s: %r (from %r)",
            chat_id,
            next_track.title,
            last_media.title,
        )
        next_track.user = "✨ Autoplay"
        self._consecutive_autoplay[chat_id] += 1
        queue.add(chat_id, next_track)

        msg = await utils.safe_send(chat_id, "✨ Autoplay: loading next track...")
        if not msg:
            queue.clear(chat_id)
            return False

        next_track.file_path = await self.resolve_playable_path(next_track)
        if not next_track.file_path:
            await utils.safe_edit_message(msg, "✨ Autoplay couldn't load a track.")
            queue.clear(chat_id)
            return False

        next_track.message_id = msg.id
        await self.play_media(chat_id, msg, next_track)
        return True

    async def play_next(self, chat_id: int, allow_autoplay: bool = True) -> None:
        if loop := await db.get_loop(chat_id):
            await db.set_loop(chat_id, loop - 1)
            return await self.replay(chat_id)

        finished = queue.get_current(chat_id)
        media = queue.get_next(chat_id)
        if finished:
            self.cleanup_file(finished.file_path)

        if not media:
            if (
                allow_autoplay
                and finished
                and finished.id
                and finished.title
                and await db.get_autoplay(chat_id)
                and self._consecutive_autoplay[chat_id] < config.AUTOPLAY_MAX_CONSECUTIVE
            ):
                try:
                    if await self._try_autoplay(chat_id, finished):
                        return
                except Exception as ex:
                    logger.debug("Autoplay failed in %s: %s", chat_id, ex)
            return await self.stop(chat_id)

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
            media.file_path = await yt.download(
                media.id,
                video=media.video,
                title=media.title or "",
                artist=getattr(media, "channel_name", "") or "",
            )
            if not media.file_path:
                try:
                    await msg.edit_text(
                        _lang["error_no_file"].format(config.SUPPORT_CHAT)
                    )
                except Exception:
                    pass
                return await self.play_next(chat_id)

        media.message_id = msg.id
        await self.play_media(chat_id, msg, media)


    async def ping(self) -> float:
        pings = [client.ping for client in self.clients]
        return round(sum(pings) / len(pings), 2)


    async def decorators(self, client: PyTgCalls) -> None:
        @client.on_update()
        async def update_handler(_, update: types.Update) -> None:
            if isinstance(update, types.StreamEnded):
                if update.stream_type == types.StreamEnded.Type.AUDIO:
                    async with utils.get_chat_lock(update.chat_id):
                        await self.play_next(update.chat_id)
            elif isinstance(update, types.ChatUpdate):
                if update.status in [
                    types.ChatUpdate.Status.KICKED,
                    types.ChatUpdate.Status.LEFT_GROUP,
                    types.ChatUpdate.Status.CLOSED_VOICE_CHAT,
                ]:
                    async with utils.get_chat_lock(update.chat_id):
                        await self.stop(update.chat_id)


    async def boot(self) -> None:
        PyTgCallsSession.notice_displayed = True
        for ub in userbot.clients:
            client = PyTgCalls(ub, cache_duration=100)
            await client.start()
            self.clients.append(client)
            await self.decorators(client)
        logger.info("PyTgCalls client(s) started.")
