# Licensed under the MIT License.
# Violet Music


import html
from py_yt import VideosSearch
from pyrogram import types

from violetmusic import app
from violetmusic.helpers import buttons


@app.on_inline_query(~app.bl_users)
async def inline_query_handler(_, query: types.InlineQuery):
    text = query.query.strip()
    if not text:
        return

    try:
        search = VideosSearch(text, limit=15)
        results = (await search.next()).get("result", [])

        answers = []
        for video in results:
            vid_id = video.get("id") or ""
            raw_title = video.get("title") or "Unknown Title"
            title = html.escape(raw_title)
            duration = html.escape(str(video.get("duration") or "N/A"))
            views = html.escape(str(video.get("viewCount", {}).get("short") or "N/A"))
            thumbnail = (
                video.get("thumbnails", [{}])[0].get("url", "").split("?")[0]
            )
            channel = html.escape(
                video.get("channel", {}).get("name") or "Unknown Channel"
            )
            channellink = html.escape(
                video.get("channel", {}).get("link") or "https://youtube.com",
                quote=True,
            )
            raw_link = video.get("link") or "https://youtube.com"
            link = html.escape(raw_link, quote=True)
            published = html.escape(str(video.get("publishedTime") or "N/A"))

            description = f"{views} | {duration} | {channel}"
            caption = (
                f"🎵 <b>Title:</b> <a href='{link}'>{title[:200]}</a>\n"
                f"⏱ <b>Duration:</b> <code>{duration}</code>\n"
                f"👤 <b>Channel:</b> <a href='{channellink}'>{channel}</a>\n"
                f"👁 <b>Views:</b> <code>{views}</code> · {published}"
            )

            answers.append(
                types.InlineQueryResultPhoto(
                    photo_url=thumbnail,
                    title=raw_title[:100],
                    description=description[:100],
                    caption=caption,
                    reply_markup=buttons.yt_key(raw_link, vidid=vid_id),
                )
            )

        if answers:
            await app.answer_inline_query(query.id, results=answers, cache_time=15)
    except Exception:
        pass
