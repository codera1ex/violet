# Licensed under the MIT License.
# Violet Music

import asyncio
import os
from pyrogram import enums, filters, types

from violetmusic import app, config, db, lang
from violetmusic.helpers import buttons, utils


HELP_TEXTS: dict[str, str] = {
    "main": (
        '<tg-emoji emoji-id="5258011929993026890">🎛</tg-emoji> <b>{name} — Commands</b>\n\n'
        "<blockquote>Select a category below to view commands.\n"
        "All menus update in place.</blockquote>"
    ),
    "playback": (
        '<tg-emoji emoji-id="5368324170671202286">🎵</tg-emoji> <b>Playback Controls</b>\n\n'
        "<blockquote>"
        "• <code>/play &lt;song/url&gt;</code> — Stream audio in VC\n"
        "• <code>/vplay &lt;song/url&gt;</code> — Stream video in VC\n"
        "• <code>/playforce</code> / <code>/vplayforce</code> — Play immediately\n"
        "• <code>/pause</code> | <code>/resume</code> | <code>/replay</code> — Control track\n"
        "• <code>/skip</code> | <code>/voteskip</code> | <code>/stop</code> — Skip or end\n"
        "• <code>/seek &lt;sec|+15|-15|1:15&gt;</code> — Seek position\n"
        "• <code>/loop &lt;0-10&gt;</code> — Loop current track"
        "</blockquote>"
    ),
    "queue": (
        '<tg-emoji emoji-id="5420315771991497307">📑</tg-emoji> <b>Queue, Favorites &amp; Vibe</b>\n\n'
        "<blockquote>"
        "• <code>/queue</code> | <code>/playing</code> — View active queue\n"
        "• <code>/shuffle</code> | <code>/clear</code> | <code>/jump &lt;pos&gt;</code> — Queue tools\n"
        "• <code>/like</code> | <code>/favorites</code> | <code>/playfavs</code> — Saved tracks\n"
        "• <code>/mystats</code> | <code>/dna</code> | <code>/streak</code> | <code>/vibes</code> | <code>/discover</code> — DNA &amp; mix\n"
        "• <code>/dedicate @user &lt;song&gt;</code> | <code>/top</code> | <code>/wrapped</code> — Social &amp; stats"
        "</blockquote>"
    ),
    "admin": (
        "🛡 <b>Group &amp; Admin Controls</b>\n\n"
        "<blockquote>"
        "• <code>/settings</code> | <code>/playmode</code> — Group settings\n"
        "• <code>/auth &lt;user&gt;</code> | <code>/unauth</code> — VC control access\n"
        "• <code>/authlist</code> — View authorized users\n"
        "• <code>/reload</code> — Refresh admin cache\n"
        "• <code>/lang</code> — Change group language"
        "</blockquote>"
    ),
    "audio": (
        '<tg-emoji emoji-id="5420315771991497307">🎧</tg-emoji> <b>Audio &amp; Queue Engine</b>\n\n'
        "<blockquote>"
        "• <b>Format:</b> Studio Audio — 48 kHz Stereo AAC ({bitrate})\n"
        "• <b>Mastering:</b> -14 LUFS · Adaptive EQ · Anti-Clip Limiter\n"
        "• <b>Cloud Cache:</b> Permanent Telegram Cloud Storage\n"
        "• <b>Playback:</b> Lag-Free VC · Lookahead=2 · Auto-Leave"
        "</blockquote>"
    ),
}


