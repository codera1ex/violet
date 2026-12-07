# Licensed under the MIT License.
# Violet Music


import asyncio
import time
from pathlib import Path

from pyrogram import filters, types

from violetmusic import anon, app, config, db, lang, queue, tg, yt
from violetmusic.core.perf import spawn_tracked_task
from violetmusic.helpers import buttons, utils
from violetmusic.helpers._play import checkUB


def playlist_to_queue(chat_id: int, tracks: list) -> str:
    text = "<blockquote expandable>"
    for track in tracks:
        pos = queue.add(chat_id, track)
        text += f"<b>{pos}.</b> {track.title}\n"
    text = text[:1948] + "</blockquote>"
    return text

@app.on_message(
    filters.command(["play", "playforce", "vplay", "vplayforce"])
    & filters.group
    & ~app.bl_users
)
@lang.language()
@checkUB
async def play_hndlr(
    _,
    m: types.Message,
    force: bool = False,
    m3u8: bool = False,
    video: bool = False,
    url: str = None,
) -> None:
    cmd_start_ts = time.perf_counter()
    anon.cancel_idle_leave(m.chat.id)
    prewarm_task = (
        spawn_tracked_task(anon.prewarm_call(m.chat.id), name=f"prewarm:{m.chat.id}")
        if m.chat.id not in anon._assistant_vc_connected and not await db.get_call(m.chat.id)
        else None
    )
    sent = await m.reply_text(m.lang["play_searching"])
    file = None
    mention = m.from_user.mention
    media = tg.get_media(m.reply_to_message) if m.reply_to_message else None
    tracks = []

    if media:
        setattr(sent, "lang", m.lang)
        file = await tg.download(m.reply_to_message, sent)

    elif m3u8:
        file = await tg.process_m3u8(url, sent.id, video)

    elif url:
        if "playlist" in url:
            await sent.edit_text(m.lang["playlist_fetch"])
            tracks = await yt.playlist(
                config.PLAYLIST_LIMIT, mention, url, video
            )

            if not tracks:
                return await sent.edit_text(m.lang["playlist_error"])

            file = tracks[0]
            tracks.remove(file)
            file.message_id = sent.id
        else:
            file = await yt.search(url, sent.id, video=video)

        if not file:
            return await sent.edit_text(
                m.lang["play_not_found"].format(config.SUPPORT_CHAT)
            )

    elif len(m.command) >= 2:
        query = " ".join(m.command[1:])
        file = await yt.search(query, sent.id, video=video)
        if not file:
            return await sent.edit_text(
                m.lang["play_not_found"].format(config.SUPPORT_CHAT)
            )

    if not file:
        return await sent.edit_text(m.lang["play_usage"])

    if file.duration_sec > config.DURATION_LIMIT:
        return await sent.edit_text(
            m.lang["play_duration_limit"].format(config.DURATION_LIMIT // 60)
        )

    file.user = mention
    resolve_task: asyncio.Task | None = None
    if file.id and not file.file_path and (force or not await db.get_call(m.chat.id)):
        resolve_task = spawn_tracked_task(
            anon.resolve_playable_path(file),
            name=f"resolve:{m.chat.id}",
        )

    if await db.is_logger():
        spawn_tracked_task(
            utils.play_log(m, sent.link, file.title, file.duration),
            name=f"play_log:{m.chat.id}",
        )

    should_play_now = False
    async with utils.get_chat_lock(m.chat.id):
        if force:
            anon.bump_generation(m.chat.id)
            queue.force_add(m.chat.id, file)
            should_play_now = True
            expected_gen = anon.get_generation(m.chat.id)
        else:
            position = queue.add(m.chat.id, file)
            expected_gen = anon.get_generation(m.chat.id)
            if position != 0 or await db.get_call(m.chat.id):
                anon.invalidate_autoplay(m.chat.id)
                await utils.safe_edit_message(
                    sent,
                    m.lang["play_queued"].format(
                        position,
                        file.url,
                        file.title,
                        file.duration,
                        m.from_user.mention,
                    ),
                    reply_markup=buttons.play_queued(
                        m.chat.id, file.id, m.lang["play_now"]
                    ),
                )
                if tracks:
                    added = playlist_to_queue(m.chat.id, tracks)
                    await utils.safe_send(
                        chat_id=m.chat.id,
                        text=m.lang["playlist_queued"].format(len(tracks)) + added,
                    )
                from violetmusic.plugins.misc import schedule_prefetch

                schedule_prefetch(m.chat.id, lookahead=1)
                if m.from_user and file.id:
                    from violetmusic.plugins.discover import record_and_announce_streak

                    spawn_tracked_task(
                        record_and_announce_streak(
                            chat_id=m.chat.id,
                            user=m.from_user,
                            video_id=file.id,
                            title=file.title or "Unknown",
                            channel_name=getattr(file, "channel_name", "") or "",
                            is_group=True,
                        ),
                        name=f"streak:{m.chat.id}",
                    )
                return
            should_play_now = True

    if should_play_now and not file.file_path:
        resolve_coro = resolve_task if resolve_task is not None else anon.resolve_playable_path(file)
        if prewarm_task is not None:
            file.file_path, _ = await asyncio.gather(
                resolve_coro,
                prewarm_task,
            )
        elif m.chat.id not in anon._assistant_vc_connected and not await db.get_call(m.chat.id):
            file.file_path, _ = await asyncio.gather(
                resolve_coro,
                anon.ensure_assistant_ready(m.chat.id),
            )
        else:
            file.file_path = await resolve_coro

    if anon.get_generation(m.chat.id) != expected_gen:
        return

    await anon.play_media(
        chat_id=m.chat.id,
        message=sent,
        media=file,
        cmd_start_ts=cmd_start_ts,
    )
    if m.from_user and file.id:
        from violetmusic.plugins.discover import record_and_announce_streak

        spawn_tracked_task(
            record_and_announce_streak(
                chat_id=m.chat.id,
                user=m.from_user,
                video_id=file.id,
                title=file.title or "Unknown",
                channel_name=getattr(file, "channel_name", "") or "",
                is_group=True,
            ),
            name=f"streak:{m.chat.id}",
        )
    if not tracks:
        return
    async with utils.get_chat_lock(m.chat.id):
        added = playlist_to_queue(m.chat.id, tracks)
    await utils.safe_send(
        chat_id=m.chat.id,
        text=m.lang["playlist_queued"].format(len(tracks)) + added,
    )
    from violetmusic.plugins.misc import schedule_prefetch

    schedule_prefetch(m.chat.id, lookahead=1)
