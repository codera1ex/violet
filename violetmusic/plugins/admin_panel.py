# Licensed under the MIT License.
# Violet Music


import asyncio
import os
import signal
import time
from pathlib import Path

from pyrogram import errors, filters, types

from violetmusic import anon, app, boot, config, db, lang
from violetmusic.core.perf import get_perf_summary
from violetmusic.helpers import utils
from violetmusic.helpers._media_cache import CACHE_AUDIO_DIR, purge_expired_media_cache

try:
    import psutil
except ImportError:
    psutil = None


_bcast_sessions: dict[int, dict] = {}
_broadcast_active = False


def _is_sudo(user_id: int | None) -> bool:
    if not user_id:
        return False
    return user_id == config.OWNER_ID or user_id in app.sudoers


def _fmt_uptime(seconds: int) -> str:
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h {mins}m"
    if hours:
        return f"{hours}h {mins}m {secs}s"
    return f"{mins}m {secs}s"


def _collect_disk_db_stats_sync() -> dict:
    opus_count = 0
    cache_bytes = 0
    if CACHE_AUDIO_DIR.is_dir():
        for entry in CACHE_AUDIO_DIR.iterdir():
            if entry.is_file() and entry.suffix in (".m4a", ".opus"):
                opus_count += 1
                try:
                    cache_bytes += entry.stat().st_size
                except OSError:
                    pass

    db_path = Path(config.SQLITE_PATH)
    db_bytes = 0
    for suffix in ("", "-wal", "-shm"):
        p = Path(f"{db_path}{suffix}")
        if p.is_file():
            try:
                db_bytes += p.stat().st_size
            except OSError:
                pass

    cpu_pct = 0.0
    ram_pct = 0.0
    if psutil is not None:
        try:
            cpu_pct = psutil.cpu_percent(interval=0)
            ram_pct = psutil.virtual_memory().percent
        except Exception:
            pass

    return {
        "opus_count": opus_count,
        "cache_mb": cache_bytes / (1024 ** 2),
        "db_mb": db_bytes / (1024 ** 2),
        "cpu_pct": cpu_pct,
        "ram_pct": ram_pct,
    }


def _home_keyboard() -> types.InlineKeyboardMarkup:
    ikb = types.InlineKeyboardButton
    return types.InlineKeyboardMarkup(
        [
            [
                ikb(text=utils.to_sans("Stats"), callback_data="admin_stats"),
                ikb(text=utils.to_sans("Broadcast"), callback_data="admin_bcast"),
            ],
            [
                ikb(text=utils.to_sans("Active VCs"), callback_data="admin_vcs"),
                ikb(text=utils.to_sans("Force Join"), callback_data="admin_fsub"),
            ],
            [
                ikb(text=utils.to_sans("Cache & DB"), callback_data="admin_cache"),
                ikb(text=utils.to_sans("Maintenance"), callback_data="admin_maint"),
            ],
            [
                ikb(text=utils.to_sans("Sudoers"), callback_data="admin_sudo"),
                ikb(text=utils.to_sans("Restart"), callback_data="admin_restart"),
            ],
            [ikb(text=utils.to_sans("Close"), callback_data="admin_close")],
        ]
    )


def _back_keyboard() -> types.InlineKeyboardMarkup:
    ikb = types.InlineKeyboardButton
    return types.InlineKeyboardMarkup(
        [[ikb(text=utils.to_sans("Back"), callback_data="admin_home"), ikb(text=utils.to_sans("Close"), callback_data="admin_close")]]
    )


def _home_text() -> str:
    return (
        '<tg-emoji emoji-id="5258011929993026890">🎛</tg-emoji> <b>Violet Music — Admin Panel</b>\n\n'
        f"• <b>Active VCs:</b> {len(db.active_calls)}\n"
        f"• <b>Uptime:</b> <code>{_fmt_uptime(int(time.time() - boot))}</code>\n\n"
        "Select a section below:"
    )


