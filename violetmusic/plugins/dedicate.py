# Licensed under the MIT License.
# Violet Music


import asyncio
import html
import random
from pyrogram import enums, errors, filters, types

from violetmusic import anon, app, config, db, lang, logger, queue, yt
from violetmusic.core.perf import PRIORITY_HIGH, spawn_tracked_task
from violetmusic.helpers import buttons, utils
from violetmusic.plugins.discover import record_and_announce_streak
from violetmusic.plugins.misc import schedule_prefetch

DEDICATION_TEMPLATES: tuple[str, ...] = (
    "💌 𝖣𝖾𝖽𝗂𝖼𝖺𝗍𝖾𝖽 𝗍𝗈 {receiver} · 𝖻𝗒 {sender} — {track}",
    "🎶 𝖠 𝗌𝗉𝖾𝖼𝗂𝖺𝗅 𝗍𝗋𝖺𝖼𝗄 𝖿𝗈𝗋 {receiver} 𝖿𝗋𝗈𝗆 {sender} · {track}",
    "✨ {sender} 𝗌𝖾𝗇𝗍 𝗍𝗁𝗂𝗌 𝗏𝗂𝖻𝖾 𝖿𝗈𝗋 {receiver} — {track}",
    "🌙 𝖫𝖺𝗍𝖾-𝗇𝗂𝗀𝗁𝗍 𝖽𝖾𝖽𝗂𝖼𝖺𝗍𝗂𝗈𝗇 𝗍𝗈 {receiver} · 𝖻𝗒 {sender} — {track}",
    "💫 𝖲𝗈𝗆𝖾 𝗆𝖾𝗅𝗈𝖽𝗂𝖾𝗌 𝗌𝖺𝗒 𝗂𝗍 𝖻𝖾𝗍𝗍𝖾𝗋 · {sender} ➝ {receiver} ({track})",
    "🥀 𝖣𝗂𝗅 𝗌𝖾 𝖽𝖾𝖽𝗂𝖼𝖺𝗍𝖾𝖽 𝗍𝗈 {receiver} · 𝖻𝗒 {sender} — {track}",
    "🎧 𝖯𝗅𝖺𝗒𝗂𝗇𝗀 𝖿𝗈𝗋 {receiver} · 𝖼𝗁𝗈𝗌𝖾𝗇 𝖻𝗒 {sender} — {track}",
    "💜 {sender} 𝗐𝖺𝗇𝗍𝗌 {receiver} 𝗍𝗈 𝗁𝖾𝖺𝗋 𝗍𝗁𝗂𝗌 · {track}",
    "🌸 𝖠 𝗐𝖺𝗋𝗆 𝖽𝖾𝖽𝗂𝖼𝖺𝗍𝗂𝗈𝗇 𝗍𝗈 {receiver} 𝖿𝗋𝗈𝗆 {sender} — {track}",
    "🔥 𝖲𝗉𝖾𝖼𝗂𝖺𝗅 𝗋𝖾𝗊𝗎𝖾𝗌𝗍 𝖿𝗈𝗋 {receiver} · 𝖻𝗒 {sender} — {track}",
    "🎵 𝖥𝗋𝗈𝗆 {sender} 𝗐𝗂𝗍𝗁 𝗀𝗈𝗈𝖽 𝗏𝗂𝖻𝖾𝗌 𝖿𝗈𝗋 {receiver} · {track}",
    "✨ 𝖳𝗁𝗂𝗌 𝗈𝗇𝖾'𝗌 𝖿𝗈𝗋 {receiver} · 𝗌𝖾𝗇𝗍 𝖻𝗒 {sender} — {track}",
    "🌙 𝖬𝗂𝖽𝗇𝗂𝗀𝗁𝗍 𝗆𝖾𝗅𝗈𝖽𝗒 𝖿𝗈𝗋 {receiver} · 𝖻𝗒 {sender} ({track})",
    "💞 𝖲𝗈𝗇𝗀 𝖽𝖾𝖽𝗂𝖼𝖺𝗍𝗂𝗈𝗇 · {sender} ➝ {receiver} — {track}",
    "🎼 𝖳𝗎𝗇𝖾𝖽 𝖿𝗋𝗈𝗆 {sender} 𝖿𝗈𝗋 {receiver} — {track}",
    "🌟 {sender} 𝖽𝖾𝖽𝗂𝖼𝖺𝗍𝖾𝖽 {track} 𝗍𝗈 {receiver}",
)


def _format_dedication(receiver: str, sender: str, track: str) -> str:
    template = random.choice(DEDICATION_TEMPLATES)
    try:
        return template.format(receiver=receiver, sender=sender, track=track)
    except Exception:
        return f"💌 𝖣𝖾𝖽𝗂𝖼𝖺𝗍𝖾𝖽 𝗍𝗈 {receiver} · 𝖻𝗒 {sender} — {track}"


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
        except errors.UserAlreadyParticipant:
            return True
        except Exception as join_err:
            logger.warning("Dedicate assistant join failed in chat=%s: %s", chat_id, join_err)
            await m.reply_text(
                m.lang.get("admin_required", "❌ Assistant could not join this chat.")
            )
            return False
    return True


