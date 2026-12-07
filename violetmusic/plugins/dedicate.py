# Licensed under the MIT License.
# Violet Music


import asyncio
import html
from pyrogram import enums, filters, types

from violetmusic import anon, app, config, db, lang, queue, yt
from violetmusic.helpers import buttons, utils
from violetmusic.plugins.discover import record_and_announce_streak
from violetmusic.plugins.misc import schedule_prefetch


async def _ensure_assistant_in_chat(m: types.Message) -> bool:
    chat_id = m.chat.id
    if chat_id in db.active_calls:
        return True
    client = await db.get_client(chat_id)
    try:
        member = await app.get_chat_member(chat_id, client.id)
        if member.status in (
            enums.ChatMemberStatus.BANNED,
            enums.ChatMemberStatus.RESTRICTED,
        ):
            try:
                await app.unban_chat_member(chat_id=chat_id, user_id=client.id)
            except Exception:
                await m.reply_text(
                    m.lang["play_banned"].format(
                        app.name,
                        client.id,
                        client.mention,
                        f"@{client.username}" if client.username else None,
                    )
                )
                return False
    except Exception:
        try:
            invite_link = m.chat.username or (await app.get_chat(chat_id)).invite_link
            if not invite_link:
                invite_link = await app.export_chat_invite_link(chat_id)
            await client.join_chat(invite_link)
            await client.resolve_peer(chat_id)
        except Exception:
            pass
    return True


async def _resolve_dedicate_target(
    m: types.Message,
) -> tuple[types.User | None, str]:
    if m.reply_to_message and m.reply_to_message.from_user:
        query = " ".join(m.command[1:]).strip()
        return m.reply_to_message.from_user, query

    if len(m.command) < 3:
        return None, ""

    if m.entities:
        for ent in m.entities:
            if ent.type == enums.MessageEntityType.TEXT_MENTION and ent.user:
                raw_text = m.text or ""
                mention_slice = raw_text[ent.offset : ent.offset + ent.length]
                body = raw_text.split(None, 1)[1] if len(raw_text.split(None, 1)) > 1 else ""
                query = body.replace(mention_slice, "", 1).strip()
                return ent.user, query

    target_token = m.command[1].strip()
    query = " ".join(m.command[2:]).strip()
    if not target_token.startswith("@") and not target_token.isdigit():
        return None, ""

    try:
        target = int(target_token) if target_token.isdigit() else target_token
        user = await app.get_users(target)
        if isinstance(user, list):
            user = user[0] if user else None
        return user, query
    except Exception:
        return None, ""


@app.on_message(filters.command(["dedicate"]) & filters.group & ~app.bl_users)
@lang.language()
async def _dedicate(_, m: types.Message):
    if not m.from_user:
        return await m.reply_text(m.lang["play_user_invalid"])

    if m.chat.type != enums.ChatType.SUPERGROUP:
        return await m.reply_text(m.lang["play_chat_invalid"])

    receiver, query = await _resolve_dedicate_target(m)
    if not receiver or not query:
        return await m.reply_text(
            "💌 𝖴𝗌𝖺𝗀𝖾: /dedicate @user <song> 𝗈𝗋 𝗋𝖾𝗉𝗅𝗒 𝗍𝗈 𝖺 𝗎𝗌𝖾𝗋"
        )

    if getattr(receiver, "is_bot", False):
        return await m.reply_text("💌 𝖢𝖺𝗇𝗇𝗈𝗍 𝖽𝖾𝖽𝗂𝖼𝖺𝗍𝖾 𝖺 𝗍𝗋𝖺𝖼𝗄 𝗍𝗈 𝖺 𝖻𝗈𝗍.")

    if receiver.id == m.from_user.id:
        return await m.reply_text("💌 𝖳𝖺𝗀 𝗌𝗈𝗆𝖾𝗈𝗇𝖾 𝖾𝗅𝗌𝖾 𝗍𝗈 𝖽𝖾𝖽𝗂𝖼𝖺𝗍𝖾 𝖺 𝗍𝗋𝖺𝖼𝗄!")

    if len(queue.get_queue(m.chat.id)) >= config.QUEUE_LIMIT:
        return await m.reply_text(m.lang["play_queue_full"].format(config.QUEUE_LIMIT))

    if not await _ensure_assistant_in_chat(m):
        return

    prewarm_task = (
        asyncio.create_task(anon.prewarm_call(m.chat.id))
        if not await db.get_call(m.chat.id)
        else None
    )
    sent = await m.reply_text(m.lang["play_searching"])
    url = query if yt.valid(query) else None
    file = await yt.search(url or query, sent.id, video=False)
    if not file:
        if prewarm_task and not prewarm_task.done():
            prewarm_task.cancel()
        return await utils.safe_edit_message(
            sent, m.lang["play_not_found"].format(config.SUPPORT_CHAT)
        )

    if file.duration_sec > config.DURATION_LIMIT:
        if prewarm_task and not prewarm_task.done():
            prewarm_task.cancel()
        return await utils.safe_edit_message(
            sent, m.lang["play_duration_limit"].format(config.DURATION_LIMIT // 60)
        )

    sender_name = html.escape(m.from_user.first_name or "Listener")
    recv_name = html.escape(receiver.first_name or "Listener")
    sender_mention = f'<a href="tg://user?id={m.from_user.id}">{sender_name}</a>'
    recv_mention = f'<a href="tg://user?id={receiver.id}">{recv_name}</a>'
    file.user = f"{sender_mention} → {recv_mention}"

    if file.id:
        asyncio.create_task(
            record_and_announce_streak(
                chat_id=m.chat.id,
                user=m.from_user,
                video_id=file.id,
                title=file.title or "Unknown",
                channel_name=getattr(file, "channel_name", "") or "",
                is_group=True,
            )
        )
    asyncio.create_task(db.record_dedication(m.from_user.id, receiver.id))

    async with utils.get_chat_lock(m.chat.id):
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
                    file.user,
                ),
                reply_markup=buttons.play_queued(
                    m.chat.id, file.id, m.lang["play_now"]
                ),
            )
            schedule_prefetch(m.chat.id, lookahead=1)
        else:
            if prewarm_task is not None:
                file.file_path, _ = await asyncio.gather(
                    anon.resolve_playable_path(file),
                    prewarm_task,
                )
            else:
                file.file_path = await anon.resolve_playable_path(file)
            await anon.play_media(chat_id=m.chat.id, message=sent, media=file)

    await utils.safe_send(
        m.chat.id,
        f"💌 𝖣𝖾𝖽𝗂𝖼𝖺𝗍𝖾𝖽 𝗍𝗈 {recv_mention} · 𝖻𝗒 {sender_mention} — {file.title}",
    )
