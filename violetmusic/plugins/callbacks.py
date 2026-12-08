# Licensed under the MIT License.
# Violet Music


import html
import re

from pyrogram import enums, errors, filters, types

from violetmusic import anon, app, db, lang, queue, tg, yt
from violetmusic.helpers import admin_check, buttons, can_manage_vc, utils
from violetmusic.plugins.start import build_help_caption, build_start_caption


@app.on_callback_query(filters.regex("cancel_dl") & ~app.bl_users)
@lang.language()
async def cancel_dl(_, query: types.CallbackQuery):
    await utils.safe_answer_callback(query)
    await tg.cancel(query)


@app.on_callback_query(filters.regex(r"^controls") & ~app.bl_users)
@lang.language()
async def _controls(_, query: types.CallbackQuery):
    args = query.data.split()
    action, chat_id = args[1], int(args[2])
    qaction = len(args) == 4
    user = query.from_user.mention
    user_id = query.from_user.id

    is_privileged = (
        user_id in app.sudoers
        or await db.is_auth(chat_id, user_id)
        or user_id in await db.get_admins(chat_id)
    )

    if action in ("pause", "resume", "stop", "autoplay", "replay", "force", "close") and not is_privileged:
        return await utils.safe_answer_callback(
            query, query.lang["user_no_perms"], show_alert=True
        )

    if action == "close":
        await utils.safe_answer_callback(query, "✖️ Closed")
        try:
            await query.message.delete()
        except Exception:
            pass
        return

    if not await db.get_call(chat_id):
        try:
            return await query.answer(query.lang["not_playing"], show_alert=True)
        except errors.QueryIdInvalid:
            try:
                await query.message.delete()
            except Exception:
                pass
            return
        except Exception:
            return

    if action == "status":
        return await utils.safe_answer_callback(query, "🎵 Active Voice Chat")

    if action == "like":
        media = queue.get_current(chat_id)
        if not media or not media.id:
            return await utils.safe_answer_callback(
                query, query.lang["not_playing"], show_alert=True
            )
        added = await db.toggle_favorite(
            user_id,
            {
                "video_id": media.id,
                "title": media.title or "Unknown",
                "duration": media.duration or "00:00",
                "duration_sec": media.duration_sec or 0,
                "channel_name": getattr(media, "channel_name", "") or "",
                "url": media.url or "",
                "thumbnail": getattr(media, "thumbnail", "") or "",
                "video": media.video,
            },
        )
        msg_txt = (
            f"❤️ Saved '{media.title[:30]}' to favorites!"
            if added
            else f"💔 Removed '{media.title[:30]}' from favorites."
        )
        return await utils.safe_answer_callback(query, msg_txt, show_alert=True)

    if action in ("skip", "voteskip") and (not is_privileged or action == "voteskip"):
        async with utils.get_chat_lock(chat_id):
            if not await db.get_call(chat_id):
                return await utils.safe_answer_callback(
                    query, "No active stream", show_alert=True
                )
            curr = queue.get_current(chat_id)
            track_key = f"{curr.id}:{curr.title}" if curr else "none"
            v_status, count, req = anon.cast_skip_vote(chat_id, user_id, track_key)
            if v_status == "already_voted":
                return await utils.safe_answer_callback(
                    query, "You already voted to skip!", show_alert=True
                )
            if v_status == "voted":
                await utils.safe_answer_callback(
                    query,
                    f"🗳 Vote Skip: {count}/{req} votes",
                    show_alert=False,
                )
                raw_text = (
                    query.message.caption.html
                    if query.message.caption
                    else (query.message.text.html if query.message.text else "")
                )
                mtext = re.sub(
                    r"\n\n(?:⏸|▶|🔁|⏭|⏹|✨|🗳).*$",
                    "",
                    raw_text,
                    flags=re.DOTALL,
                )
                curr_item = queue.get_current(chat_id)
                return await utils.safe_edit_message(
                    query.message,
                    f"{mtext}\n\n🗳 𝖵𝗈𝗍𝖾 𝖲𝗄𝗂𝗉 · {count}/{req} 𝗏𝗈𝗍𝖾𝗌 (𝖻𝗒 {user})",
                    reply_markup=buttons.controls(
                        chat_id,
                        status=f"Vote Skip: {count}/{req}",
                        autoplay=await db.get_autoplay(chat_id),
                        vidid=curr_item.id if curr_item else None,
                    ),
                )
            await utils.safe_answer_callback(
                query, f"⏭ Vote-skipped ({req}/{req})!"
            )
            anon.clear_skip_votes(chat_id)
            await anon.play_next(chat_id, bypass_loop=True)
            await utils.safe_send(
                chat_id,
                f"⏭ 𝖵𝗈𝗍𝖾-𝗌𝗄𝗂𝗉𝗉𝖾𝖽 ({req}/{req}) · 𝖻𝗒 {user}",
            )
            try:
                await query.message.delete()
            except Exception:
                pass
            return

    async with utils.get_chat_lock(chat_id):
        if not await db.get_call(chat_id):
            return await utils.safe_answer_callback(
                query, query.lang["not_playing"], show_alert=True
            )

        if not qaction and action in ("pause", "resume", "skip", "replay", "stop"):
            curr = queue.get_current(chat_id)
            if curr and curr.message_id and query.message.id != curr.message_id:
                return await utils.safe_answer_callback(
                    query, query.lang["play_expired"], show_alert=True
                )

        status = None
        reply = None

        if action == "pause":
            if not await db.playing(chat_id):
                return await utils.safe_answer_callback(
                    query, query.lang["play_already_paused"], show_alert=True
                )
            await anon.pause(chat_id)
            await utils.safe_answer_callback(query, "II Playback paused")
            if qaction:
                return await utils.safe_edit_reply_markup(
                    chat_id=query.message.chat.id,
                    message_id=query.message.id,
                    reply_markup=buttons.queue_markup(chat_id, query.lang["paused"], False),
                )
            status = query.lang["paused"]
            reply = query.lang["play_paused"].format(user)

        elif action == "resume":
            if await db.playing(chat_id):
                return await utils.safe_answer_callback(
                    query, query.lang["play_not_paused"], show_alert=True
                )
            await anon.resume(chat_id)
            await utils.safe_answer_callback(query, "▷ Playback resumed")
            if qaction:
                return await utils.safe_edit_reply_markup(
                    chat_id=query.message.chat.id,
                    message_id=query.message.id,
                    reply_markup=buttons.queue_markup(chat_id, query.lang["playing"], True),
                )
            reply = query.lang["play_resumed"].format(user)

        elif action == "skip":
            await utils.safe_answer_callback(query, "‣‣I Skipped to next track")
            await anon.play_next(chat_id, bypass_loop=True)
            status = query.lang["skipped"]
            reply = query.lang["play_skipped"].format(user)

        elif action == "autoplay":
            enabled = not await db.get_autoplay(chat_id)
            await db.set_autoplay(chat_id, enabled)
            if not enabled:
                anon.invalidate_autoplay(chat_id)
            state_label = "On" if enabled else "Off"
            await utils.safe_answer_callback(query, f"✨ Autoplay: {state_label}")
            status = f"✨ Autoplay: {state_label}"
            reply = (
                f"✨ 𝖠𝗎𝗍𝗈𝗉𝗅𝖺𝗒 𝖾𝗇𝖺𝖻𝗅𝖾𝖽 · 𝖻𝗒 {user}"
                if enabled
                else f"✨ 𝖠𝗎𝗍𝗈𝗉𝗅𝖺𝗒 𝖽𝗂𝗌𝖺𝖻𝗅𝖾𝖽 · 𝖻𝗒 {user}"
            )

        elif action == "force":
            pos, media = queue.check_item(chat_id, args[3])
            if not media or pos == -1:
                await utils.safe_answer_callback(
                    query, query.lang["play_expired"], show_alert=True
                )
                return await utils.safe_edit_message(
                    query.message, query.lang["play_expired"]
                )

            await utils.safe_answer_callback(query, "▶ Playing queued track now")
            curr = queue.get_current(chat_id)
            m_id = curr.message_id if curr else None
            anon.bump_generation(chat_id)
            queue.force_add(chat_id, media, remove=pos)
            try:
                del_ids = [mid for mid in (m_id, media.message_id) if mid]
                if del_ids:
                    await app.delete_messages(
                        chat_id=chat_id, message_ids=del_ids, revoke=True
                    )
                media.message_id = None
            except Exception:
                pass

            msg = await app.send_message(chat_id=chat_id, text=query.lang["play_next"])
            if not media.file_path:
                media.file_path = await anon.resolve_playable_path(media)
            if not media.file_path:
                return await utils.safe_edit_message(msg, query.lang["play_expired"])
            media.message_id = msg.id
            return await anon.play_media(chat_id, msg, media)

        elif action == "replay":
            media = queue.get_current(chat_id)
            if not media:
                return await utils.safe_answer_callback(
                    query, query.lang["not_playing"], show_alert=True
                )
            await utils.safe_answer_callback(query, "🔁 Replaying from 00:00")
            media.user = user
            await anon.replay(chat_id)
            status = query.lang["replayed"]
            reply = query.lang["play_replayed"].format(user)

        elif action == "stop":
            await utils.safe_answer_callback(query, "▢ Playback stopped")
            await anon.stop(chat_id)
            status = query.lang["stopped"]
            reply = query.lang["play_stopped"].format(user)

        else:
            await utils.safe_answer_callback(query)

        try:
            if action in ["skip", "replay", "stop"]:
                await utils.safe_send(chat_id, reply)
                await query.message.delete()
            elif reply is not None:
                raw_text = (
                    query.message.caption.html
                    if query.message.caption
                    else (query.message.text.html if query.message.text else "")
                )
                mtext = re.sub(
                    r"\n\n(?:⏸|▶|🔁|⏭|⏹|✨|🗳).*$",
                    "",
                    raw_text,
                    flags=re.DOTALL,
                )
                curr_item = queue.get_current(chat_id)
                keyboard = buttons.controls(
                    chat_id,
                    status=status if action != "resume" else None,
                    autoplay=await db.get_autoplay(chat_id),
                    vidid=curr_item.id if curr_item else None,
                )
                await utils.safe_edit_message(
                    query.message,
                    f"{mtext}\n\n{reply}",
                    reply_markup=keyboard,
                )
        except Exception:
            pass


