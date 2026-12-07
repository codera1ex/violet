# Licensed under the MIT License.
# Violet Music


from pyrogram import filters, types

from violetmusic import anon, app, db, lang
from violetmusic.helpers import can_manage_vc, utils


@app.on_message(filters.command(["end", "stop"]) & filters.group & ~app.bl_users)
@lang.language()
@can_manage_vc
async def _stop(_, m: types.Message):
    if len(m.command) > 1:
        return

    async with utils.get_chat_lock(m.chat.id):
        call = await db.get_call(m.chat.id)
        await anon.stop(m.chat.id)
        if not call:
            return await m.reply_text(m.lang["not_playing"])

        await m.reply_text(m.lang["play_stopped"].format(m.from_user.mention))
