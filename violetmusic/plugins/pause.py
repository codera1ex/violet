# Licensed under the MIT License.
# Violet Music


from pyrogram import filters, types

from violetmusic import anon, app, db, lang, queue
from violetmusic.helpers import buttons, can_manage_vc, utils


@app.on_message(filters.command(["pause"]) & filters.group & ~app.bl_users)
@lang.language()
@can_manage_vc
async def _pause(_, m: types.Message):
    async with utils.get_chat_lock(m.chat.id):
        if not await db.get_call(m.chat.id):
            return await m.reply_text(m.lang["not_playing"])

        if not await db.playing(m.chat.id):
            return await m.reply_text(m.lang["play_already_paused"])

        await anon.pause(m.chat.id)
        curr = queue.get_current(m.chat.id)
        await m.reply_text(
            text=m.lang["play_paused"].format(m.from_user.mention),
            reply_markup=buttons.controls(
                m.chat.id,
                autoplay=await db.get_autoplay(m.chat.id),
                vidid=curr.id if curr else None,
            ),
        )