@app.on_callback_query(filters.regex(r"^voteskip_cast$") & ~app.bl_users)
@lang.language()
async def _voteskip_cast(_, query: types.CallbackQuery):
    chat_id = query.message.chat.id
    user_id = query.from_user.id
    name = html.escape(query.from_user.first_name or "Listener")
    mention = f'<a href="tg://user?id={user_id}">{name}</a>'

    async with utils.get_chat_lock(chat_id):
        if not await db.get_call(chat_id):
            return await utils.safe_answer_callback(
                query, "No active stream", show_alert=True
            )
        curr = queue.get_current(chat_id)
        track_key = f"{curr.id}:{curr.title}" if curr else "none"
        v_status, count, req = anon.cast_skip_vote(chat_id, user_id, track_key)

        if v_status == "already_voted":
            return await utils.safe_answer_callback(
                query, "You already voted to skip!", show_alert=True
            )

        if v_status == "passed":
            await utils.safe_answer_callback(query, f"⏭ Vote-skipped ({req}/{req})!")
            anon.clear_skip_votes(chat_id)
            await anon.play_next(chat_id, bypass_loop=True)
            return await utils.safe_edit_message(
                query.message,
                f"⏭ 𝖵𝗈𝗍𝖾-𝗌𝗄𝗂𝗉𝗉𝖾𝖽 ({req}/{req}) · 𝖻𝗒 {mention}",
            )

        await utils.safe_answer_callback(query, f"🗳 Vote Skip ({count}/{req})")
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
        await utils.safe_edit_message(
            query.message,
            f"🗳 𝖵𝗈𝗍𝖾 𝖲𝗄𝗂𝗉 · {count}/{req} 𝗏𝗈𝗍𝖾𝗌 (𝖻𝗒 {mention})",
            reply_markup=markup,
        )


