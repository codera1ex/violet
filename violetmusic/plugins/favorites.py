# Licensed under the MIT License.
# Violet Music


import asyncio
import re
from pyrogram import enums, filters, types

from violetmusic import anon, app, config, db, lang, queue
from violetmusic.helpers import Track, utils
from violetmusic.plugins.misc import schedule_prefetch

_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_YT_URL_RE = re.compile(
    r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/)|youtu\.be/|music\.youtube\.com/watch\?(?:.*&)?v=)([A-Za-z0-9_-]{11})"
)


def _extract_yt_id(row: dict) -> str | None:
    vid = (row.get("video_id") or "").strip()
    if _YT_ID_RE.match(vid):
        return vid
    url = (row.get("url") or "").strip()
    if m := _YT_URL_RE.search(url):
        return m.group(1)
    return None


def _fav_download_url(row: dict) -> str:
    yt_id = _extract_yt_id(row)
    bot_user = (config.DOWNLOAD_BOT_USERNAME or "MediaSaveoBot").lstrip("@")
    if yt_id and bot_user:
        return f"https://t.me/{bot_user}?start=aud_{yt_id}"
    return (row.get("url") or "").strip()


def _fav_to_track(row: dict, user_mention: str) -> Track:
    return Track(
        id=row["video_id"],
        channel_name=row.get("channel_name") or "",
        duration=row.get("duration") or "00:00",
        duration_sec=int(row.get("duration_sec") or 0),
        title=(row.get("title") or "Unknown")[:25],
        url=row.get("url") or f"https://www.youtube.com/watch?v={row['video_id']}",
        thumbnail=row.get("thumbnail") or "",
        user=user_mention,
        video=bool(row.get("video")),
    )


def _build_favs_ui(
    favs: list[dict], user_name: str, is_group: bool
) -> tuple[str, types.InlineKeyboardMarkup]:
    ikm = types.InlineKeyboardMarkup
    ikb = types.InlineKeyboardButton
    if not favs:
        return (
            f"❤️ <b>{user_name}'s Favorites</b>\n\n"
            "No saved tracks yet.\n"
            "Use <code>/like</code> or tap Favorite on the player card to save tracks.",
            ikm([[ikb(text=utils.to_sans("✖️ Close"), callback_data="ui close")]]),
        )

    lines = [f"❤️ <b>{user_name}'s Favorites</b> ({len(favs)})\n"]
    rows = []
    for idx, fav in enumerate(favs[:10], start=1):
        title = (fav.get("title") or "Unknown")[:26]
        dur = fav.get("duration") or "00:00"
        dl_url = _fav_download_url(fav)
        title_html = f"<a href='{dl_url}'>{title}</a>" if dl_url else title
        lines.append(f"<b>{idx}.</b> {title_html} (<code>{dur}</code>)")
        vid = fav["video_id"]
        if is_group:
            rows.append(
                [
                    ikb(text=utils.to_sans(f"▶ {idx}. {title[:20]}"), callback_data=f"fav play {vid}"),
                    ikb(text="🗑", callback_data=f"fav del {vid}"),
                ]
            )
        else:
            rows.append(
                [
                    ikb(text=utils.to_sans(f"{idx}. {title[:22]}"), url=dl_url or f"https://www.youtube.com/watch?v={vid}"),
                    ikb(text="🗑", callback_data=f"fav del {vid}"),
                ]
            )

    if is_group:
        rows.append([ikb(text=utils.to_sans("▶ Play All Favorites"), callback_data="fav playall")])
    rows.append([ikb(text=utils.to_sans("✖️ Close"), callback_data="ui close")])
    caption = "\n".join(lines)
    return caption, ikm(rows)


async def _enqueue_tracks(
    chat_id: int,
    tracks: list[Track],
    status_msg: types.Message,
) -> int:
    added_count = 0
    async with utils.get_chat_lock(chat_id):
        current_len = len(queue.get_queue(chat_id))
        room = max(0, config.QUEUE_LIMIT - current_len)
        valid_tracks = [
            t for t in tracks if t.duration_sec <= config.DURATION_LIMIT
        ][:room]
        if not valid_tracks:
            return 0

        is_active = await db.get_call(chat_id)
        if not is_active and current_len == 0:
            first = valid_tracks[0]
            first.message_id = status_msg.id
            queue.add(chat_id, first)
            first.file_path, _ = await asyncio.gather(
                anon.resolve_playable_path(first),
                anon.prewarm_call(chat_id),
            )
            await anon.play_media(chat_id=chat_id, message=status_msg, media=first)
            added_count += 1
            rest = valid_tracks[1:]
        else:
            rest = valid_tracks

        for tr in rest:
            queue.add(chat_id, tr)
            added_count += 1

        if added_count > 0:
            anon.invalidate_autoplay(chat_id)
            if len(queue.get_queue(chat_id)) > 1:
                schedule_prefetch(chat_id, lookahead=1)
    return added_count


