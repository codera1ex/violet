# Licensed under the MIT License.
# Violet Music


import asyncio
import html
import random
from collections import OrderedDict
from pyrogram import enums, filters, types

from violetmusic import anon, app, config, db, lang, queue, yt
from violetmusic.helpers import Track, utils
from violetmusic.plugins.misc import schedule_prefetch

_DISCOVER_CACHE: OrderedDict[tuple[int, int], list[Track]] = OrderedDict()
_DISCOVER_MAX = 128

_MOOD_LABELS = {
    "sad": "🌧 Sad / Dil Se",
    "romantic": "💘 Hindi Romantic / Ishq",
    "chill_lofi": "🌙 Desi Lo-Fi & Chill",
    "party_upbeat": "⚡ Punjabi & Desi Beats",
    "neutral": "🎵 Bollywood & Desi Mix",
}

_LANG_LABELS = {
    "hindi_indic": "Hindi / Punjabi / Haryanvi",
    "english_other": "International",
    "arabic": "Arabic",
    "cyrillic": "Cyrillic",
    "cjk": "CJK",
}

_INDIAN_VIBES: dict[str, dict] = {
    "hindi_romantic": {
        "label": "Hindi Romantic / Ishq",
        "btn": "💘 Hindi Romantic",
        "queries": (
            "Arijit Singh Atif Aslam Hindi romantic songs",
            "Vishal Mishra Darshan Raval Hindi love songs",
        ),
    },
    "sad_dil_se": {
        "label": "Sad / Dil Se",
        "btn": "🌧 Sad / Dil Se",
        "queries": (
            "B Praak Jubin Nautiyal Hindi sad songs",
            "Anuv Jain King Hindi emotional songs",
        ),
    },
    "punjabi_hits": {
        "label": "Punjabi Hits",
        "btn": "🔥 Punjabi Hits",
        "queries": (
            "Karan Aujla Diljit Dosanjh Punjabi hit songs",
            "AP Dhillon Shubh Sidhu Moose Wala Punjabi songs",
        ),
    },
    "haryanvi_desi": {
        "label": "Haryanvi & Desi Beats",
        "btn": "⚡ Haryanvi Desi",
        "queries": (
            "Masoom Sharma Dhanda Nyoliwala Haryanvi songs",
            "Khasa Aala Chahar Sapna Choudhary Haryanvi hits",
        ),
    },
    "desi_lofi": {
        "label": "Desi Lo-Fi & Late Night Chill",
        "btn": "🌙 Desi Lo-Fi",
        "queries": (
            "Bollywood lofi Hindi slowed reverb mix",
            "Ritviz Prateek Kuhad Hindi indie chill songs",
        ),
    },
    "evergreen_90s": {
        "label": "Evergreen 90s Bollywood",
        "btn": "📻 90s Bollywood",
        "queries": (
            "KK Sonu Nigam 90s Bollywood evergreen hits",
            "Udit Narayan Kumar Sanu 90s Hindi romantic songs",
        ),
    },
}

_DESI_DISCOVER_SEEDS: dict[str, tuple[str, str]] = {
    "sad": ("B Praak Jubin Nautiyal Hindi sad songs", "T-Series"),
    "romantic": ("Arijit Singh Atif Aslam Hindi romantic", "T-Series"),
    "chill_lofi": ("Bollywood lofi Hindi slowed reverb", "Desi Lofi"),
    "party_upbeat": ("Karan Aujla Diljit Dosanjh Punjabi hits", "Speed Records"),
    "neutral": ("Arijit Singh Karan Aujla Hindi Punjabi hits", "T-Series"),
}


