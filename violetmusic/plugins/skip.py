# Licensed under the MIT License.
# Violet Music


from pyrogram import filters, types

from violetmusic import anon, app, db, lang
from violetmusic.helpers import utils


@app.on_message(filters.command(["skip", "next", "voteskip"]) & filters.group & ~app.bl_users)
@lang.language()
async def _skip(_, m: types.Message):
    chat_id = m.chat.id
    user_id = m.from_user.id
    is_privileged = (
        user_id in app.sudoers
        or await db.is_auth(chat_id, user_id)
        or user_id in await db.get_admins(chat_id)
    )

    async with utils.get_chat_lock(chat_id):
        if not await db.get_call(chat_id):
            return await m.reply_text(m.lang["not_playing"])

        if is_privileged and m.command[0] != "voteskip":
            await anon.play_next(chat_id)
            return await m.reply_text(m.lang["play_skipped"].format(m.from_user.mention))

        reached, current, required = await anon.add_skip_vote(chat_id, user_id)
        if reached:
            await anon.play_next(chat_id)
            return await m.reply_text(
                f"⏭ Vote skip passed (<b>{current}/{required}</b>)!\nSkipped by: {m.from_user.mention}"
            )
        await m.reply_text(
            f"🗳 Vote skip: <b>{current}/{required}</b> votes needed to skip."
        )
