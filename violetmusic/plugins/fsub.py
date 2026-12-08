# Licensed under the MIT License.
# Violet Music


import re
import time
from urllib.parse import urlparse

from pyrogram import StopPropagation, enums, errors, filters, types

from violetmusic import app, config, db, lang, logger
from violetmusic.helpers import utils


def _parse_channel_target(channel: str) -> int | str:
    raw = (channel or "").strip()
    if raw.startswith("-") and raw[1:].isdigit():
        return int(raw)
    return raw.lstrip("@")


def _normalize_channel_input(arg: str) -> str | None:
    raw = (arg or "").strip()
    if not raw:
        return None
    if raw.startswith(("http://", "https://")):
        parsed = urlparse(raw)
        if parsed.netloc.lower() not in ("t.me", "telegram.me", "www.t.me"):
            return None
        path = parsed.path.strip("/").split("/")[0]
        if not path or path.startswith("+"):
            return None
        return path.lstrip("@")
    if raw.startswith("-") and raw[1:].isdigit():
        return raw
    cleaned = raw.lstrip("@")
    if re.fullmatch(r"[A-Za-z0-9_]{4,64}", cleaned):
        return cleaned
    return None


async def _resolve_channel_url(channel: str) -> str:
    target = _parse_channel_target(channel)
    if isinstance(target, str):
        return f"https://t.me/{target}"
    try:
        chat = await app.get_chat(target)
        if chat.username:
            return f"https://t.me/{chat.username}"
        if chat.invite_link:
            return chat.invite_link
        return await app.export_chat_invite_link(target)
    except Exception:
        return config.SUPPORT_CHANNEL or "https://t.me/heysticky"


_fsub_uncheckable_until: dict[str, float] = {}


async def _is_subscribed(channel: str, user_id: int) -> bool:
    target = _parse_channel_target(channel)
    key = str(target).lower()
    if time.monotonic() < _fsub_uncheckable_until.get(key, 0.0):
        return True
    try:
        member = await app.get_chat_member(target, user_id)
    except errors.UserNotParticipant:
        return False
    except (
        errors.ChatAdminRequired,
        errors.ChannelPrivate,
        errors.PeerIdInvalid,
        errors.UsernameNotOccupied,
        errors.UsernameInvalid,
    ) as ex:
        _fsub_uncheckable_until[key] = time.monotonic() + 600.0
        logger.warning("Force-join check failed for %s (cooling down 600s): %s", target, ex)
        return True
    except Exception as ex:
        logger.warning("Unexpected force-join error for %s: %s", target, ex)
        return True

    if member.status in (
        enums.ChatMemberStatus.MEMBER,
        enums.ChatMemberStatus.ADMINISTRATOR,
        enums.ChatMemberStatus.OWNER,
    ):
        return True
    if member.status == enums.ChatMemberStatus.RESTRICTED:
        return bool(getattr(member, "is_member", False))
    return False


def _build_fsub_markup(join_url: str) -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(
        [
            [types.InlineKeyboardButton(text=utils.to_sans("Join Channel"), url=join_url)],
            [types.InlineKeyboardButton(text=utils.to_sans("Verify"), callback_data="fsub_verify")],
        ]
    )


@app.on_message(~filters.bot & ~filters.service, group=-2)
async def _maintenance_guard(_, m: types.Message):
    if not await db.get_maintenance_mode():
        return
    if not m.from_user or m.from_user.is_bot:
        return
    if m.from_user.id == config.OWNER_ID or m.from_user.id in app.sudoers:
        return
    is_cmd = bool(m.text and m.text.startswith("/"))
    if m.chat.type == enums.ChatType.PRIVATE or is_cmd:
        await m.reply_text(
            "🛠 <b>Maintenance Mode</b>\n\n"
            f"{app.name} is currently under maintenance. Please try again shortly."
        )
        raise StopPropagation