@app.on_callback_query(filters.regex(r"^ui\b") & ~app.bl_users)
@lang.language()
async def _ui_nav(_, query: types.CallbackQuery):
    parts = query.data.split()
    if len(parts) < 2:
        return await utils.safe_answer_callback(query)

    section = parts[1]
    chat = query.message.chat
    private = chat.type == enums.ChatType.PRIVATE

    if section == "settings":
        if private:
            return await utils.safe_answer_callback(query)
        admins = await db.get_admins(chat.id)
        if query.from_user.id not in admins and query.from_user.id not in app.sudoers:
            return await utils.safe_answer_callback(
                query, query.lang["user_no_perms"], show_alert=True
            )
        await utils.safe_answer_callback(query)
        admin_only = await db.get_play_mode(chat.id)
        cmd_delete = await db.get_cmd_delete(chat.id)
        _language = await db.get_lang(chat.id)
        _autoplay = await db.get_autoplay(chat.id)
        return await utils.safe_edit_message(
            query.message,
            query.lang["start_settings"].format(chat.title),
            reply_markup=buttons.settings_markup(
                query.lang,
                admin_only,
                cmd_delete,
                _language,
                chat.id,
                autoplay=_autoplay,
                from_start=True,
            ),
        )

    await utils.safe_answer_callback(query)

    if section == "close":
        try:
            await query.message.delete()
        except Exception:
            pass
        return

    if section == "home":
        caption = build_start_caption(query.from_user.first_name, private)
        return await utils.safe_edit_message(
            query.message,
            caption,
            reply_markup=buttons.start_key(query.lang, private),
        )

    if section == "help":
        tab = parts[2] if len(parts) > 2 else "main"
        from_start = "start" in parts[3:]
        if tab == "main":
            return await utils.safe_edit_message(
                query.message,
                build_help_caption("main"),
                reply_markup=buttons.help_markup(
                    query.lang, back=False, from_start=from_start
                ),
            )
        return await utils.safe_edit_message(
            query.message,
            build_help_caption(tab),
            reply_markup=buttons.help_markup(
                query.lang, back=True, from_start=from_start
            ),
        )


