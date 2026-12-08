# Licensed under the MIT License.
# Violet Music


import os
import time
from pyrogram import filters, types

from violetmusic import anon, app, db, lang, queue, yt
from violetmusic.helpers import can_manage_vc, utils
from violetmusic.helpers._media_cache import get_valid_cached_audio


def _parse_seek_arg(arg: str) -> int | None:
    raw = arg.strip()
    if not raw:
        return None
    if raw[0] in ("+", "-") and raw[1:].isdigit():
        return int(raw)
    if raw.isdigit():
        return int(raw)
    if ":" in raw:
        try:
            return utils.to_seconds(raw)
        except Exception:
            return None
    return None


@app.on_message(filters.command(["replay"]) & filters.group & ~app.bl_users)
@lang.language()
@can_manage_vc
async def _replay(_, m: types.Message):
    async with utils.get_chat_lock(m.chat.id):
        if not await db.get_call(m.chat.id):
            return await m.reply_text(m.lang["not_playing"])

        media = queue.get_current(m.chat.id)
        if not media:
            return await m.reply_text(m.lang["not_playing"])

        media.user = m.from_user.mention
        await anon.replay(m.chat.id)
        await m.reply_text(m.lang["play_replayed"].format(m.from_user.mention))


@app.on_message(filters.command(["seek", "seekback"]) & filters.group & ~app.bl_users)
@lang.language()
@can_manage_vc
async def _seek(_, m: types.Message):
    if len(m.command) < 2:
        return await m.reply_text(m.lang["play_seek_usage"].format(m.command[0]))

    raw_arg = m.command[1].strip()
    parsed = _parse_seek_arg(raw_arg)
    if parsed is None:
        return await m.reply_text(m.lang["play_seek_usage"].format(m.command[0]))

    async with utils.get_chat_lock(m.chat.id):
        if not await db.get_call(m.chat.id):
            return await m.reply_text(m.lang["not_playing"])

        if not await db.playing(m.chat.id):
            return await m.reply_text(m.lang["play_already_paused"])

        media = queue.get_current(m.chat.id)
        if not media or not media.duration_sec:
            return await m.reply_text(m.lang["play_seek_no_dur"])

        if m.command[0] == "seekback":
            target = max(1, media.time - abs(parsed))
        elif raw_arg.startswith(("+", "-")):
            target = max(1, media.time + parsed)
        else:
            target = max(1, parsed)

        if target >= media.duration_sec - 2:
            return await m.reply_text(
                f"Seek position exceeds track duration (<code>{media.duration}</code>)."
            )

        sent = await m.reply_text(m.lang["play_seeking"])
        is_remote = bool(media.file_path and media.file_path.startswith(("http://", "https://")))
        if (is_remote or not media.file_path or not os.path.isfile(media.file_path)) and media.id:
            media.file_path = None
            resolved_path = await anon.resolve_playable_path(media)
            if resolved_path:
                media.file_path = resolved_path

        await anon.play_media(m.chat.id, sent, media, target)
        media.time = target
        pos_str = time.strftime("%M:%S", time.gmtime(target))
        await utils.safe_edit_message(
            sent,
            m.lang["play_seeked"].format(pos_str, m.from_user.mention),
        )