def _bcast_menu(session: dict) -> tuple[str, types.InlineKeyboardMarkup]:
    ikb = types.InlineKeyboardButton
    target_labels = {
        "all": "All (Users + Groups)",
        "groups": "Groups Only",
        "users": "Users Only",
    }
    target = session.get("target", "all")
    mode = session.get("mode", "copy")
    pin = session.get("pin", False)

    text = (
        '<tg-emoji emoji-id="5368324170671202286">📣</tg-emoji> <b>Broadcast Center</b>\n\n'
        f"• <b>Target:</b> {target_labels[target]}\n"
        f"• <b>Mode:</b> {'Forward' if mode == 'forward' else 'Copy'}\n"
        f"• <b>Pin in Groups:</b> {'On' if pin else 'Off'}\n\n"
        "Configure options and tap <b>Compose Message</b>:"
    )
    markup = types.InlineKeyboardMarkup(
        [
            [
                ikb(text=utils.to_sans("Target: All"), callback_data="admin_bcast_target all"),
                ikb(text=utils.to_sans("Groups"), callback_data="admin_bcast_target groups"),
                ikb(text=utils.to_sans("Users"), callback_data="admin_bcast_target users"),
            ],
            [
                ikb(
                    text=utils.to_sans(f"Mode: {'Forward' if mode == 'forward' else 'Copy'}"),
                    callback_data="admin_bcast_mode",
                ),
                ikb(
                    text=utils.to_sans(f"Pin: {'On' if pin else 'Off'}"),
                    callback_data="admin_bcast_pin",
                ),
            ],
            [ikb(text=utils.to_sans("Compose Message"), callback_data="admin_bcast_compose")],
            [
                ikb(text=utils.to_sans("Back"), callback_data="admin_home"),
                ikb(text=utils.to_sans("Close"), callback_data="admin_close"),
            ],
        ]
    )
    return text, markup


async def _run_broadcast(
    status_msg: types.Message,
    source_msg: types.Message,
    target: str,
    mode: str,
    pin_groups: bool,
) -> None:
    global _broadcast_active
    _broadcast_active = True

    groups = list(await db.get_served_chats()) if target in ("all", "groups") else []
    users = list(await db.get_served_users()) if target in ("all", "users") else []
    group_set = set(groups)
    recipients = groups + [u for u in users if u not in group_set]

    delivered = 0
    failed = 0
    total = len(recipients)

    try:
        for idx, cid in enumerate(recipients, start=1):
            if not _broadcast_active:
                break
            try:
                if mode == "forward":
                    sent = await source_msg.forward(cid)
                else:
                    sent = await source_msg.copy(cid, reply_markup=source_msg.reply_markup)
                if pin_groups and cid in group_set and sent:
                    try:
                        await sent.pin(disable_notification=True)
                    except Exception:
                        pass
                delivered += 1
            except errors.FloodWait as fw:
                await asyncio.sleep(fw.value + 1)
                try:
                    if mode == "forward":
                        sent = await source_msg.forward(cid)
                    else:
                        sent = await source_msg.copy(cid, reply_markup=source_msg.reply_markup)
                    delivered += 1
                except Exception:
                    failed += 1
            except Exception:
                failed += 1

            if idx % 25 == 0:
                await utils.safe_edit_message(
                    status_msg,
                    "📣 <b>Broadcasting...</b>\n\n"
                    f"• <b>Progress:</b> {idx}/{total}\n"
                    f"• <b>Delivered:</b> {delivered}\n"
                    f"• <b>Failed:</b> {failed}",
                )
            await asyncio.sleep(0.05)
    finally:
        _broadcast_active = False

    await utils.safe_edit_message(
        status_msg,
        "✅ <b>Broadcast Complete</b>\n\n"
        f"• <b>Total Targets:</b> {total}\n"
        f"• <b>Delivered:</b> {delivered}\n"
        f"• <b>Failed:</b> {failed}",
    )


@app.on_message(filters.command(["admin", "panel"]) & ~app.bl_users)
async def _admin_cmd(_, m: types.Message):
    if not m.from_user or not _is_sudo(m.from_user.id):
        return await m.reply_text("❌ This command is restricted to sudo users.")
    await m.reply_text(_home_text(), reply_markup=_home_keyboard())


