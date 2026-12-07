# Licensed under the MIT License.
# Violet Music


import asyncio
from collections import OrderedDict
from pyrogram import enums, filters, types

from violetmusic import anon, app, config, db, lang, queue, yt
from violetmusic.helpers import Track, utils
from violetmusic.plugins.misc import schedule_prefetch

_DISCOVER_CACHE: OrderedDict[tuple[int, int], list[Track]] = OrderedDict()
_DISCOVER_MAX = 128

_MOOD_LABELS = {
    "sad": "🌧 Sad / Emotional",
    "romantic": "💘 Romantic",
    "chill_lofi": "🌙 Chill / Lo-Fi",
    "party_upbeat": "⚡ Party / Upbeat",
    "neutral": "🎵 Balanced Mix",
}

_LANG_LABELS = {
    "hindi_indic": "Hindi / Bollywood / Indic",
    "english_other": "English / International",
    "arabic": "Arabic",
    "cyrillic": "Russian / Cyrillic",
    "cjk": "CJK",
}


@app.on_message(filters.command(["mystats", "vibe"]) & ~app.bl_users)
@lang.language()
async def _mystats(_, m: types.Message):
    stats = await db.get_user_stats(m.from_user.id)
    if stats["total_plays"] == 0:
        return await m.reply_text(
            f'<tg-emoji emoji-id="5420315771991497307">🎧</tg-emoji> <b>{m.from_user.first_name}\'s Vibe</b>\n\n'
            "<blockquote>No listening history recorded yet.\n"
            "Play a few songs with <code>/play</code> to build your streak &amp; taste profile!</blockquote>"
        )

    mood_label = _MOOD_LABELS.get(stats["top_mood"], stats["top_mood"])
    lang_label = _LANG_LABELS.get(stats["top_language"], stats["top_language"])
    streak = stats["streak"]
    streak_txt = f"{streak} day{'s' if streak != 1 else ''}"

    text = (
        f'<tg-emoji emoji-id="5420315771991497307">🎧</tg-emoji> <b>{m.from_user.first_name}\'s Listening Vibe</b>\n\n'
        "<blockquote>"
        f"🔥 <b>Daily Streak:</b> {streak_txt}\n"
        f"🎵 <b>Total Plays:</b> {stats['total_plays']}\n"
        f"🎭 <b>Top Mood:</b> {mood_label}\n"
        f"🌍 <b>Top Language:</b> {lang_label}\n"
        f"🎤 <b>Top Artist:</b> {stats['top_artist']}"
        "</blockquote>"
    )
    await m.reply_text(text)


@app.on_message(filters.command(["discover"]) & ~app.bl_users)
@lang.language()
async def _discover(_, m: types.Message):
    stats = await db.get_user_stats(m.from_user.id)
    sent = await m.reply_text("✨ Curating fresh tracks for your vibe...")

    recent = stats["recent"]
    exclude_ids = {r["video_id"] for r in recent if r.get("video_id")}
    exclude_titles = {
        yt.normalize_title(r["title"]) for r in recent if r.get("title")
    }

    seed_video_id = recent[0]["video_id"] if recent else ""
    seed_title = recent[0]["title"] if recent else f"{stats['top_mood'].replace('_', ' ')} songs"
    seed_channel = recent[0].get("channel_name", "") if recent else ""

    picks: list[Track] = []
    for i in range(5):
        cand = await yt.search_related(
            video_id=seed_video_id if i == 0 else (picks[-1].id if picks else ""),
            title=seed_title,
            channel_name=seed_channel,
            exclude_ids=exclude_ids,
            exclude_titles=exclude_titles,
        )
        if not cand:
            break
        picks.append(cand)
        exclude_ids.add(cand.id)
        norm = yt.normalize_title(cand.title or "")
        if norm:
            exclude_titles.add(norm)

    if not picks:
        return await utils.safe_edit_message(
            sent, "Couldn't find fresh recommendations right now. Try playing a song first!"
        )

    is_group = m.chat.type != enums.ChatType.PRIVATE
    _DISCOVER_CACHE[(m.chat.id, sent.id)] = picks
    if len(_DISCOVER_CACHE) > _DISCOVER_MAX:
        _DISCOVER_CACHE.popitem(last=False)

    mood_label = _MOOD_LABELS.get(stats["top_mood"], "Balanced Mix")
    lines = [
        f'<tg-emoji emoji-id="5368324170671202286">✨</tg-emoji> <b>Daily Mix — {mood_label}</b>\n'
    ]
    rows = []
    for idx, tr in enumerate(picks, start=1):
        lines.append(f"<b>{idx}.</b> {tr.title} (<code>{tr.duration}</code>)")
        if is_group:
            rows.append(
                [
                    types.InlineKeyboardButton(
                        text=utils.to_sans(f"▶ {idx}. {tr.title[:24]}"),
                        callback_data=f"disc {sent.id} {idx - 1}",
                    )
                ]
            )
        else:
            rows.append(
                [
                    types.InlineKeyboardButton(
                        text=utils.to_sans(f"🎵 {idx}. {tr.title[:24]}"),
                        url=tr.url,
                    )
                ]
            )
    rows.append([types.InlineKeyboardButton(text=utils.to_sans("✖️ Close"), callback_data="ui close")])

    text = lines[0] + "\n<blockquote>" + "\n".join(lines[1:]) + "</blockquote>"
    await utils.safe_edit_message(
        sent, text, reply_markup=types.InlineKeyboardMarkup(rows)
    )


@app.on_callback_query(filters.regex(r"^disc\b") & ~app.bl_users)
@lang.language()
async def _discover_cb(_, query: types.CallbackQuery):
    parts = query.data.split()
    if len(parts) < 3:
        return await utils.safe_answer_callback(query)

    msg_id, idx = int(parts[1]), int(parts[2])
    chat_id = query.message.chat.id
    picks = _DISCOVER_CACHE.get((chat_id, msg_id))
    if not picks or idx < 0 or idx >= len(picks):
        return await utils.safe_answer_callback(
            query, "This mix has expired. Run /discover again.", show_alert=True
        )

    track = picks[idx]
    track.user = query.from_user.mention
    await utils.safe_answer_callback(query, f"▶ Queuing {track.title[:24]}...")

    status_msg = await utils.safe_send(chat_id, f"▶ Loading <b>{track.title}</b>...")
    if not status_msg:
        return

    async with utils.get_chat_lock(chat_id):
        if len(queue.get_queue(chat_id)) >= config.QUEUE_LIMIT:
            return await utils.safe_edit_message(
                status_msg, query.lang["play_queue_full"].format(config.QUEUE_LIMIT)
            )

        is_active = await db.get_call(chat_id)
        pos = queue.add(chat_id, track)
        if pos != 0 or is_active:
            anon.invalidate_autoplay(chat_id)
            schedule_prefetch(chat_id, lookahead=2)
            return await utils.safe_edit_message(
                status_msg,
                query.lang["play_queued"].format(
                    pos, track.url, track.title, track.duration, query.from_user.mention
                ),
            )

        track.message_id = status_msg.id
        track.file_path, _ = await asyncio.gather(
            anon.resolve_playable_path(track),
            anon.prewarm_call(chat_id),
        )
        await anon.play_media(chat_id=chat_id, message=status_msg, media=track)