@app.on_message(filters.command(["like"]) & filters.group & ~app.bl_users)
@lang.language()
async def _like(_, m: types.Message):
    media = queue.get_current(m.chat.id)
    if not media or not media.id or not await db.get_call(m.chat.id):
        return await m.reply_text(m.lang["not_playing"])

    added = await db.toggle_favorite(
        m.from_user.id,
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
    if added:
        await m.reply_text(f"❤️ Saved <b>{media.title}</b> to {m.from_user.mention}'s favorites.")
    else:
        await m.reply_text(f"💔 Removed <b>{media.title}</b> from {m.from_user.mention}'s favorites.")


@app.on_message(filters.command(["favorites", "favs"]) & ~app.bl_users)
@lang.language()
async def _favorites(_, m: types.Message):
    favs = await db.get_favorites(m.from_user.id, limit=15)
    is_group = m.chat.type != enums.ChatType.PRIVATE
    text, markup = _build_favs_ui(favs, m.from_user.first_name, is_group)
    await m.reply_text(text, reply_markup=markup)


@app.on_message(filters.command(["playfavs"]) & filters.group & ~app.bl_users)
@lang.language()
async def _playfavs(_, m: types.Message):
    favs = await db.get_favorites(m.from_user.id, limit=config.QUEUE_LIMIT)
    if not favs:
        return await m.reply_text("You have no saved favorites yet. Use <code>/like</code> first.")

    sent = await m.reply_text("❤️ Loading your favorites into the queue...")
    tracks = [_fav_to_track(row, m.from_user.mention) for row in favs]
    count = await _enqueue_tracks(m.chat.id, tracks, sent)
    if not count:
        return await utils.safe_edit_message(
            sent, "Queue is full or no favorites fit within duration limit."
        )
    if len(queue.get_queue(m.chat.id)) > 1:
        await utils.safe_send(
            m.chat.id,
            f"❤️ Queued <b>{count}</b> favorite track(s) by {m.from_user.mention}.",
        )


@app.on_callback_query(filters.regex(r"^fav\b") & ~app.bl_users)
@lang.language()
async def _fav_cb(_, query: types.CallbackQuery):
    parts = query.data.split()
    if len(parts) < 2:
        return await utils.safe_answer_callback(query)

    action = parts[1]
    user_id = query.from_user.id
    chat = query.message.chat
    is_group = chat.type != enums.ChatType.PRIVATE

    if action == "del" and len(parts) >= 3:
        vid = parts[2]
        await db.remove_favorite(user_id, vid)
        await utils.safe_answer_callback(query, "💔 Removed from favorites")
        favs = await db.get_favorites(user_id, limit=15)
        text, markup = _build_favs_ui(favs, query.from_user.first_name, is_group)
        return await utils.safe_edit_message(query.message, text, reply_markup=markup)

    if not is_group:
        return await utils.safe_answer_callback(
            query, "Use this button inside a group Voice Chat.", show_alert=True
        )

    if action == "play" and len(parts) >= 3:
        vid = parts[2]
        favs = await db.get_favorites(user_id, limit=25)
        match = next((f for f in favs if f["video_id"] == vid), None)
        if not match:
            return await utils.safe_answer_callback(query, "Track not found.", show_alert=True)
        await utils.safe_answer_callback(query, "▶ Queuing favorite...")
        sent = await utils.safe_send(chat.id, f"▶ Loading <b>{match['title']}</b>...")
        if not sent:
            return
        track = _fav_to_track(match, query.from_user.mention)
        count = await _enqueue_tracks(chat.id, [track], sent)
        if count and len(queue.get_queue(chat.id)) > 1:
            await utils.safe_edit_message(
                sent, f"❤️ Queued <b>{track.title}</b> ({query.from_user.mention})"
            )
        return

    if action == "playall":
        favs = await db.get_favorites(user_id, limit=config.QUEUE_LIMIT)
        if not favs:
            return await utils.safe_answer_callback(query, "No favorites saved.", show_alert=True)
        await utils.safe_answer_callback(query, "▶ Queuing all favorites...")
        sent = await utils.safe_send(chat.id, "❤️ Loading your favorites...")
        if not sent:
            return
        tracks = [_fav_to_track(row, query.from_user.mention) for row in favs]
        count = await _enqueue_tracks(chat.id, tracks, sent)
        if count and len(queue.get_queue(chat.id)) > 1:
            await utils.safe_send(
                chat.id,
                f"❤️ Queued <b>{count}</b> favorite track(s) by {query.from_user.mention}.",
            )