async def _resolve_dedicate_target(
    m: types.Message,
) -> tuple[types.User | None, str, str | None]:
    # 1. Explicit text_mention entity takes priority
    if m.entities:
        for ent in m.entities:
            if ent.type == enums.MessageEntityType.TEXT_MENTION and ent.user:
                raw_text = m.text or ""
                mention_slice = raw_text[ent.offset : ent.offset + ent.length]
                body = raw_text.split(None, 1)[1] if len(raw_text.split(None, 1)) > 1 else ""
                query = body.replace(mention_slice, "", 1).strip()
                return ent.user, query, None

    # 2. Explicit @username or numeric user ID in first argument
    if len(m.command) >= 3:
        target_token = m.command[1].strip()
        if target_token.startswith("@") or target_token.isdigit():
            query = " ".join(m.command[2:]).strip()
            try:
                target = int(target_token) if target_token.isdigit() else target_token
                user = await app.get_users(target)
                if isinstance(user, list):
                    user = user[0] if user else None
                if not user:
                    return None, "", "💌 𝖴𝗌𝖾𝗋 𝗇𝗈𝗍 𝖿𝗈𝗎𝗇𝖽. 𝖢𝗁𝖾𝖼𝗄 𝗍𝗁𝖾 @𝗎𝗌𝖾𝗋𝗇𝖺𝗆𝖾."
                return user, query, None
            except (
                errors.UsernameNotOccupied,
                errors.UsernameInvalid,
                errors.PeerIdInvalid,
            ):
                return None, "", "💌 𝖴𝗌𝖾𝗋 𝗇𝗈𝗍 𝖿𝗈𝗎𝗇𝖽. 𝖢𝗁𝖾𝖼𝗄 𝗍𝗁𝖾 @𝗎𝗌𝖾𝗋𝗇𝖺𝗆𝖾."
            except Exception:
                return None, "", "💌 𝖢𝗈𝗎𝗅𝖽 𝗇𝗈𝗍 𝗋𝖾𝗌𝗈𝗅𝗏𝖾 𝗍𝗁𝖺𝗍 𝗎𝗌𝖾𝗋."

    # 3. Reply mode fallback
    if m.reply_to_message and m.reply_to_message.from_user:
        query = " ".join(m.command[1:]).strip()
        return m.reply_to_message.from_user, query, None

    return None, "", None


@app.on_message(filters.command(["dedicate"]) & filters.group & ~app.bl_users)
@lang.language()
async def _dedicate(_, m: types.Message):
    if not m.from_user:
        return await m.reply_text(m.lang["play_user_invalid"])

    if m.chat.type != enums.ChatType.SUPERGROUP:
        return await m.reply_text(m.lang["play_chat_invalid"])

    receiver, query, err_msg = await _resolve_dedicate_target(m)
    if err_msg:
        return await m.reply_text(err_msg)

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

    sent = await m.reply_text(m.lang["play_searching"])
    prewarm_task: asyncio.Task | None = None

    try:
        anon.cancel_idle_leave(m.chat.id)
        if not await _ensure_assistant_in_chat(m):
            return

        if not await db.get_call(m.chat.id):
            prewarm_task = spawn_tracked_task(
                anon.prewarm_call(m.chat.id), name=f"prewarm:{m.chat.id}"
            )

        url = query if yt.valid(query) else None
        file = await yt.search(url or query, sent.id, video=False)
        if not file:
            return await utils.safe_edit_message(
                sent, m.lang["play_not_found"].format(config.SUPPORT_CHAT)
            )

        if file.duration_sec > config.DURATION_LIMIT:
            return await utils.safe_edit_message(
                sent, m.lang["play_duration_limit"].format(config.DURATION_LIMIT // 60)
            )

        sender_name = html.escape(m.from_user.first_name or "Listener")
        recv_name = html.escape(receiver.first_name or "Listener")
        sender_mention = f'<a href="tg://user?id={m.from_user.id}">{sender_name}</a>'
        recv_mention = f'<a href="tg://user?id={receiver.id}">{recv_name}</a>'
        safe_title = html.escape(file.title or "Unknown")
        file.user = f"{sender_mention} → {recv_mention}"
        file.dedicated_to_id = receiver.id
        file.dedicated_to_name = receiver.first_name or "Listener"
        file.dedicated_by_id = m.from_user.id
        file.dedicated_by_name = m.from_user.first_name or "Listener"

        if file.id:
            spawn_tracked_task(
                record_and_announce_streak(
                    chat_id=m.chat.id,
                    user=m.from_user,
                    video_id=file.id,
                    title=file.title or "Unknown",
                    channel_name=getattr(file, "channel_name", "") or "",
                    is_group=True,
                ),
                name=f"streak:{m.chat.id}",
            )
        spawn_tracked_task(
            db.record_dedication(m.from_user.id, receiver.id),
            name=f"dedicate_db:{m.chat.id}",
        )

        async with utils.get_chat_lock(m.chat.id):
            position = queue.add(m.chat.id, file)
            if position != 0 or await db.get_call(m.chat.id):
                anon.invalidate_autoplay(m.chat.id)
                await utils.safe_edit_message(
                    sent,
                    m.lang["play_queued"].format(
                        position,
                        file.url,
                        safe_title,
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
                        anon.resolve_playable_path(file, priority=PRIORITY_HIGH),
                        prewarm_task,
                    )
                else:
                    file.file_path = await anon.resolve_playable_path(
                        file, priority=PRIORITY_HIGH
                    )
                await anon.play_media(chat_id=m.chat.id, message=sent, media=file)

        dedication_line = _format_dedication(recv_mention, sender_mention, safe_title)
        await m.reply_text(dedication_line)
    except Exception as exc:
        logger.exception("Dedicate command failed in chat=%s: %s", m.chat.id, exc)
        await utils.safe_edit_message(
            sent, "❌ 𝖢𝗈𝗎𝗅𝖽 𝗇𝗈𝗍 𝗌𝖾𝗇𝖽 𝖽𝖾𝖽𝗂𝖼𝖺𝗍𝗂𝗈𝗇. 𝖯𝗅𝖾𝖺𝗌𝖾 𝗍𝗋𝗒 𝖺𝗀𝖺𝗂𝗇."
        )
    finally:
        if prewarm_task is not None and not prewarm_task.done():
            prewarm_task.cancel()