@app.on_message(filters.command(["perf"]) & app.sudoers)
async def _perf_cmd(_, m: types.Message):
    from violetmusic.helpers._media_cache import get_cache_disk_mb

    s = get_perf_summary()
    lp = s["loop"]
    tg_cached_count, cache_disk_mb = await asyncio.gather(
        db.get_tg_cache_count(),
        get_cache_disk_mb(),
    )
    text = (
        "⚡ <b>𝖵𝗂𝗈𝗅𝖾𝗍 𝖬𝗎𝗌𝗂𝖼 — 𝖯𝖾𝗋𝖿𝗈𝗋𝗆𝖺𝗇𝖼𝖾 𝖳𝖾𝗅𝖾𝗆𝖾𝗍𝗋𝗒</b>\n\n"
        f"🔍 <b>𝖲𝖾𝖺𝗋𝖼𝗁:</b> <code>p50={s['search_ms']['p50']}ms · p95={s['search_ms']['p95']}ms</code>\n"
        f"🌐 <b>𝖱𝖾𝗌𝗈𝗅𝗏𝖾:</b> <code>p50={s['resolve_ms']['p50']}ms · p95={s['resolve_ms']['p95']}ms</code>\n"
        f"⬇️ <b>𝖢𝗈𝗅𝖽 𝖤𝗑𝗍𝗋𝖺𝖼𝗍:</b> <code>p50={s['cold_extract_ms']['p50']}ms · p95={s['cold_extract_ms']['p95']}ms</code>\n"
        f"📞 <b>𝖵𝖢 𝖩𝗈𝗂𝗇:</b> <code>p50={s['vc_join_ms']['p50']}ms · p95={s['vc_join_ms']['p95']}ms</code>\n"
        f"🎧 <b>𝖯𝗅𝖺𝗒 𝖬𝖾𝖽𝗂𝖺:</b> <code>p50={s['play_media_ms']['p50']}ms · p95={s['play_media_ms']['p95']}ms</code>\n"
        f"🎵 <b>𝖢𝗆𝖽→𝖠𝗎𝖽𝗂𝗈:</b> <code>p50={s['cmd_to_audio_ms']['p50']}ms · p95={s['cmd_to_audio_ms']['p95']}ms</code>\n"
        f"⏭ <b>𝖳𝗋𝖺𝗇𝗌𝗂𝗍𝗂𝗈𝗇:</b> <code>p50={s['transition_ms']['p50']}ms · p95={s['transition_ms']['p95']}ms</code>\n\n"
        f"🔊 <b>𝖠𝖼𝗍𝗂𝗏𝖾 𝖵𝖢𝗌:</b> <code>{len(db.active_calls)}</code> · <b>𝖳𝖺𝗌𝗄𝗌:</b> <code>{s['tracked_tasks']}</code>\n"
        f"💓 <b>𝖫𝗈𝗈𝗉 𝖫𝖺𝗀:</b> <code>{lp['current_lag_ms']}ms</code> (𝗆𝖺𝗑 <code>{lp['max_lag_ms']}ms</code>, &gt;100ms: <code>{lp['lag_spikes_over_100ms']}</code>)\n"
        f"🎛 <b>𝖠𝖼𝗍𝗂𝗏𝖾 𝖥𝖥𝗆𝗉𝖾𝗀:</b> <code>{s['active_ffmpeg']}</code>\n"
        f"🗄 <b>𝖣𝗂𝗌𝗄 𝖢𝖺𝖼𝗁𝖾 𝖧𝗂𝗍 𝖱𝖺𝗍𝖾:</b> <code>{s['cache_hit_rate']}%</code> (<code>{s['cache_hits']}/{s['cache_hits'] + s['cache_misses']}</code>)\n"
        f"☁️ <b>𝖳𝖦 𝖢𝗅𝗈𝗎𝖽 𝖢𝖺𝖼𝗁𝖾𝖽:</b> <code>{tg_cached_count}</code> · <b>𝖧𝗂𝗍 𝖱𝖺𝗍𝖾:</b> <code>{s['tg_cache_hit_rate']}%</code> (<code>{s['tg_cache_hits']}/{s['tg_cache_hits'] + s['tg_cache_misses']}</code>)\n"
        f"📤 <b>𝖳𝖦 𝖴𝗉𝗅𝗈𝖺𝖽𝗌:</b> <code>ok={s['upload_success']} fail={s['upload_failure']} pending={s['pending_uploads']}</code> · <b>𝖨𝗇𝗏𝖺𝗅𝗂𝖽𝖺𝗍𝗂𝗈𝗇𝗌:</b> <code>{s['cache_invalidations']}</code>\n"
        f"💾 <b>𝖢𝖺𝖼𝗁𝖾 𝖣𝗂𝗌𝗄 𝖬𝖡:</b> <code>{cache_disk_mb:.2f} MB</code>"
    )
    await m.reply_text(text)


