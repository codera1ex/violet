# Licensed under the MIT License.
# Violet Music


import time

from pyrogram import filters, types

from violetmusic import app, db, lang
from violetmusic.helpers import admin_check, is_admin, utils


@app.on_message(filters.command(["auth", "unauth"]) & filters.group & ~app.bl_users)
@lang.language()
@admin_check
async def _auth(_, m: types.Message):
    user = await utils.extract_user(m)
    if not user:
        return await m.reply_text(m.lang["user_not_found"])

    if m.command[0] == "auth":
        if await is_admin(m.chat.id, user.id):
            return await m.reply_text(m.lang["auth_is_admin"])

        await db.add_auth(m.chat.id, user.id)
        await m.reply_text(m.lang["auth_added"].format(user.mention))
    else:
        await db.rm_auth(m.chat.id, user.id)
        await m.reply_text(m.lang["auth_removed"].format(user.mention))


@app.on_message(filters.command(["authlist"]) & filters.group & ~app.bl_users)
@lang.language()
@admin_check
async def _authlist(_, m: types.Message):
    auth = await db._get_auth(m.chat.id)
    if not auth:
        return await m.reply_text(m.lang["auth_empty"])

    auth_txt = m.lang["auth_list"].format(m.chat.title)
    for i, user in enumerate(auth, start=1):
        auth_txt += f"\n{i}. <a href=tg://user?id={user}>{user}</a>"
    await m.reply_text(auth_txt)


rel_hist = {}

@app.on_message(filters.command(["admincache", "reload"]) & filters.group & ~app.bl_users)
@lang.language()
async def _admincache(_, m: types.Message):
    if not m.from_user:
        return

    now = time.time()
    if len(rel_hist) > 512:
        expired = [uid for uid, exp in rel_hist.items() if exp <= now]
        for uid in expired:
            rel_hist.pop(uid, None)

    if m.from_user.id in rel_hist:
        if now < rel_hist[m.from_user.id]:
            return await m.reply_text(m.lang["admin_cache_wait"])

    rel_hist[m.from_user.id] = now + 600
    sent = await m.reply_text(m.lang["admin_cache_reloading"])
    await db.get_admins(m.chat.id, reload=True)
    await utils.safe_edit_message(
        sent, m.lang["admin_cache_reloaded"].format(m.from_user.mention)
    )