async def record_and_announce_streak(
    chat_id: int,
    user: types.User | None,
    video_id: str,
    title: str,
    channel_name: str,
    is_group: bool,
) -> None:
    if not user or getattr(user, "is_bot", False) or not getattr(user, "id", None) or user.id < 0:
        return
    try:
        ctx = f"{title} {channel_name}"
        res = await db.record_listen(
            user_id=user.id,
            chat_id=chat_id,
            video_id=video_id,
            title=title or "Unknown",
            channel_name=channel_name or "",
            mood=yt.detect_mood(ctx),
            language=yt.detect_language(ctx),
        )
        if not is_group or not res.get("should_announce"):
            return

        name = html.escape(user.first_name or "Listener")
        mention = f'<a href="tg://user?id={user.id}">{name}</a>'
        event = res["event"]
        curr = res["current_streak"]
        best = res["best_streak"]

        if event == "new_user":
            text = f"✨ 𝖭𝖾𝗐 𝖫𝗂𝗌𝗍𝖾𝗇𝖾𝗋 · {mention} 𝗌𝗍𝖺𝗋𝗍𝖾𝖽 𝗍𝗁𝖾𝗂𝗋 𝗆𝗎𝗌𝗂𝖼 𝗌𝗍𝗋𝖾𝖺𝗄 · 🔥 𝟣 𝖣𝖺𝗒"
        elif event == "milestone":
            text = f"🏆 𝖲𝗍𝗋𝖾𝖺𝗄 𝖬𝗂𝗅𝖾𝗌𝗍𝗈𝗇𝖾 · {mention} 𝗁𝗂𝗍 🔥 {curr} 𝖣𝖺𝗒𝗌 𝗌𝗍𝗋𝖺𝗂𝗀𝗁𝗍!"
        elif event == "comeback":
            text = f"⚡ 𝖲𝗍𝗋𝖾𝖺𝗄 𝖱𝖾𝗂𝗀𝗇𝗂𝗍𝖾𝖽 · {mention} 𝗂𝗌 𝖻𝖺𝖼𝗄 𝖺𝗍 🔥 𝟣 𝖣𝖺𝗒 (𝖡𝖾𝗌𝗍: {best}𝖽)"
        else:
            text = f"🔥 {curr}-𝖣𝖺𝗒 𝖲𝗍𝗋𝖾𝖺𝗄 · {mention} 𝗂𝗌 𝗈𝗇 𝖺 𝗋𝗈𝗅𝗅 (𝖡𝖾𝗌𝗍: {best}𝖽)"

        await utils.safe_send(chat_id, text)
    except Exception:
        pass


def _match_vibe_key(raw: str) -> str | None:
    q = (raw or "").strip().lower()
    if not q:
        return None
    aliases = {
        "hindi_romantic": ("hindi", "romantic", "ishq", "love", "arijit", "atif", "vishal", "darshan"),
        "sad_dil_se": ("sad", "dil", "emotional", "bpraak", "jubin", "anuv", "king", "breakup"),
        "punjabi_hits": ("punjabi", "karan", "aujla", "diljit", "ap", "dhillon", "shubh", "sidhu"),
        "haryanvi_desi": ("haryanvi", "desi", "masoom", "dhanda", "khasa", "sapna", "jaat"),
        "desi_lofi": ("lofi", "lo-fi", "chill", "night", "slowed", "reverb", "ritviz", "prateek"),
        "evergreen_90s": ("90s", "evergreen", "retro", "kk", "sonu", "udit", "kumar", "sanu"),
    }
    for key, words in aliases.items():
        if any(w in q for w in words):
            return key
    return None


def _vibes_keyboard() -> types.InlineKeyboardMarkup:
    ikb = types.InlineKeyboardButton
    keys = list(_INDIAN_VIBES.keys())
    rows = [
        [
            ikb(
                text=utils.to_sans(_INDIAN_VIBES[k]["btn"]),
                callback_data=f"vibe_pick {k}",
            )
            for k in keys[i : i + 2]
        ]
        for i in range(0, len(keys), 2)
    ]
    rows.append([ikb(text=utils.to_sans("✖️ Close"), callback_data="ui close")])
    return types.InlineKeyboardMarkup(rows)