@app.on_message(filters.command(["broadcast", "gcast"]) & app.sudoers)
async def _broadcast_cmd(_, m: types.Message):
    if _broadcast_active:
        return await m.reply_text("⚠️ A broadcast is already running. Use /stop_gcast to stop it.")

    if not m.reply_to_message:
        _bcast_sessions[m.from_user.id] = {
            "target": "all",
            "mode": "copy",
            "pin": False,
            "state": "menu",
        }
        text, markup = _bcast_menu(_bcast_sessions[m.from_user.id])
        return await m.reply_text(text, reply_markup=markup)

    args = {a.lower() for a in m.command[1:]}
    if "-users" in args and "-groups" not in args:
        target = "users"
    elif "-groups" in args and "-users" not in args:
        target = "groups"
    else:
        target = "all"

    mode = "forward" if "-forward" in args else "copy"
    pin = "-pin" in args
    status_msg = await m.reply_text("📣 <b>Starting broadcast...</b>")
    await _run_broadcast(status_msg, m.reply_to_message, target, mode, pin)


@app.on_message(filters.command(["stop_gcast", "stop_broadcast"]) & app.sudoers)
async def _stop_gcast_cmd(_, m: types.Message):
    global _broadcast_active
    if not _broadcast_active:
        return await m.reply_text("No active broadcast is running.")
    _broadcast_active = False
    await m.reply_text("🛑 Broadcast stop signal sent.")


@app.on_message(~filters.bot & ~filters.service, group=1)
async def _bcast_compose_listener(_, m: types.Message):
    if not m.from_user or not _is_sudo(m.from_user.id):
        return
    session = _bcast_sessions.get(m.from_user.id)
    if not session or session.get("state") != "awaiting_message":
        return
    if m.text and m.text.startswith("/"):
        return

    session["state"] = "confirm"
    session["message"] = m
    target = session.get("target", "all")
    groups = await db.get_served_chats() if target in ("all", "groups") else []
    users = await db.get_served_users() if target in ("all", "users") else []
    total = len(set(groups) | set(users))

    ikb = types.InlineKeyboardButton
    markup = types.InlineKeyboardMarkup(
        [
            [
                ikb(text=utils.to_sans("Confirm & Send"), callback_data="admin_bcast_send"),
                ikb(text=utils.to_sans("Cancel"), callback_data="admin_bcast_cancel"),
            ]
        ]
    )
    await m.reply_text(
        "📣 <b>Confirm Broadcast</b>\n\n"
        f"• <b>Targets:</b> {total} ({target})\n"
        f"• <b>Mode:</b> {'Forward' if session.get('mode') == 'forward' else 'Copy'}\n"
        f"• <b>Pin in Groups:</b> {'On' if session.get('pin') else 'Off'}\n\n"
        "Tap <b>Confirm &amp; Send</b> to start.",
        reply_markup=markup,
    )


