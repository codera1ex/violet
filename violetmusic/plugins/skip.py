# Licensed under the MIT License.
# Violet Music


import html
from pyrogram import filters, types

from violetmusic import anon, app, db, lang, queue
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

        if m.command[0] != "voteskip":
            if is_privileged:
                await anon.play_next(chat_id, bypass_loop=True)
                return await m.reply_text(
                    m.lang["play_skipped"].format(m.from_user.mention)
                )

            markup = types.InlineKeyboardMarkup(
                [
                    [
                        types.InlineKeyboardButton(
                            text=utils.to_sans("🗳 Start Vote Skip"),
                            callback_data="voteskip_cast",
                        )
                    ]
                ]
            )
            return await m.reply_text(
                "⏭ 𝖠𝖽𝗆𝗂𝗇𝗌 𝖼𝖺𝗇 𝗌𝗄𝗂𝗉 𝗂𝗇𝗌𝗍𝖺𝗇𝗍𝗅𝗒 · 𝖭𝗈𝗇-𝖺𝖽𝗆𝗂𝗇𝗌 𝖼𝖺𝗇 𝗎𝗌𝖾 /voteskip 𝗈𝗋 𝗍𝖺𝗉 𝖻𝖾𝗅𝗈𝗐:",
                reply_markup=markup,
            )

        curr = queue.get_current(chat_id)
        track_key = f"{curr.id}:{curr.title}" if curr else "none"
        status, count, req = anon.cast_skip_vote(chat_id, user_id, track_key)
        name = html.escape(m.from_user.first_name or "Listener")
        mention = f'<a href="tg://user?id={user_id}">{name}</a>'

        if status == "already_voted":
            return await m.reply_text(
                f"🗳 𝖸𝗈𝗎 𝖺𝗅𝗋𝖾𝖺𝖽𝗒 𝗏𝗈𝗍𝖾𝖽 𝗍𝗈 𝗌𝗄𝗂𝗉! ({count}/{req})"
            )

        if status == "passed":
            anon.clear_skip_votes(chat_id)
            await anon.play_next(chat_id, bypass_loop=True)
            return await m.reply_text(
                f"⏭ 𝖵𝗈𝗍𝖾-𝗌𝗄𝗂𝗉𝗉𝖾𝖽 ({req}/{req}) · 𝖻𝗒 {mention}"
            )

        markup = types.InlineKeyboardMarkup(
            [
                [
                    types.InlineKeyboardButton(
                        text=utils.to_sans(f"🗳 Vote Skip ({count}/{req})"),
                        callback_data="voteskip_cast",
                    )
                ]
            ]
        )
        await m.reply_text(
            f"🗳 𝖵𝗈𝗍𝖾 𝖲𝗄𝗂𝗉 · {count}/{req} 𝗏𝗈𝗍𝖾𝗌 (𝖻𝗒 {mention})",
            reply_markup=markup,
        )