async def _play_or_show_vibe(
    chat_id: int,
    is_group: bool,
    user: types.User,
    vibe_key: str,
    target_msg: types.Message,
) -> None:
    user_mention = user.mention
    vibe = _INDIAN_VIBES.get(vibe_key, _INDIAN_VIBES["hindi_romantic"])
    query = random.choice(vibe["queries"])
    track = await yt.search(query, target_msg.id)
    if not track:
        return await utils.safe_edit_message(
            target_msg, f"Couldn't fetch tracks for <b>{vibe['label']}</b> right now."
        )

    if not is_group:
        ikm = types.InlineKeyboardMarkup
        ikb = types.InlineKeyboardButton
        return await utils.safe_edit_message(
            target_msg,
            f"🎧 <b>{vibe['label']}</b>\n\n"
            f"▶ <a href='{track.url}'>{track.title}</a> (<code>{track.duration}</code>)",
            reply_markup=ikm(
                [
                    [ikb(text=utils.to_sans("Open Track"), url=track.url)],
                    [ikb(text=utils.to_sans("Back"), callback_data="vibe_menu")],
                ]
            ),
        )

    track.user = user_mention
    if track.id:
        asyncio.create_task(
            record_and_announce_streak(
                chat_id,
                user,
                track.id,
                track.title or "Unknown",
                getattr(track, "channel_name", "") or "",
                is_group=True,
            )
        )
    async with utils.get_chat_lock(chat_id):
        if len(queue.get_queue(chat_id)) >= config.QUEUE_LIMIT:
            return await utils.safe_edit_message(
                target_msg, "Queue is full. Clear or skip a track first."
            )
        is_active = await db.get_call(chat_id)
        pos = queue.add(chat_id, track)
        if pos != 0 or is_active:
            anon.invalidate_autoplay(chat_id)
            schedule_prefetch(chat_id, lookahead=1)
            return await utils.safe_edit_message(
                target_msg,
                f"🎧 <b>{vibe['label']}</b> · Queued #{pos}\n"
                f"▶ <a href='{track.url}'>{track.title}</a> (<code>{track.duration}</code>) · {user_mention}",
            )

        track.message_id = target_msg.id
        track.file_path, _ = await asyncio.gather(
            anon.resolve_playable_path(track),
            anon.prewarm_call(chat_id),
        )
        await anon.play_media(chat_id=chat_id, message=target_msg, media=track)


@app.on_message(filters.command(["mystats"]) & ~app.bl_users)
@lang.language()
async def _mystats(_, m: types.Message):
    stats = await db.get_user_stats(m.from_user.id)
    if stats["total_plays"] == 0:
        return await m.reply_text(
            f'<tg-emoji emoji-id="5420315771991497307">🎧</tg-emoji> <b>{m.from_user.first_name}\'s Vibe</b>\n\n'
            "No listening history recorded yet.\n"
            "Play a few songs with <code>/play</code> or <code>/vibes</code> to build your streak!"
        )

    mood_label = _MOOD_LABELS.get(stats["top_mood"], stats["top_mood"])
    lang_label = _LANG_LABELS.get(stats["top_language"], stats["top_language"])
    streak = stats["current_streak"]
    best_streak = stats["best_streak"]
    streak_txt = f"{streak} day{'s' if streak != 1 else ''}"

    text = (
        f'<tg-emoji emoji-id="5420315771991497307">🎧</tg-emoji> <b>{m.from_user.first_name}\'s Listening Vibe</b>\n\n'
        f"🔥 <b>Daily Streak:</b> {streak_txt} (Best: {best_streak}d)\n"
        f"🎵 <b>Total Plays:</b> {stats['total_plays']}\n"
        f"🎭 <b>Top Mood:</b> {mood_label}\n"
        f"🌍 <b>Top Language:</b> {lang_label}\n"
        f"🎤 <b>Top Artist:</b> {stats['top_artist']}"
    )
    await m.reply_text(text)


