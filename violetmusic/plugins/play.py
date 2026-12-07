# Licensed under the MIT License.
# Violet Music


import asyncio
from pathlib import Path

from pyrogram import filters, types

from violetmusic import anon, app, config, db, lang, queue, tg, yt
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
    prewarm_task = (
        asyncio.create_task(anon.prewarm_call(m.chat.id))
        if not await db.get_call(m.chat.id)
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

    if await db.is_logger():
        await utils.play_log(m, sent.link, file.title, file.duration)

    if m.from_user and file.id:
        ctx = f"{file.title or ''} {getattr(file, 'channel_name', '') or ''}"
        asyncio.create_task(
            db.record_listen(
                user_id=m.from_user.id,
                chat_id=m.chat.id,
                video_id=file.id,
                title=file.title or "Unknown",
                channel_name=getattr(file, "channel_name", "") or "",
                mood=yt.detect_mood(ctx),
                language=yt.detect_language(ctx),
            )
        )

    file.user = mention
    async with utils.get_chat_lock(m.chat.id):
        if force:
            queue.force_add(m.chat.id, file)
        else:
            position = queue.add(m.chat.id, file)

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

                schedule_prefetch(m.chat.id, lookahead=2)
                return

        if not file.file_path:
            if prewarm_task is not None:
                file.file_path, _ = await asyncio.gather(
                    anon.resolve_playable_path(file),
                    prewarm_task,
                )
            elif not await db.get_call(m.chat.id):
                file.file_path, _ = await asyncio.gather(
                    anon.resolve_playable_path(file),
                    anon.prewarm_call(m.chat.id),
                )
            else:
                file.file_path = await anon.resolve_playable_path(file)

        await anon.play_media(chat_id=m.chat.id, message=sent, media=file)
        if not tracks:
            return
        added = playlist_to_queue(m.chat.id, tracks)
        await utils.safe_send(
            chat_id=m.chat.id,
            text=m.lang["playlist_queued"].format(len(tracks)) + added,
        )
        from violetmusic.plugins.misc import schedule_prefetch

        schedule_prefetch(m.chat.id, lookahead=2)