@app.on_callback_query(filters.regex(r"^admin_"))
async def _admin_callbacks(_, query: types.CallbackQuery):
    user_id = query.from_user.id if query.from_user else None
    if not _is_sudo(user_id):
        return await utils.safe_answer_callback(
            query, "❌ Access denied. Sudo privileges required.", show_alert=True
        )

    data = query.data.split()
    action = data[0]

    if action == "admin_close":
        _bcast_sessions.pop(user_id, None)
        await utils.safe_answer_callback(query, "Closed")
        try:
            await query.message.delete()
        except Exception:
            pass
        return

    if action == "admin_home":
        _bcast_sessions.pop(user_id, None)
        await utils.safe_answer_callback(query)
        return await utils.safe_edit_message(
            query.message, _home_text(), reply_markup=_home_keyboard()
        )

    if action == "admin_stats":
        await utils.safe_answer_callback(query)
        sys_info = await asyncio.to_thread(_collect_disk_db_stats_sync)
        chats = await db.get_served_chats()
        users = await db.get_served_users()
        text = (
            '<tg-emoji emoji-id="5420315771991497307">📊</tg-emoji> <b>Bot &amp; System Stats</b>\n\n'
            f"• <b>Served Groups:</b> {len(chats)}\n"
            f"• <b>Served DM Users:</b> {len(users)}\n"
            f"• <b>Active VCs:</b> {len(db.active_calls)}\n"
            f"• <b>Local Disk Cache:</b> {sys_info['opus_count']} tracks ({sys_info['cache_mb']:.2f} MB)\n"
            f"• <b>SQLite DB:</b> {sys_info['db_mb']:.2f} MB\n"
            f"• <b>Uptime:</b> <code>{_fmt_uptime(int(time.time() - boot))}</code>\n"
            f"• <b>CPU / RAM:</b> {sys_info['cpu_pct']:.1f}% / {sys_info['ram_pct']:.1f}%"
        )
        return await utils.safe_edit_message(
            query.message, text, reply_markup=_back_keyboard()
        )

    if action == "admin_bcast":
        await utils.safe_answer_callback(query)
        session = _bcast_sessions.setdefault(
            user_id, {"target": "all", "mode": "copy", "pin": False, "state": "menu"}
        )
        session["state"] = "menu"
        text, markup = _bcast_menu(session)
        return await utils.safe_edit_message(query.message, text, reply_markup=markup)

    if action == "admin_bcast_target" and len(data) >= 2:
        await utils.safe_answer_callback(query, f"Target: {data[1]}")
        session = _bcast_sessions.setdefault(
            user_id, {"target": "all", "mode": "copy", "pin": False, "state": "menu"}
        )
        session["target"] = data[1]
        text, markup = _bcast_menu(session)
        return await utils.safe_edit_message(query.message, text, reply_markup=markup)

    if action == "admin_bcast_mode":
        session = _bcast_sessions.setdefault(
            user_id, {"target": "all", "mode": "copy", "pin": False, "state": "menu"}
        )
        session["mode"] = "forward" if session.get("mode") == "copy" else "copy"
        await utils.safe_answer_callback(query, f"Mode: {session['mode']}")
        text, markup = _bcast_menu(session)
        return await utils.safe_edit_message(query.message, text, reply_markup=markup)

    if action == "admin_bcast_pin":
        session = _bcast_sessions.setdefault(
            user_id, {"target": "all", "mode": "copy", "pin": False, "state": "menu"}
        )
        session["pin"] = not session.get("pin", False)
        await utils.safe_answer_callback(query, f"Pin: {'On' if session['pin'] else 'Off'}")
        text, markup = _bcast_menu(session)
        return await utils.safe_edit_message(query.message, text, reply_markup=markup)

    if action == "admin_bcast_compose":
        await utils.safe_answer_callback(query)
        session = _bcast_sessions.setdefault(
            user_id, {"target": "all", "mode": "copy", "pin": False, "state": "menu"}
        )
        session["state"] = "awaiting_message"
        ikb = types.InlineKeyboardButton
        markup = types.InlineKeyboardMarkup(
            [[ikb(text=utils.to_sans("Cancel"), callback_data="admin_bcast_cancel")]]
        )
        return await utils.safe_edit_message(
            query.message,
            "✍️ <b>Compose Broadcast</b>\n\nSend the text or media message you want to broadcast now.",
            reply_markup=markup,
        )

    if action == "admin_bcast_cancel":
        _bcast_sessions.pop(user_id, None)
        await utils.safe_answer_callback(query, "Broadcast cancelled")
        return await utils.safe_edit_message(
            query.message, _home_text(), reply_markup=_home_keyboard()
        )

    if action == "admin_bcast_send":
        session = _bcast_sessions.pop(user_id, None)
        if not session or not session.get("message"):
            return await utils.safe_answer_callback(
                query, "Broadcast session expired.", show_alert=True
            )
        if _broadcast_active:
            return await utils.safe_answer_callback(
                query, "Another broadcast is already running.", show_alert=True
            )
        await utils.safe_answer_callback(query, "Starting broadcast...")
        await utils.safe_edit_message(query.message, "📣 <b>Starting broadcast...</b>")
        asyncio.create_task(
            _run_broadcast(
                query.message,
                session["message"],
                session.get("target", "all"),
                session.get("mode", "copy"),
                session.get("pin", False),
            )
        )
        return

    if action == "admin_vcs":
        await utils.safe_answer_callback(query)
        active_ids = list(db.active_calls)
        ikb = types.InlineKeyboardButton
        if not active_ids:
            return await utils.safe_edit_message(
                query.message,
                "📞 <b>Active Voice Chats</b>\n\nNo active voice chats right now.",
                reply_markup=_back_keyboard(),
            )
        lines = [f"📞 <b>Active Voice Chats ({len(active_ids)})</b>\n"]
        rows = []
        for idx, cid in enumerate(active_ids[:15], start=1):
            title = str(cid)
            try:
                chat_obj = await app.get_chat(cid)
                if chat_obj and chat_obj.title:
                    title = chat_obj.title[:28]
            except Exception:
                pass
            lines.append(f"<b>{idx}.</b> {title} (<code>{cid}</code>)")
            if len(active_ids) <= 5:
                rows.append(
                    [ikb(text=utils.to_sans(f"Stop {title[:18]}"), callback_data=f"admin_vc_stop {cid}")]
                )
        rows.append([ikb(text=utils.to_sans("Stop All VCs"), callback_data="admin_vc_stopall")])
        rows.append([ikb(text=utils.to_sans("Back"), callback_data="admin_home"), ikb(text=utils.to_sans("Close"), callback_data="admin_close")])
        return await utils.safe_edit_message(
            query.message, "\n".join(lines), reply_markup=types.InlineKeyboardMarkup(rows)
        )

    if action == "admin_vc_stop" and len(data) >= 2:
        cid = int(data[1])
        async with utils.get_chat_lock(cid):
            await anon.stop(cid)
        await utils.safe_answer_callback(query, f"Stopped VC {cid}")
        return await utils.safe_edit_message(
            query.message,
            f"🛑 Stopped VC <code>{cid}</code>.",
            reply_markup=_back_keyboard(),
        )

    if action == "admin_vc_stopall":
        await anon.stop_all()
        await utils.safe_answer_callback(query, "All VCs stopped")
        return await utils.safe_edit_message(
            query.message,
            "🛑 Stopped all active Voice Chats.",
            reply_markup=_back_keyboard(),
        )

    if action in ("admin_fsub", "admin_fsub_toggle"):
        if action == "admin_fsub_toggle":
            enabled, _ = await db.get_fsub_config()
            await db.set_fsub_enabled(not enabled)
            await utils.safe_answer_callback(
                query, f"Force Join {'Enabled' if not enabled else 'Disabled'}"
            )
        else:
            await utils.safe_answer_callback(query)
        enabled, channel = await db.get_fsub_config()
        url = f"https://t.me/{channel}" if not (channel.startswith("-") and channel[1:].isdigit()) else channel
        ikb = types.InlineKeyboardButton
        markup = types.InlineKeyboardMarkup(
            [
                [ikb(text=utils.to_sans("Toggle On/Off"), callback_data="admin_fsub_toggle")],
                [ikb(text=utils.to_sans("Back"), callback_data="admin_home"), ikb(text=utils.to_sans("Close"), callback_data="admin_close")],
            ]
        )
        return await utils.safe_edit_message(
            query.message,
            "🔒 <b>DM Force Join</b>\n\n"
            f"• <b>Status:</b> <code>{'Enabled' if enabled else 'Disabled'}</code>\n"
            f"• <b>Channel:</b> {url}\n\n"
            "Use <code>/fsub @channel</code> to change the target channel.",
            reply_markup=markup,
        )

    if action in ("admin_cache", "admin_cache_purge", "admin_cache_ckpt"):
        note = ""
        if action == "admin_cache_purge":
            purged = await purge_expired_media_cache()
            await utils.safe_answer_callback(query, f"Cleaned {purged} stale disk entry(s)")
            note = f"\n\n✅ Cleaned <b>{purged}</b> stale local disk item(s)."
        elif action == "admin_cache_ckpt":
            await db.wal_checkpoint()
            await utils.safe_answer_callback(query, "SQLite WAL checkpoint complete")
            note = "\n\n✅ SQLite WAL checkpoint complete."
        else:
            await utils.safe_answer_callback(query)

        sys_info = await asyncio.to_thread(_collect_disk_db_stats_sync)
        ikb = types.InlineKeyboardButton
        markup = types.InlineKeyboardMarkup(
            [
                [
                    ikb(text=utils.to_sans("Purge Stale Disk"), callback_data="admin_cache_purge"),
                    ikb(text=utils.to_sans("SQLite Checkpoint"), callback_data="admin_cache_ckpt"),
                ],
                [ikb(text=utils.to_sans("Back"), callback_data="admin_home"), ikb(text=utils.to_sans("Close"), callback_data="admin_close")],
            ]
        )
        return await utils.safe_edit_message(
            query.message,
            "🗄 <b>Cloud &amp; Disk Cache</b>\n\n"
            "• <b>Cloud Storage:</b> Permanent Telegram Cloud Cache\n"
            f"• <b>Local Disk Cache:</b> {sys_info['opus_count']} tracks ({sys_info['cache_mb']:.2f} MB)\n"
            f"• <b>SQLite DB:</b> {sys_info['db_mb']:.2f} MB (<code>WAL</code>){note}",
            reply_markup=markup,
        )

    if action in ("admin_maint", "admin_maint_toggle"):
        if action == "admin_maint_toggle":
            curr = await db.get_maintenance_mode()
            await db.set_maintenance_mode(not curr)
            await utils.safe_answer_callback(
                query, f"Maintenance {'Enabled' if not curr else 'Disabled'}"
            )
        else:
            await utils.safe_answer_callback(query)
        enabled = await db.get_maintenance_mode()
        ikb = types.InlineKeyboardButton
        btn_label = "Disable Maintenance" if enabled else "Enable Maintenance"
        markup = types.InlineKeyboardMarkup(
            [
                [ikb(text=utils.to_sans(btn_label), callback_data="admin_maint_toggle")],
                [ikb(text=utils.to_sans("Back"), callback_data="admin_home"), ikb(text=utils.to_sans("Close"), callback_data="admin_close")],
            ]
        )
        return await utils.safe_edit_message(
            query.message,
            "🛠 <b>Maintenance Mode</b>\n\n"
            f"• <b>Status:</b> <code>{'Enabled' if enabled else 'Disabled'}</code>\n\n"
            "When enabled, only OWNER_ID and sudoers can run bot commands.",
            reply_markup=markup,
        )

    if action == "admin_sudo":
        await utils.safe_answer_callback(query)
        sudo_ids = await db.get_sudoers()
        sudo_lines = "\n".join(f"• <code>{uid}</code>" for uid in sudo_ids) or "• None"
        return await utils.safe_edit_message(
            query.message,
            "🛡 <b>Sudoers</b>\n\n"
            f"• <b>Owner ID:</b> <code>{config.OWNER_ID}</code>\n"
            f"<b>Sudo Users:</b>\n{sudo_lines}\n\n"
            "Use <code>/addsudo &lt;id/reply&gt;</code> or <code>/delsudo &lt;id/reply&gt;</code>.",
            reply_markup=_back_keyboard(),
        )

    if action == "admin_restart":
        await utils.safe_answer_callback(query)
        ikb = types.InlineKeyboardButton
        markup = types.InlineKeyboardMarkup(
            [
                [
                    ikb(text=utils.to_sans("Confirm Restart"), callback_data="admin_restart_confirm"),
                    ikb(text=utils.to_sans("Back"), callback_data="admin_home"),
                ]
            ]
        )
        return await utils.safe_edit_message(
            query.message,
            "🔄 <b>Restart Bot?</b>\n\nThis will gracefully stop active calls and exit so systemd restarts the service.",
            reply_markup=markup,
        )

    if action == "admin_restart_confirm":
        await utils.safe_answer_callback(query, "Restarting...")
        await utils.safe_edit_message(query.message, "🔄 <b>Restarting Violet Music...</b>")
        os.kill(os.getpid(), signal.SIGTERM)