@app.on_message(filters.command(["streak", "streaks"]) & ~app.bl_users)
@lang.language()
async def _streak(_, m: types.Message):
    stats = await db.get_user_stats(m.from_user.id)
    curr = stats["current_streak"]
    best = stats["best_streak"]
    total = stats["total_plays"]
    next_ms = stats["next_milestone"]
    days_left = max(0, next_ms - curr)
    name = html.escape(m.from_user.first_name or "Listener")
    mention = f'<a href="tg://user?id={m.from_user.id}">{name}</a>'

    curr_unit = "𝖣𝖺𝗒" if curr == 1 else "𝖣𝖺𝗒𝗌"
    best_unit = "𝖣𝖺𝗒" if best == 1 else "𝖣𝖺𝗒𝗌"
    left_unit = "𝖽𝖺𝗒" if days_left == 1 else "𝖽𝖺𝗒𝗌"

    text = (
        f"🔥 {mention}\n\n"
        f"🔥 𝖢𝗎𝗋𝗋𝖾𝗇𝗍 𝖲𝗍𝗋𝖾𝖺𝗄 · <code>{curr} {curr_unit}</code>\n"
        f"🏅 𝖡𝖾𝗌𝗍 𝖲𝗍𝗋𝖾𝖺𝗄 · <code>{best} {best_unit}</code>\n"
        f"🎵 𝖳𝗋𝖺𝖼𝗄𝗌 𝖯𝗅𝖺𝗒𝖾𝖽 · <code>{total}</code>\n"
        f"🎯 𝖭𝖾𝗑𝗍 𝖬𝗂𝗅𝖾𝗌𝗍𝗈𝗇𝖾 · <code>{next_ms} 𝖣𝖺𝗒𝗌 · {days_left} {left_unit} 𝗍𝗈 𝗀𝗈</code>"
    )
    await m.reply_text(text)


@app.on_message(filters.command(["top", "wrapped"]) & ~app.bl_users)
@lang.language()
async def _group_wrapped(_, m: types.Message):
    if m.chat.type == enums.ChatType.PRIVATE:
        return await m.reply_text(
            "🏆 𝖴𝗌𝖾 /top 𝗈𝗋 /wrapped 𝗂𝗇𝗌𝗂𝖽𝖾 𝖺 𝗀𝗋𝗈𝗎𝗉 𝖼𝗁𝖺𝗍!"
        )

    data = await db.get_group_wrapped(m.chat.id, limit=5)
    total_plays = data["total_group_plays"]
    if total_plays == 0 or not data["top_listeners"]:
        return await m.reply_text(
            "🎧 𝖭𝗈 𝗅𝗂𝗌𝗍𝖾𝗇𝗌 𝗋𝖾𝖼𝗈𝗋𝖽𝖾𝖽 𝗁𝖾𝗋𝖾 𝗒𝖾𝗍 · 𝖴𝗌𝖾 /play 𝗍𝗈 𝗌𝗍𝖺𝗋𝗍!"
        )

    user_ids = [row["user_id"] for row in data["top_listeners"]]
    names: dict[int, str] = {}
    try:
        resolved = await app.get_users(user_ids)
        if not isinstance(resolved, list):
            resolved = [resolved]
        for u in resolved:
            if u and getattr(u, "id", None):
                names[u.id] = u.first_name or f"User {u.id}"
    except Exception:
        pass

    is_wrapped = m.command[0].lower() == "wrapped"
    header = (
        "✨ 𝖦𝗋𝗈𝗎𝗉 𝖶𝗋𝖺𝗉𝗉𝖾𝖽"
        if is_wrapped
        else "🏆 𝖦𝗋𝗈𝗎𝗉 𝖬𝗎𝗌𝗂𝖼 𝖫𝖾𝖺𝖽𝖾𝗋𝖻𝗈𝖺𝗋𝖽"
    )

    lines = [f"<b>{header}</b>\n"]
    for idx, row in enumerate(data["top_listeners"], start=1):
        uid = row["user_id"]
        uname = html.escape(names.get(uid) or f"User {uid}")
        user_link = f'<a href="tg://user?id={uid}">{uname}</a>'
        plays = row["plays"]
        streak = row["current_streak"]
        lines.append(f"{idx}. {user_link} · {plays} 𝗉𝗅𝖺𝗒𝗌 · 🔥 {streak}𝖽")

    top_track = data.get("top_track")
    if top_track:
        t_title = html.escape(top_track["title"])
        lines.append(
            f"\n🎵 #𝟣 𝖦𝗋𝗈𝗎𝗉 𝖳𝗋𝖺𝖼𝗄: {t_title} ({top_track['plays']}×)"
        )
    if is_wrapped and len(data.get("top_tracks", [])) > 1:
        for t_idx, tr in enumerate(data["top_tracks"][1:3], start=2):
            lines.append(
                f"   #{t_idx} {html.escape(tr['title'])} ({tr['plays']}×)"
            )

    lines.append(f"\n🎧 𝖳𝗈𝗍𝖺𝗅 𝖦𝗋𝗈𝗎𝗉 𝖯𝗅𝖺𝗒𝗌: {total_plays}")
    await m.reply_text("\n".join(lines))


