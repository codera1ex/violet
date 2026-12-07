# Licensed under the MIT License.
# Violet Music


from pyrogram import filters, types

from violetmusic import anon, app, db, lang
from violetmusic.helpers import can_manage_vc, utils


@app.on_message(filters.command(["skip", "next"]) & filters.group & ~app.bl_users)
@lang.language()
@can_manage_vc
async def _skip(_, m: types.Message):
    async with utils.get_chat_lock(m.chat.id):
        if not await db.get_call(m.chat.id):
            return await m.reply_text(m.lang["not_playing"])

        await anon.play_next(m.chat.id)
        await m.reply_text(m.lang["play_skipped"].format(m.from_user.mention))