def build_start_caption(user_name: str, private: bool) -> str:
    if private:
        return (
            f'<tg-emoji emoji-id="5368324170671202286">🎵</tg-emoji> <b>{app.name}</b>\n\n'
            f"<blockquote>Hey {user_name}, stream <b>Studio Audio (48 kHz / {config.AUDIO_BITRATE} AAC)</b> "
            "in Telegram Voice Chats with <b>Permanent Cloud Cache</b> and smooth, lag-free playback.</blockquote>\n\n"
            "Tap a button below to add me to a group or browse commands."
        )
    return (
        f'<tg-emoji emoji-id="5368324170671202286">🎵</tg-emoji> <b>{app.name}</b>\n\n'
        "<blockquote>Ready to stream <b>Studio Audio</b> in this group's Voice Chat.\n"
        "Use <code>/play &lt;song or link&gt;</code> to get started.</blockquote>"
    )


def build_help_caption(tab: str = "main") -> str:
    template = HELP_TEXTS.get(tab, HELP_TEXTS["main"])
    return template.format(name=app.name, bitrate=config.AUDIO_BITRATE)


@app.on_message(filters.command(["help"]) & ~app.bl_users)
@lang.language()
async def _help(_, m: types.Message):
    await m.reply_text(
        text=build_help_caption("main"),
        reply_markup=buttons.help_markup(m.lang),
    )


@app.on_message(filters.command(["start"]))
@lang.language()
async def start(_, message: types.Message):
    if message.from_user.id in app.bl_users and message.from_user.id not in db.notified:
        return await message.reply_text(message.lang["bl_user_notify"])

    if len(message.command) > 1 and message.command[1] == "help":
        return await _help(_, message)

    if len(message.command) > 1 and message.command[1].startswith("aud_"):
        video_id = message.command[1][4:].strip()
        if video_id:
            tg_row = await db.get_tg_cached_audio(video_id)
            if tg_row and tg_row.get("tg_file_id"):
                try:
                    await message.reply_audio(audio=tg_row["tg_file_id"])
                    return
                except Exception:
                    pass
            if config.DOWNLOAD_BOT_USERNAME:
                return await message.reply_text(
                    f"Audio is not cached yet. Try @{config.DOWNLOAD_BOT_USERNAME} or play it in a group first."
                )
            return await message.reply_text("Audio is not cached yet.")

    private = message.chat.type == enums.ChatType.PRIVATE
    caption = build_start_caption(message.from_user.first_name, private)
    key = buttons.start_key(message.lang, private)
    banner = config.START_IMG_URL or (
        config.START_BANNER_PATH if os.path.isfile(config.START_BANNER_PATH) else None
    )

    if banner:
        try:
            await message.reply_photo(
                photo=banner,
                caption=caption,
                reply_markup=key,
            )
        except Exception:
            await message.reply_text(caption, reply_markup=key)
    else:
        await message.reply_text(caption, reply_markup=key)

    if private:
        if await db.is_user(message.from_user.id):
            return
        await utils.send_log(message)
        await db.add_user(message.from_user.id)
    else:
        if await db.is_chat(message.chat.id):
            return
        await utils.send_log(message, True)
        await db.add_chat(message.chat.id)


@app.on_message(filters.command(["playmode", "settings"]) & filters.group & ~app.bl_users)
@lang.language()
async def settings(_, message: types.Message):
    admin_only = await db.get_play_mode(message.chat.id)
    cmd_delete = await db.get_cmd_delete(message.chat.id)
    _language = await db.get_lang(message.chat.id)
    _autoplay = await db.get_autoplay(message.chat.id)
    await message.reply_text(
        text=message.lang["start_settings"].format(message.chat.title),
        reply_markup=buttons.settings_markup(
            message.lang,
            admin_only,
            cmd_delete,
            _language,
            message.chat.id,
            autoplay=_autoplay,
        ),
    )


@app.on_message(filters.new_chat_members, group=7)
@lang.language()
async def _new_member(_, message: types.Message):
    if message.chat.type != enums.ChatType.SUPERGROUP:
        return await message.chat.leave()

    await asyncio.sleep(3)
    for member in message.new_chat_members:
        if member.id == app.id:
            if await db.is_chat(message.chat.id):
                return
            await utils.send_log(message, True)
            await db.add_chat(message.chat.id)