@app.on_message(filters.command(["dna", "musicdna"]) & ~app.bl_users)
@lang.language()
async def _music_dna(_, m: types.Message):
    if not m.from_user:
        return
    dna = await db.get_user_dna(m.from_user.id)
    if dna["total_plays"] == 0:
        return await m.reply_text(
            "🧬 𝖯𝗅𝖺𝗒 𝖺 𝖿𝖾𝗐 𝗍𝗋𝖺𝖼𝗄𝗌 𝖿𝗂𝗋𝗌𝗍 𝗎𝗌𝗂𝗇𝗀 /play 𝗍𝗈 𝗎𝗇𝗅𝗈𝖼𝗄 𝗒𝗈𝗎𝗋 𝖬𝗎𝗌𝗂𝖼 𝖣𝖭𝖠!"
        )

    name = html.escape(m.from_user.first_name or "Listener")
    user_mention = f'<a href="tg://user?id={m.from_user.id}">{name}</a>'
    top_track = dna.get("top_track")
    top_track_title = (
        html.escape(top_track["title"]) if top_track else "N/A"
    )
    top_track_plays = int(top_track["plays"]) if top_track else 0
    ded_part = (
        f" · 💌 {dna['dedications_sent']} 𝖽𝖾𝖽𝗂𝖼𝖺𝗍𝖾𝖽"
        if dna.get("dedications_sent", 0) > 0
        else ""
    )

    text = (
        f"🧬 <b>𝖬𝗎𝗌𝗂𝖼 𝖣𝖭𝖠 · {user_mention}</b>\n"
        "<blockquote>"
        f"🎭 <b>𝖯𝖾𝗋𝗌𝗈𝗇𝖺:</b> {html.escape(dna['persona'])}\n"
        f"💫 <b>𝖳𝗈𝗉 𝖬𝗈𝗈𝖽:</b> {html.escape(dna['top_mood'])}\n"
        f"⏰ <b>𝖠𝖼𝗍𝗂𝗏𝖾 𝖧𝗈𝗎𝗋𝗌:</b> {html.escape(dna['time_profile'])}\n"
        f"🎵 <b>#𝟣 𝖳𝗋𝖺𝖼𝗄:</b> {top_track_title} ({top_track_plays}×)\n"
        f"🔥 <b>𝖲𝗍𝗋𝖾𝖺𝗄:</b> {dna['current_streak']}𝖽 (𝖡𝖾𝗌𝗍: {dna['best_streak']}𝖽) · 🎧 {dna['total_plays']} 𝗉𝗅𝖺𝗒𝗌{ded_part}"
        "</blockquote>"
    )
    await m.reply_text(text)


@app.on_message(filters.command(["vibes", "vibe"]) & ~app.bl_users)
@lang.language()
async def _vibes(_, m: types.Message):
    if m.command[0] == "vibe" and len(m.command) < 2:
        return await _mystats(_, m)

    if len(m.command) >= 2:
        arg = " ".join(m.command[1:])
        vibe_key = _match_vibe_key(arg) or "hindi_romantic"
        sent = await m.reply_text(f"🎧 𝖫𝗈𝖺𝖽𝗂𝗇𝗀 {_INDIAN_VIBES[vibe_key]['label']}...")
        return await _play_or_show_vibe(
            m.chat.id,
            m.chat.type != enums.ChatType.PRIVATE,
            m.from_user,
            vibe_key,
            sent,
        )

    await m.reply_text(
        '<tg-emoji emoji-id="5420315771991497307">🎧</tg-emoji> <b>Indian Vibes — Pick Your Mood</b>\n\n'
        "Tap a Desi vibe below to stream Hindi, Punjabi, Haryanvi, or Bollywood Lo-Fi right away:",
        reply_markup=_vibes_keyboard(),
    )