@app.on_callback_query(group=-2)
async def _maintenance_callback_guard(_, query: types.CallbackQuery):
    if not await db.get_maintenance_mode():
        return
    if not query.from_user or query.from_user.is_bot:
        return
    if query.from_user.id == config.OWNER_ID or query.from_user.id in app.sudoers:
        return
    bot_name = getattr(app, "name", "Bot")
    await query.answer(
        f"{bot_name} is currently under maintenance. Please try again shortly.",
        show_alert=True,
    )
    raise StopPropagation


@app.on_message(filters.private & ~filters.bot & ~filters.service, group=-1)
async def _dm_force_join(_, m: types.Message):
    if not m.from_user or m.from_user.is_bot:
        return
    if m.from_user.id == config.OWNER_ID or m.from_user.id in app.sudoers:
        return

    enabled, channel = await db.get_fsub_config()
    if not enabled or not channel:
        return

    if await _is_subscribed(channel, m.from_user.id):
        return

    join_url = await _resolve_channel_url(channel)
    await m.reply_text(
        f"🔒 <b>Join Required</b>\n\n"
        f"Please join <a href='{join_url}'>our channel</a> to use {app.name} in DM, then tap <b>Verify</b>.",
        reply_markup=_build_fsub_markup(join_url),
    )
    raise StopPropagation


@app.on_callback_query(filters.regex(r"^fsub_verify$"))
async def _fsub_verify(_, query: types.CallbackQuery):
    if not query.from_user:
        return await utils.safe_answer_callback(query)

    enabled, channel = await db.get_fsub_config()
    if not enabled or not channel or await _is_subscribed(channel, query.from_user.id):
        await utils.safe_answer_callback(
            query, "✅ Verified! You can now use the bot.", show_alert=False
        )
        return await utils.safe_edit_message(
            query.message,
            "✅ <b>Verified!</b> Send <code>/start</code> to continue.",
        )

    await utils.safe_answer_callback(
        query,
        "❌ You haven't joined the channel yet. Join first, then tap Verify.",
        show_alert=True,
    )


@app.on_message(filters.command(["fsub", "forcejoin"]) & app.sudoers)
@lang.language()
async def _fsub_cmd(_, m: types.Message):
    if len(m.command) < 2:
        enabled, channel = await db.get_fsub_config()
        status = "Enabled" if enabled else "Disabled"
        url = await _resolve_channel_url(channel)
        return await m.reply_text(
            "🔒 <b>DM Force Join Settings</b>\n\n"
            f"• <b>Status:</b> <code>{status}</code>\n"
            f"• <b>Channel:</b> <a href='{url}'>{channel}</a>\n\n"
            "<b>Usage:</b>\n"
            "<code>/fsub on</code> | <code>/fsub off</code>\n"
            "<code>/fsub @username</code> | <code>/fsub https://t.me/username</code> | <code>/fsub -100id</code>"
        )

    arg = m.command[1].strip()
    lower = arg.lower()
    if lower in ("on", "enable", "true", "1"):
        _fsub_uncheckable_until.clear()
        await db.set_fsub_enabled(True)
        _, channel = await db.get_fsub_config()
        url = await _resolve_channel_url(channel)
        return await m.reply_text(
            f"✅ DM Force Join <b>enabled</b> for <a href='{url}'>{channel}</a>."
        )

    if lower in ("off", "disable", "false", "0"):
        await db.set_fsub_enabled(False)
        return await m.reply_text("❌ DM Force Join <b>disabled</b>.")

    normalized = _normalize_channel_input(arg)
    if not normalized:
        return await m.reply_text(
            "Invalid channel. Pass <code>@username</code>, <code>https://t.me/username</code>, or a <code>-100...</code> chat ID."
        )

    _fsub_uncheckable_until.clear()
    await db.set_fsub_channel(normalized)
    url = await _resolve_channel_url(normalized)
    await m.reply_text(
        f"✅ DM Force Join updated and <b>enabled</b> for <a href='{url}'>{normalized}</a>."
    )
