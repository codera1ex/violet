from pyrogram import filters, types

from violetmusic import anon, app, db, lang, queue
from violetmusic.helpers import can_manage_vc, utils


@app.on_message(filters.command(["shuffle"]) & filters.group & ~app.bl_users)
@lang.language()
@can_manage_vc
async def _shuffle(_, m: types.Message):
    async with utils.get_chat_lock(m.chat.id):
        if not await db.get_call(m.chat.id):
            return await m.reply_text(m.lang["not_playing"])

        count = queue.shuffle(m.chat.id)
        if count < 2:
            return await m.reply_text("Not enough upcoming tracks in queue to shuffle.")

        await m.reply_text(
            f"🔀 𝖰𝗎𝖾𝗎𝖾 𝗌𝗁𝗎𝖿𝖿𝗅𝖾𝖽 ({count}) · 𝖻𝗒 {m.from_user.mention}"
        )


@app.on_message(filters.command(["clear"]) & filters.group & ~app.bl_users)
@lang.language()
@can_manage_vc
async def _clear_upcoming(_, m: types.Message):
    async with utils.get_chat_lock(m.chat.id):
        if not await db.get_call(m.chat.id):
            return await m.reply_text(m.lang["not_playing"])

        removed = queue.clear_upcoming(m.chat.id)
        if not removed:
            return await m.reply_text("No upcoming tracks in queue to clear.")

        from violetmusic.plugins.misc import cancel_chat_prefetch
        cancel_chat_prefetch(m.chat.id)
        anon.bump_generation(m.chat.id)

        for item in removed:
            anon.cleanup_file(item.file_path)

        await m.reply_text(
            f"🧹 𝖴𝗉𝖼𝗈𝗆𝗂𝗇𝗀 𝖼𝗅𝖾𝖺𝗋𝖾𝖽 ({len(removed)}) · 𝖻𝗒 {m.from_user.mention}"
        )


@app.on_message(filters.command(["jump"]) & filters.group & ~app.bl_users)
@lang.language()
@can_manage_vc
async def _jump(_, m: types.Message):
    if len(m.command) < 2:
        return await m.reply_text("<b>Usage:</b> /jump [queue position >= 2]")

    try:
        position = int(m.command[1])
    except ValueError:
        return await m.reply_text("<b>Usage:</b> /jump [queue position >= 2]")

    if position < 2:
        return await m.reply_text("Queue position must be 2 or greater.")

    async with utils.get_chat_lock(m.chat.id):
        if not await db.get_call(m.chat.id):
            return await m.reply_text(m.lang["not_playing"])

        target, skipped = queue.jump_to(m.chat.id, position)
        if not target:
            return await m.reply_text(
                f"Invalid queue position <code>{position}</code>."
            )

        for item in skipped:
            anon.cleanup_file(item.file_path)

        await anon.play_next(m.chat.id)
        await m.reply_text(
            f"⏭ 𝖩𝗎𝗆𝗉𝖾𝖽 𝗍𝗈 #{position} · 𝖻𝗒 {m.from_user.mention}"
        )