@app.on_callback_query(filters.regex(r"^vibe_(?:pick|menu)\b") & ~app.bl_users)
@lang.language()
async def _vibes_cb(_, query: types.CallbackQuery):
    parts = query.data.split()
    if parts[0] == "vibe_menu":
        await utils.safe_answer_callback(query)
        return await utils.safe_edit_message(
            query.message,
            '<tg-emoji emoji-id="5420315771991497307">🎧</tg-emoji> <b>Indian Vibes — Pick Your Mood</b>\n\n'
            "Tap a Desi vibe below to stream Hindi, Punjabi, Haryanvi, or Bollywood Lo-Fi right away:",
            reply_markup=_vibes_keyboard(),
        )

    if len(parts) < 2 or parts[1] not in _INDIAN_VIBES:
        return await utils.safe_answer_callback(query)

    vibe_key = parts[1]
    await utils.safe_answer_callback(query, f"🎧 {_INDIAN_VIBES[vibe_key]['label']}")
    chat = query.message.chat
    is_group = chat.type != enums.ChatType.PRIVATE
    if is_group:
        target_msg = await utils.safe_send(
            chat.id, f"🎧 𝖫𝗈𝖺𝖽𝗂𝗇𝗀 {_INDIAN_VIBES[vibe_key]['label']}..."
        )
        if not target_msg:
            return
    else:
        target_msg = query.message
    await _play_or_show_vibe(
        chat.id, is_group, query.from_user, vibe_key, target_msg
    )


@app.on_message(filters.command(["discover", "discovery"]) & ~app.bl_users)
@lang.language()
async def _discover(_, m: types.Message):
    stats = await db.get_user_stats(m.from_user.id)
    sent = await m.reply_text("✨ 𝖢𝗎𝗋𝖺𝗍𝗂𝗇𝗀 𝖿𝗋𝖾𝗌𝗁 𝖣𝖾𝗌𝗂 𝗍𝗋𝖺𝖼𝗄𝗌...")

    recent = stats["recent"]
    exclude_ids = {r["video_id"] for r in recent if r.get("video_id")}
    exclude_titles = {
        yt.normalize_title(r["title"]) for r in recent if r.get("title")
    }

    default_title, default_channel = _DESI_DISCOVER_SEEDS.get(
        stats["top_mood"], _DESI_DISCOVER_SEEDS["neutral"]
    )
    seed_video_id = recent[0]["video_id"] if recent else ""
    seed_title = recent[0]["title"] if recent else default_title
    seed_channel = recent[0].get("channel_name", "") if recent else default_channel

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
            sent, "Couldn't find fresh tracks right now. Try <code>/vibes</code>!"
        )

    is_group = m.chat.type != enums.ChatType.PRIVATE
    _DISCOVER_CACHE[(m.chat.id, sent.id)] = picks
    if len(_DISCOVER_CACHE) > _DISCOVER_MAX:
        _DISCOVER_CACHE.popitem(last=False)

    mood_label = _MOOD_LABELS.get(stats["top_mood"], "Bollywood & Desi Mix")
    lines = [
        f'<tg-emoji emoji-id="5368324170671202286">✨</tg-emoji> <b>Daily Desi Mix — {mood_label}</b>\n'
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

    text = "\n".join(lines)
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
    if track.id:
        asyncio.create_task(
            record_and_announce_streak(
                chat_id,
                query.from_user,
                track.id,
                track.title or "Unknown",
                getattr(track, "channel_name", "") or "",
                is_group=(query.message.chat.type != enums.ChatType.PRIVATE),
            )
        )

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
            schedule_prefetch(chat_id, lookahead=1)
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