@app.on_callback_query(filters.regex(r"^help") & ~app.bl_users)
@lang.language()
async def _help(_, query: types.CallbackQuery):
    data = query.data.split()
    await utils.safe_answer_callback(query)

    if len(data) == 1 or data[1] == "back":
        return await utils.safe_edit_message(
            query.message,
            build_help_caption("main"),
            reply_markup=buttons.help_markup(query.lang),
        )
    if data[1] == "close":
        try:
            await query.message.delete()
        except Exception:
            pass
        return

    tab_map = {
        "play": "playback",
        "queue": "queue",
        "admins": "admin",
        "auth": "admin",
        "blist": "admin",
        "lang": "admin",
        "ping": "audio",
        "stats": "audio",
        "sudo": "admin",
    }
    tab = tab_map.get(data[1], "main")
    await utils.safe_edit_message(
        query.message,
        build_help_caption(tab),
        reply_markup=buttons.help_markup(query.lang, back=(tab != "main")),
    )


@app.on_callback_query(filters.regex(r"^settings") & ~app.bl_users)
@lang.language()
@admin_check
async def _settings_cb(_, query: types.CallbackQuery):
    cmd = query.data.split()
    if len(cmd) == 1:
        return await utils.safe_answer_callback(query)
    await utils.safe_answer_callback(query)

    chat_id = query.message.chat.id
    _admin = await db.get_play_mode(chat_id)
    _delete = await db.get_cmd_delete(chat_id)
    _language = await db.get_lang(chat_id)
    _autoplay = await db.get_autoplay(chat_id)

    if cmd[1] == "delete":
        _delete = not _delete
        await db.set_cmd_delete(chat_id, _delete)
    elif cmd[1] == "play":
        await db.set_play_mode(chat_id, _admin)
        _admin = not _admin
    elif cmd[1] == "autoplay":
        _autoplay = not _autoplay
        await db.set_autoplay(chat_id, _autoplay)
        if not _autoplay:
            anon.invalidate_autoplay(chat_id)
    await utils.safe_edit_reply_markup(
        chat_id=chat_id,
        message_id=query.message.id,
        reply_markup=buttons.settings_markup(
            query.lang,
            _admin,
            _delete,
            _language,
            chat_id,
            autoplay=_autoplay,
        ),
    )


@app.on_callback_query(filters.regex(r"^get_cached_aud:([A-Za-z0-9_-]{11})$") & ~app.bl_users)
async def _get_cached_audio_cb(_, query: types.CallbackQuery):
    video_id = query.matches[0].group(1)
    tg_row = await db.get_tg_cached_audio(video_id)
    if not tg_row or not tg_row.get("tg_file_id"):
        return await utils.safe_answer_callback(
            query, "Audio is not cached yet.", show_alert=True
        )

    try:
        await app.send_audio(
            chat_id=query.from_user.id,
            audio=tg_row["tg_file_id"],
        )
        return await utils.safe_answer_callback(
            query, "Sent cached audio to your DM!", show_alert=False
        )
    except Exception:
        bot_username = getattr(app, "username", "") or ""
        if bot_username:
            return await utils.safe_answer_callback(
                query,
                f"Start me in DM first: https://t.me/{bot_username}?start=aud_{video_id}",
                show_alert=True,
            )
        return await utils.safe_answer_callback(
            query,
            "Please start me in DM first to receive audio.",
            show_alert=True,
        )
