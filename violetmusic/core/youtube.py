# Licensed under the MIT License.
# Violet Music


import os
import re
import shutil
import subprocess
import threading
import time
import yt_dlp
from yt_dlp.utils import DownloadError, ExtractorError
import random
import asyncio
import aiohttp
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from py_yt import Playlist, VideosSearch

from violetmusic import config, logger
from violetmusic.core.perf import (
    FFMPEG_TRANS_SEM,
    INTERACTIVE_RESOLVE_SEM,
    MEDIA_SCHEDULER,
    PREFETCH_RESOLVE_SEM,
    PRIORITY_HIGH,
    PRIORITY_LOW,
    PRIORITY_MEDIUM,
    dec_ffmpeg,
    get_tg_upload_sem,
    inc_ffmpeg,
    record_cache_hit,
    record_cache_miss,
    record_metric,
    record_upload_failure,
    record_upload_success,
    set_active_ffmpeg_pid,
    set_pending_uploads,
    spawn_tracked_task,
    wait_for_playback_idle,
)
from violetmusic.helpers import ExternalMediaApi, Track, utils


def sanitize_error(msg: str) -> str:
    text = re.sub(r"(?:https?|socks5h?)://[^\s]+", "<url>", str(msg or ""))
    text = re.sub(
        r"(?i)\b(authorization|cookie|set-cookie|x-goog-[a-z0-9-]+|token|signature|sig)\s*[:=]\s*[^\r\n;]+",
        r"\1: <redacted>",
        text,
    )
    return text


_ORIG_SUBPROCESS_RUN = subprocess.run
_FFMPEG_MASTERING_LOCK = threading.Lock()


def _run_ffmpeg_throttled(cmd: list[str], timeout: int = 120):
    if os.name == "posix" and subprocess.run is _ORIG_SUBPROCESS_RUN:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        set_active_ffmpeg_pid(proc.pid)
        try:
            os.setpriority(os.PRIO_PROCESS, proc.pid, 10)
        except OSError:
            pass
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        finally:
            set_active_ffmpeg_pid(None)
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


class YouTube:
    def __init__(self):
        self.api = None
        self.base = "https://www.youtube.com/watch?v="
        self.cookies = []
        self.checked = False
        self.cookie_dir = "violetmusic/cookies"
        self.warned = False
        self._inflight: dict[tuple[str, bool], asyncio.Task[str | None]] = {}
        self._inflight_downloads = self._inflight
        self._progressive_states: dict[tuple[str, bool], tuple[asyncio.Event, dict]] = {}
        self._inflight_tg_uploads: set[str] = set()
        self._upload_states: dict[str, tuple[str, float]] = {}
        self._assistant_neg_cache: dict[str, float] = {}
        self._failed_track_cooldown: dict[str, tuple[float, str, int]] = {}
        self.FAILED_TRACK_COOLDOWN_SEC = 300.0
        self.RETRY_BACKOFF_BASE_SEC = 0.25
        self._deno_logged = False
        self.regex = re.compile(
            r"(https?://)?(www\.|m\.|music\.)?"
            r"(youtube\.com/(watch\?v=|shorts/|playlist\?list=)|youtu\.be/)"
            r"([A-Za-z0-9_-]{11}|PL[A-Za-z0-9_-]+)([&?][^\s]*)?"
        )
        self.iregex = re.compile(
            r"https?://(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)"
            r"(?!/(watch\?v=[A-Za-z0-9_-]{11}|shorts/[A-Za-z0-9_-]{11}"
            r"|playlist\?list=PL[A-Za-z0-9_-]+|[A-Za-z0-9_-]{11}))\S*"
        )
        if config.API_URL and config.VIDEO_API_URL and config.API_KEY:
            self.api = ExternalMediaApi(
                config.API_URL,
                config.API_KEY,
                config.VIDEO_API_URL,
            )
        self._inflight_extractions: dict[str, asyncio.Task[str | None]] = {}
        self._metadata_cache: OrderedDict[tuple[str, bool], tuple[float, Track]] = OrderedDict()
        self._search_cache = self._metadata_cache
        self._cache_ttl = 1800
        self._cache_max = 300
        self._stream_url_cache: OrderedDict[str, tuple[str, str, str, str, float]] = OrderedDict()
        self._stream_cache = self._stream_url_cache
        self._stream_cache_ttl = 4 * 3600
        self._stream_cache_max = 250
        self._bg_tasks: set[asyncio.Task] = set()

    @staticmethod
    def normalize_title(title: str) -> str:
        text = (title or "").lower()
        # Strip everything after common title separators like | or //
        text = re.split(r"\s*(?:\||//)\s*", text, maxsplit=1)[0]
        # Strip complete and truncated (from [:25]) bracketed metadata
        text = re.sub(r"[\(\[\{].*?[\)\]\}]", " ", text)
        text = re.sub(r"[\(\[\{].*$", " ", text)
        text = re.sub(
            r"\b(official\s*(music\s*)?video|official\s*audio|lyric\s*video|lyrical|lyrics|"
            r"full\s*(song|video|audio)|film\s*version|version|slowed|reverb|lofi|lo-fi|"
            r"unplugged|acoustic|remix|cover|live|audio|video|hd|4k|8k|mv|feat|ft)\b",
            " ",
            text,
        )
        text = re.sub(r"[^a-z0-9\u0900-\u097f]+", " ", text)
        return re.sub(r"\s+", " ", text).strip()

    @classmethod
    def is_duplicate_title(cls, candidate_title: str, excluded_titles: set[str]) -> bool:
        raw_norm = re.sub(r"\s+", " ", (candidate_title or "").strip().lower())
        if raw_norm and raw_norm in excluded_titles:
            return True
        norm = cls.normalize_title(candidate_title)
        if not norm:
            return False
        if norm in excluded_titles:
            return True
        cand_tokens = set(norm.split())
        for ex in excluded_titles:
            if not ex:
                continue
            if len(norm) >= 6 and len(ex) >= 6 and (norm.startswith(ex) or ex.startswith(norm)):
                return True
            ex_tokens = set(ex.split())
            if cand_tokens and ex_tokens:
                overlap = len(cand_tokens & ex_tokens) / max(len(cand_tokens), len(ex_tokens))
                if overlap >= 0.8 and min(len(cand_tokens), len(ex_tokens)) >= 2:
                    return True
        return False

    @staticmethod
    def detect_mood(text: str) -> str:
        lower = (text or "").lower()
        mood_keywords: dict[str, tuple[str, ...]] = {
            "sad": (
                "sad", "heartbreak", "broken", "breakup", "dard", "judai", "tanhai",
                "bewafa", "rona", "ansu", "aansu", "khamoshi", "yaad", "adhoore",
                "adhura", "alvida", "channa mereya", "agar tum saath ho", "tadap",
                "pain", "tears", "alone", "lonely", "crying", "hurt", "grief",
                "melancholy", "emotional", "dukhi", "senti", "bekhayali", "khairiyat",
                "hamari adhuri", "phir bhi tumko", "tu jaane na", "kalank",
            ),
            "romantic": (
                "romantic", "love", "ishq", "pyaar", "pyar", "mohabbat", "dil",
                "tum hi ho", "sanam", "jaan", "romance", "crush", "kiss", "forever",
                "wedding", "sajna", "humdum", "soulmate", "raabta", "kesariya",
                "apna bana le", "mast magan", "zaalima", "tera ban jaunga",
            ),
            "chill_lofi": (
                "lofi", "lo-fi", "chill", "slowed", "reverb", "acoustic",
                "unplugged", "ambient", "study", "sleep", "night drive",
                "late night", "calm", "soft", "sufi", "ghazal",
            ),
            "party_upbeat": (
                "party", "dance", "club", "dj", "remix", "bhangra", "rap",
                "hip hop", "hiphop", "trap", "edm", "bass", "workout", "gym",
                "hype", "upbeat", "nach", "patola", "phonk", "rock",
            ),
        }
        scores: dict[str, int] = {}
        for mood, keywords in mood_keywords.items():
            count = 0
            for kw in keywords:
                if " " in kw:
                    if kw in lower:
                        count += 1
                elif re.search(rf"\b{re.escape(kw)}\b", lower):
                    count += 1
            if count > 0:
                scores[mood] = count
        if not scores:
            return "neutral"
        return max(scores, key=lambda m: scores[m])

    @staticmethod
    def detect_language(text: str) -> str:
        raw = text or ""
        if re.search(r"[\u0900-\u097f]", raw):
            return "hindi_indic"
        if re.search(r"[\u0600-\u06ff]", raw):
            return "arabic"
        if re.search(r"[\u0400-\u04ff]", raw):
            return "cyrillic"
        if re.search(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]", raw):
            return "cjk"
        lower = raw.lower()
        indic_markers = (
            "dard", "pyaar", "pyar", "ishq", "dil", "tum", "mera", "teri", "tere",
            "yaad", "bewafa", "judai", "khuda", "sanam", "bollywood", "hindi",
            "punjabi", "arijit", "atif", "jubin", "shreya", "pritam", "mithoon",
            "darshan", "b praak", "sidhu", "diljit", "dhillon", "sonu", "rahat",
            "t-series", "zee music", "tips", "yrf", "sony music india",
        )
        if any(
            (m in lower if " " in m or "-" in m else re.search(rf"\b{re.escape(m)}\b", lower))
            for m in indic_markers
        ):
            return "hindi_indic"
        return "english_other"

    @staticmethod
    def _is_valid_cookie_file(file_path: str) -> bool:
        try:
            if not os.path.isfile(file_path) or os.path.getsize(file_path) == 0:
                return False
            with open(file_path, "r", encoding="utf-8", errors="ignore") as fp:
                head = fp.read(512).lstrip()
            if not head or head.lower().startswith(("<!doctype", "<html")):
                return False
            return "\t" in head or head.startswith("#")
        except OSError:
            return False

    def get_cookies(self) -> str | None:
        if not self.checked:
            self.cookies = []
            if os.path.isdir(self.cookie_dir):
                for file in os.listdir(self.cookie_dir):
                    if file.endswith(".txt"):
                        full_path = os.path.join(self.cookie_dir, file)
                        if self._is_valid_cookie_file(full_path):
                            self.cookies.append(full_path)
            self.checked = True
        self.cookies = [c for c in self.cookies if os.path.isfile(c)]
        if not self.cookies:
            if not self.warned:
                self.warned = True
                logger.warning("Cookies are missing; downloads might fail.")
            return None
        return random.choice(self.cookies)

    async def save_cookies(self, urls: list[str]) -> None:
        if not urls:
            return
        os.makedirs(self.cookie_dir, exist_ok=True)
        logger.info("Saving cookies from urls...")
        timeout = aiohttp.ClientTimeout(total=10, connect=5)
        saved_count = 0
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                for url in urls:
                    if not await asyncio.to_thread(utils.validate_external_url, url):
                        logger.warning("Skipping invalid cookies URL: %s", url)
                        continue
                    raw_name = url.rstrip("/").split("/")[-1].split("?")[0]
                    safe_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw_name).strip("._")
                    if not safe_name:
                        continue
                    link = f"https://batbin.me/raw/{safe_name}"
                    if not await asyncio.to_thread(utils.validate_external_url, link):
                        logger.warning("Skipping blocked cookies link: %s", link)
                        continue
                    try:
                        async with session.get(link) as resp:
                            if resp.status != 200:
                                logger.warning("Cookies fetch HTTP %s for %s", resp.status, safe_name)
                                continue
                            data = await resp.read()
                    except Exception as ex:
                        logger.warning("Cookies fetch failed for %s: %s", safe_name, sanitize_error(ex))
                        continue

                    text_head = data[:512].decode("utf-8", errors="ignore").lstrip().lower()
                    if not data or text_head.startswith(("<!doctype", "<html")):
                        logger.warning("Skipping invalid/empty cookies payload for %s", safe_name)
                        continue

                    target_path = os.path.join(self.cookie_dir, f"{safe_name}.txt")
                    tmp_path = f"{target_path}.tmp"
                    try:
                        with open(tmp_path, "wb") as fw:
                            fw.write(data)
                        os.replace(tmp_path, target_path)
                        saved_count += 1
                    except OSError as ex:
                        logger.warning("Failed writing cookie file %s: %s", safe_name, ex)
                        if os.path.exists(tmp_path):
                            try:
                                os.remove(tmp_path)
                            except OSError:
                                pass
        except Exception as ex:
            logger.warning("Cookies session error: %s", sanitize_error(ex))
        finally:
            self.checked = False
            self.warned = False
        logger.info("Saved %d cookie file(s) in %s.", saved_count, self.cookie_dir)

    def valid(self, url: str) -> bool:
        return bool(re.match(self.regex, url))

    def invalid(self, url: str) -> bool:
        return bool(re.match(self.iregex, url))

    @staticmethod
    def _normalize_query(query: str) -> str:
        raw = (query or "").strip()
        if raw.startswith(("http://", "https://")):
            return raw
        text = raw.lower()
        text = re.sub(
            r"\b(official\s*(music\s*)?video|official\s*audio|lyric\s*video|lyrics|hd|4k)\b",
            " ",
            text,
        )
        return re.sub(r"\s+", " ", text).strip()

    async def search(self, query: str, m_id: int, video: bool = False) -> Track | None:
        t0 = time.perf_counter()
        norm_query = self._normalize_query(query)
        cache_key = (norm_query, video)
        now = time.monotonic()
        cached = self._metadata_cache.get(cache_key)
        if cached is not None:
            ts, cached_track = cached
            if now - ts < self._cache_ttl:
                self._metadata_cache.move_to_end(cache_key)
                record_cache_hit()
                record_metric("search_ms", (time.perf_counter() - t0) * 1000.0)
                return replace(cached_track, message_id=m_id, file_path=None, user=None, time=0)
            self._metadata_cache.pop(cache_key, None)

        record_cache_miss()
        if norm_query.startswith(("http://", "https://")) and self.valid(norm_query):
            if not video:
                vid_match = re.search(
                    r"(?:v=|shorts/|youtu\.be/)([A-Za-z0-9_-]{11})",
                    norm_query,
                )
                if vid_match:
                    fast_vid = vid_match.group(1)
                    from violetmusic.helpers._media_cache import (
                        find_cached_audio_on_disk,
                        get_tg_cached_audio,
                    )

                    disk_cached = find_cached_audio_on_disk(fast_vid)
                    tg_row = await get_tg_cached_audio(fast_vid)
                    has_tg = bool(
                        tg_row
                        and (
                            tg_row.get("tg_file_id")
                            or (tg_row.get("tg_chat_id") and tg_row.get("tg_message_id"))
                        )
                    )
                    if disk_cached or has_tg:
                        dur_sec = int((tg_row or {}).get("duration") or 0)
                        mins, secs = divmod(dur_sec, 60)
                        hrs, mins = divmod(mins, 60)
                        dur_str = f"{hrs}:{mins:02d}:{secs:02d}" if hrs else f"{mins}:{secs:02d}"
                        fast_track = Track(
                            id=fast_vid,
                            channel_name="",
                            duration=dur_str,
                            duration_sec=dur_sec,
                            message_id=m_id,
                            title=((tg_row or {}).get("title") or fast_vid)[:64],
                            thumbnail=f"https://i.ytimg.com/vi/{fast_vid}/hqdefault.jpg",
                            url=f"{self.base}{fast_vid}",
                            video=False,
                            file_path=disk_cached,
                        )
                        self._metadata_cache[cache_key] = (
                            now,
                            replace(fast_track, message_id=0, file_path=None),
                        )
                        if len(self._metadata_cache) > self._cache_max:
                            self._metadata_cache.popitem(last=False)
                        record_metric("search_ms", (time.perf_counter() - t0) * 1000.0)
                        return replace(fast_track, message_id=m_id, file_path=disk_cached, user=None, time=0)

            cookie = self.get_cookies()
            flat_opts: dict = {
                "quiet": True,
                "no_warnings": True,
                "extract_flat": True,
                "noplaylist": True,
                "source_address": "0.0.0.0",
                "socket_timeout": 6,
                "nocheckcertificate": True,
                "cookiefile": cookie,
            }
            if config.YTDLP_PROXY_URL:
                flat_opts["proxy"] = config.YTDLP_PROXY_URL

            def _extract_single_meta():
                with yt_dlp.YoutubeDL(flat_opts) as ydl:
                    try:
                        return ydl.extract_info(norm_query, download=False)
                    except Exception:
                        return None

            info = await asyncio.to_thread(_extract_single_meta)
            if info and info.get("id"):
                vid_id = info["id"]
                dur_sec = int(info.get("duration") or 0)
                mins, secs = divmod(dur_sec, 60)
                hrs, mins = divmod(mins, 60)
                dur_str = f"{hrs}:{mins:02d}:{secs:02d}" if hrs else f"{mins}:{secs:02d}"
                thumbs = info.get("thumbnails") or [{}]
                thumb_url = (
                    (thumbs[-1].get("url") if thumbs else None)
                    or f"https://i.ytimg.com/vi/{vid_id}/hqdefault.jpg"
                ).split("?")[0]
                track = Track(
                    id=vid_id,
                    channel_name=info.get("channel") or info.get("uploader") or "",
                    duration=dur_str,
                    duration_sec=dur_sec,
                    message_id=m_id,
                    title=(info.get("title") or "Unknown")[:64],
                    thumbnail=thumb_url,
                    url=f"https://www.youtube.com/watch?v={vid_id}",
                    view_count="",
                    video=video,
                )
                self._metadata_cache[cache_key] = (now, replace(track, message_id=0))
                if len(self._metadata_cache) > self._cache_max:
                    self._metadata_cache.popitem(last=False)
                record_metric("search_ms", (time.perf_counter() - t0) * 1000.0)
                return track

        try:
            _search = VideosSearch(query, limit=1, with_live=False)
            results = await _search.next()
        except Exception:
            return None
        if results and results["result"]:
            data = results["result"][0]
            track = Track(
                id=data.get("id"),
                channel_name=data.get("channel", {}).get("name"),
                duration=data.get("duration"),
                duration_sec=utils.to_seconds(data.get("duration")),
                message_id=m_id,
                title=data.get("title")[:25],
                thumbnail=data.get("thumbnails", [{}])[-1].get("url").split("?")[0],
                url=data.get("link"),
                view_count=data.get("viewCount", {}).get("short"),
                video=video,
            )
            self._metadata_cache[cache_key] = (now, replace(track, message_id=0))
            if len(self._metadata_cache) > self._cache_max:
                self._metadata_cache.popitem(last=False)
            record_metric("search_ms", (time.perf_counter() - t0) * 1000.0)
            return track
        return None

    async def search_related_candidates(
        self,
        video_id: str = "",
        title: str = "",
        channel_name: str | None = None,
        exclude_ids: set[str] | None = None,
        exclude_titles: set[str] | None = None,
        m_id: int = 0,
        video: bool = False,
        max_candidates: int = 3,
    ) -> list[Track]:
        excluded_ids = set(exclude_ids or ())
        if video_id:
            excluded_ids.add(video_id)
        excluded_titles = set(exclude_titles or ())
        if title:
            raw_curr = re.sub(r"\s+", " ", title.strip().lower())
            if raw_curr:
                excluded_titles.add(raw_curr)
            norm_curr = self.normalize_title(title)
            if norm_curr:
                excluded_titles.add(norm_curr)

        curr_context = f"{title} {channel_name or ''}".strip()
        curr_mood = self.detect_mood(curr_context)
        curr_lang = self.detect_language(curr_context)
        curr_channel = (channel_name or "").strip().lower()
        curr_tokens = set(self.normalize_title(title).split()) - {
            "the", "a", "an", "of", "in", "on", "to", "for", "and", "song", "music", "mix"
        }

        candidates: list[tuple[Track, int]] = []
        seen_ids: set[str] = set()

        def _add_candidate(track: Track, rank_bonus: int) -> None:
            if not track.id or track.id in seen_ids or track.id in excluded_ids:
                return
            if self.is_duplicate_title(track.title or "", excluded_titles):
                return
            norm = self.normalize_title(track.title or "")
            seen_ids.add(track.id)

            cand_ctx = f"{track.title or ''} {track.channel_name or ''}".strip()
            cand_mood = self.detect_mood(cand_ctx)
            cand_lang = self.detect_language(cand_ctx)

            score = rank_bonus
            if curr_mood != "neutral":
                if cand_mood == curr_mood:
                    score += 50
                elif cand_mood == "neutral":
                    score += 10
                elif curr_mood == "sad" and cand_mood in ("party_upbeat", "romantic"):
                    score -= 45
                else:
                    score -= 25
            elif cand_mood == "neutral":
                score += 15

            if cand_lang == curr_lang:
                score += 20
            else:
                score -= 15

            cand_channel = (track.channel_name or "").strip().lower()
            if curr_channel and cand_channel and (
                curr_channel == cand_channel
                or curr_channel in cand_channel
                or cand_channel in curr_channel
            ):
                score += 25

            cand_tokens = set(norm.split())
            overlap = len(curr_tokens & cand_tokens)
            score += min(overlap * 3, 12)
            candidates.append((track, score))

        if video_id:
            rd_url = f"https://www.youtube.com/watch?v={video_id}&list=RD{video_id}"
            cookie = self.get_cookies()
            rd_opts: dict = {
                "quiet": True,
                "no_warnings": True,
                "extract_flat": True,
                "playlistend": 10,
                "socket_timeout": 3,
                "source_address": "0.0.0.0",
                "nocheckcertificate": True,
                "cookiefile": cookie,
            }
            if config.YTDLP_PROXY_URL:
                rd_opts["proxy"] = config.YTDLP_PROXY_URL

            def _fetch_rd():
                with yt_dlp.YoutubeDL(rd_opts) as ydl:
                    try:
                        return ydl.extract_info(rd_url, download=False)
                    except Exception:
                        return None

            try:
                rd_info = await asyncio.wait_for(asyncio.to_thread(_fetch_rd), timeout=3.5)
            except asyncio.TimeoutError:
                rd_info = None
            for idx, entry in enumerate((rd_info or {}).get("entries") or []):
                if not entry:
                    continue
                eid = entry.get("id")
                etitle = entry.get("title") or ""
                edur = entry.get("duration")
                if not eid or eid in excluded_ids or entry.get("is_live"):
                    continue
                if not isinstance(edur, (int, float)) or edur <= 0 or edur > config.DURATION_LIMIT:
                    continue
                dur_sec = int(edur)
                mins, secs = divmod(dur_sec, 60)
                hrs, mins = divmod(mins, 60)
                dur_str = f"{hrs}:{mins:02d}:{secs:02d}" if hrs else f"{mins}:{secs:02d}"
                thumbs = entry.get("thumbnails") or [{}]
                thumb_url = (thumbs[-1].get("url") or f"https://i.ytimg.com/vi/{eid}/hqdefault.jpg").split("?")[0]
                _add_candidate(
                    Track(
                        id=eid,
                        channel_name=entry.get("channel") or entry.get("uploader") or "",
                        duration=dur_str,
                        duration_sec=dur_sec,
                        message_id=m_id,
                        title=etitle[:25],
                        thumbnail=thumb_url,
                        url=f"https://www.youtube.com/watch?v={eid}",
                        view_count="",
                        video=video,
                    ),
                    rank_bonus=max(0, 8 - idx // 2),
                )

        if len(candidates) < 2:
            queries = []
            clean_title = self.normalize_title(title) or (title or "").strip()
            clean_channel = (channel_name or "").strip()
            mood_label = curr_mood.replace("_", " ") if curr_mood != "neutral" else "mix"
            if curr_mood != "neutral" and clean_channel:
                queries.append(f"{clean_channel} {mood_label} songs")
            if curr_mood != "neutral" and clean_title:
                queries.append(f"{clean_title} {mood_label} songs")
            if not queries:
                if clean_channel:
                    queries.append(f"{clean_channel} mix")
                if clean_title:
                    queries.append(f"{clean_title} mix")
            if not queries:
                raw_q = (title or "").strip()
                queries.append(f"{raw_q} song" if raw_q else "trending music mix")

            async def _run_search(q: str):
                _search = VideosSearch(q, limit=10, with_live=False)
                return await _search.next()

            if queries:
                try:
                    batch_results = await asyncio.wait_for(
                        asyncio.gather(
                            *[_run_search(q) for q in queries[:2]],
                            return_exceptions=True,
                        ),
                        timeout=3.5,
                    )
                except asyncio.TimeoutError:
                    batch_results = []

                for results in batch_results:
                    if isinstance(results, Exception) or not isinstance(results, dict):
                        continue
                    for data in results.get("result", []):
                        vid_id = data.get("id")
                        dur_str = data.get("duration")
                        raw_title = data.get("title") or ""
                        if not vid_id or vid_id in excluded_ids or not dur_str:
                            continue
                        try:
                            dur_sec = utils.to_seconds(dur_str)
                        except Exception:
                            continue
                        if dur_sec <= 0 or dur_sec > config.DURATION_LIMIT:
                            continue
                        thumbs = data.get("thumbnails") or [{}]
                        thumb_url = (thumbs[-1].get("url") or "").split("?")[0]
                        _add_candidate(
                            Track(
                                id=vid_id,
                                channel_name=data.get("channel", {}).get("name"),
                                duration=dur_str,
                                duration_sec=dur_sec,
                                message_id=m_id,
                                title=raw_title[:25],
                                thumbnail=thumb_url,
                                url=data.get("link"),
                                view_count=data.get("viewCount", {}).get("short"),
                                video=video,
                            ),
                            rank_bonus=0,
                        )

        if not candidates:
            return []

        ordered = sorted(candidates, key=lambda item: item[1], reverse=True)
        best_track, best_score = ordered[0]
        best_ctx = f"{best_track.title or ''} {best_track.channel_name or ''}"
        logger.info(
            "autoplay_pick id=%s title=%r mood=%s->%s lang=%s->%s score=%d pool=%d",
            best_track.id,
            best_track.title,
            curr_mood,
            self.detect_mood(best_ctx),
            curr_lang,
            self.detect_language(best_ctx),
            best_score,
            len(ordered),
        )
        return [t for t, _ in ordered[:max(1, max_candidates)]]

    async def search_related(
        self,
        video_id: str = "",
        title: str = "",
        channel_name: str | None = None,
        exclude_ids: set[str] | None = None,
        exclude_titles: set[str] | None = None,
        m_id: int = 0,
        video: bool = False,
    ) -> Track | None:
        cands = await self.search_related_candidates(
            video_id=video_id,
            title=title,
            channel_name=channel_name,
            exclude_ids=exclude_ids,
            exclude_titles=exclude_titles,
            m_id=m_id,
            video=video,
            max_candidates=1,
        )
        return cands[0] if cands else None

    async def playlist(self, limit: int, user: str, url: str, video: bool) -> list[Track | None]:
        tracks = []
        try:
            plist = await Playlist.get(url)
            for data in plist["videos"][:limit]:
                track = Track(
                    id=data.get("id"),
                    channel_name=data.get("channel", {}).get("name", ""),
                    duration=data.get("duration"),
                    duration_sec=utils.to_seconds(data.get("duration")),
                    title=data.get("title")[:25],
                    thumbnail=data.get("thumbnails")[-1].get("url").split("?")[0],
                    url=data.get("link").split("&list=")[0],
                    user=user,
                    view_count="",
                    video=video,
                )
                tracks.append(track)
        except Exception:
            pass
        return tracks

    def _prune_failed_cooldowns(self, now: float | None = None) -> float:
        cur = time.monotonic() if now is None else now
        expired = [vid for vid, (exp, _, _) in self._failed_track_cooldown.items() if cur >= exp]
        for vid in expired:
            self._failed_track_cooldown.pop(vid, None)
        while len(self._failed_track_cooldown) > 512:
            self._failed_track_cooldown.pop(next(iter(self._failed_track_cooldown)), None)
        return cur

    def record_track_failure(self, video_id: str, reason: str = "download_failed") -> float:
        if not video_id:
            return 0.0
        now = self._prune_failed_cooldowns()
        prev = self._failed_track_cooldown.get(video_id)
        fails = (prev[2] + 1) if prev else 1
        ttl = min(900.0, float(self.FAILED_TRACK_COOLDOWN_SEC) * min(fails, 3))
        safe_reason = re.sub(r"[^a-z0-9_]+", "_", (reason or "download_failed").lower()).strip("_") or "download_failed"
        self._failed_track_cooldown[video_id] = (now + ttl, safe_reason, fails)
        logger.info(
            "track_cooldown set id=%s reason=%s fails=%d ttl=%.0fs",
            video_id,
            safe_reason,
            fails,
            ttl,
        )
        return ttl

    def clear_track_failure(self, video_id: str) -> None:
        if video_id:
            self._failed_track_cooldown.pop(video_id, None)

    def is_track_in_cooldown(self, video_id: str) -> bool:
        if not video_id:
            return False
        self._prune_failed_cooldowns()
        return video_id in self._failed_track_cooldown

    def get_cooldown_ids(self) -> set[str]:
        self._prune_failed_cooldowns()
        return set(self._failed_track_cooldown.keys())

    def _find_cached_file(self, video_id: str, video: bool) -> str | None:
        exts = ("mp4",) if video else ("webm", "opus", "m4a", "mp3")
        for ext in exts:
            candidate = f"downloads/{video_id}.{ext}"
            try:
                p = Path(candidate)
                if p.is_file() and p.stat().st_size > 10240:
                    return candidate
            except OSError:
                pass
        return None

    def _cleanup_partial_downloads(self, video_id: str, *, video: bool | None = None) -> None:
        if not video_id:
            return
        if video is not None:
            sibling = self._inflight_downloads.get((video_id, not video))
            if sibling is not None and not sibling.done():
                return
        dl_dir = Path("downloads")
        if not dl_dir.is_dir():
            return
        try:
            from violetmusic import anon
        except Exception:
            anon = None
        for p in dl_dir.glob(f"{video_id}.*"):
            if not p.is_file():
                continue
            try:
                if anon and anon.is_file_in_use(str(p)):
                    continue
                os.remove(p)
            except OSError:
                pass

    def _probe_audio_sync(self, source_path: str) -> tuple[str, int, int] | None:
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=codec_name,sample_rate,channels",
            "-of",
            "csv=p=0",
            source_path,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
            if proc.returncode != 0 or not proc.stdout:
                return None
            parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
            if len(parts) < 3:
                return None
            return parts[0].lower(), int(parts[1]), int(parts[2])
        except Exception:
            return None

    @staticmethod
    def _yt_extractor_args(cookie: str | None) -> dict:
        if cookie:
            return {
                "youtube": {
                    "player_client": ["tv", "web_safari", "default"],
                    "skip": ["dash", "translated_subs"],
                }
            }
        return {
            "youtube": {
                "player_client": ["android_vr", "default", "web_safari"],
                "skip": ["dash", "hls", "translated_subs"],
            }
        }

    @staticmethod
    def _yt_fallback_extractor_args(cookie: str | None) -> dict:
        yt_clients = (
            ["tv", "web_safari", "web", "default"]
            if cookie
            else ["default", "web_safari", "tv"]
        )
        return {
            "youtube": {
                "player_client": yt_clients,
                "skip": ["translated_subs"],
            }
        }

    @staticmethod
    def _yt_alt_extractor_args(cookie: str | None) -> dict:
        yt_clients = (
            ["mweb", "android_vr", "default"]
            if cookie
            else ["tv", "mweb", "default"]
        )
        return {
            "youtube": {
                "player_client": yt_clients,
                "skip": ["translated_subs"],
            }
        }

    @staticmethod
    def _yt_format_selector(video: bool, broad: bool = False) -> str:
        if video:
            if broad:
                return "(bestvideo[height<=?720]+bestaudio)/best[height<=?720]/best[acodec!*=iamf]/best"
            return "(bestvideo[height<=?720][width<=?1280][ext=mp4])+(bestaudio)/best[height<=?720]/best"
        if broad:
            return "bestaudio[acodec!*=iamf]/bestaudio/bestaudio*/best[acodec!*=iamf]/best"
        return "bestaudio[ext=webm][acodec=opus]/bestaudio[acodec=opus]/bestaudio[ext=m4a]/bestaudio[acodec!*=iamf]/bestaudio/bestaudio*/best[acodec!*=iamf]/best"

    @staticmethod
    def _is_format_unavailable_error(err: BaseException) -> bool:
        msg = str(err).lower()
        return (
            "requested format is not available" in msg
            or "no video formats found" in msg
            or ("format" in msg and "not available" in msg)
        )

    @staticmethod
    def _is_http_403_error(err: BaseException) -> bool:
        msg = str(err).lower()
        return (
            "http error 403" in msg
            or "403: forbidden" in msg
            or "403 forbidden" in msg
        )

    @staticmethod
    def _is_transient_error(err: BaseException) -> bool:
        msg = str(err).lower()
        return any(
            tok in msg
            for tok in (
                "timed out",
                "timeout",
                "connection reset",
                "connection aborted",
                "temporary failure",
                "http error 429",
                "http error 5",
                "incomplete read",
                "eof occurred",
            )
        )

    @staticmethod
    def _is_permanent_error(err: BaseException) -> bool:
        msg = str(err).lower()
        return any(
            tok in msg
            for tok in (
                "private video",
                "video unavailable",
                "members-only",
                "has been removed by the uploader",
                "copyright",
                "sign in to confirm your age",
            )
        )

    @classmethod
    def _classify_ydl_error(cls, err: BaseException) -> str:
        if cls._is_http_403_error(err):
            return "http_403"
        if cls._is_format_unavailable_error(err):
            return "format_unavailable"
        if cls._is_permanent_error(err):
            return "permanent_unavailable"
        if cls._is_transient_error(err):
            return "transient_network"
        return "extractor_error"

    def _build_fallback_ydl_opts(self, ydl_opts: dict, *, video: bool, cookie: str | None) -> dict:
        return {
            **ydl_opts,
            "cachedir": False,
            "format": self._yt_format_selector(video, broad=True),
            "extractor_args": self._yt_fallback_extractor_args(cookie),
        }

    def _yt_recovery_attempts(
        self, ydl_opts: dict, *, video: bool, cookie: str | None
    ) -> list[tuple[str, dict]]:
        return [
            (
                "primary",
                ydl_opts,
            ),
            (
                "broad_dash",
                self._build_fallback_ydl_opts(ydl_opts, video=video, cookie=cookie),
            ),
            (
                "alt_client",
                {
                    **ydl_opts,
                    "cachedir": False,
                    "format": self._yt_format_selector(video, broad=True),
                    "extractor_args": self._yt_alt_extractor_args(cookie),
                },
            ),
        ]

    def _run_ydl_with_recovery(
        self,
        ydl_opts: dict,
        *,
        url: str,
        video_id: str,
        download: bool,
        video: bool,
        cookie: str | None,
        consume_fn,
        status_out: dict | None = None,
    ):
        attempts = self._yt_recovery_attempts(ydl_opts, video=video, cookie=cookie)
        total_attempts = len(attempts)
        for idx, (label, attempt_opts) in enumerate(attempts):
            attempt_no = idx + 1
            if idx > 0 and download:
                self._cleanup_partial_downloads(video_id, video=video)
            with yt_dlp.YoutubeDL(attempt_opts) as active_ydl:
                try:
                    info = active_ydl.extract_info(url, download=download)
                    result = consume_fn(active_ydl, info)
                    if result:
                        if status_out is not None:
                            status_out["attempt"] = attempt_no
                            status_out["label"] = label
                        return result
                    if idx + 1 < total_attempts:
                        logger.warning(
                            "yt-dlp %s attempt=%d/%d (%s) returned empty result for %s; trying next strategy",
                            "download" if download else "stream",
                            attempt_no,
                            total_attempts,
                            label,
                            video_id,
                        )
                        continue
                    if status_out is not None:
                        status_out["reason"] = "empty_output"
                    return None
                except (DownloadError, ExtractorError) as dl_err:
                    reason = self._classify_ydl_error(dl_err)
                    if status_out is not None:
                        status_out["reason"] = reason
                    has_next = (idx + 1 < total_attempts) and reason in (
                        "http_403",
                        "format_unavailable",
                        "transient_network",
                    )
                    if has_next:
                        clients = (
                            attempt_opts.get("extractor_args", {})
                            .get("youtube", {})
                            .get("player_client")
                        )
                        logger.warning(
                            "yt-dlp %s %s for %s (attempt=%d/%d label=%s clients=%s cookie=%s proxy=%s): %s; retrying with fresh extraction",
                            "download" if download else "stream",
                            reason,
                            video_id,
                            attempt_no,
                            total_attempts,
                            label,
                            clients,
                            bool(cookie),
                            bool(config.YTDLP_PROXY_URL),
                            sanitize_error(dl_err),
                        )
                        if reason in ("http_403", "transient_network") and self.RETRY_BACKOFF_BASE_SEC > 0:
                            time.sleep(min(1.0, float(self.RETRY_BACKOFF_BASE_SEC) * (2 ** idx)))
                        continue
                    logger.warning(
                        "yt-dlp %s failed for %s (attempt=%d/%d label=%s reason=%s cookie=%s proxy=%s): %s",
                        "download" if download else "stream",
                        video_id,
                        attempt_no,
                        total_attempts,
                        label,
                        reason,
                        bool(cookie),
                        bool(config.YTDLP_PROXY_URL),
                        sanitize_error(dl_err),
                    )
                    if download:
                        self._cleanup_partial_downloads(video_id, video=video)
                    return None
                except Exception as ex:
                    if status_out is not None:
                        status_out["reason"] = "unexpected_error"
                    logger.warning(
                        "yt-dlp %s unexpected error for %s (attempt=%d/%d label=%s): %s",
                        "download" if download else "stream",
                        video_id,
                        attempt_no,
                        total_attempts,
                        label,
                        sanitize_error(ex),
                    )
                    if download:
                        self._cleanup_partial_downloads(video_id, video=video)
                    return None
        return None

    @staticmethod
    def get_eq_profile(title: str = "", artist: str = "") -> tuple[str, list[str]]:
        mood = YouTube.detect_mood(f"{title} {artist}".strip())
        smooth_vocal_chain = (
            "volume=-1.5dB",
            "highpass=f=32",
            f"aresample={config.AUDIO_SAMPLE_RATE}",
            "bass=g=0.5:f=95:w=0.65",
            "treble=g=-1.2:f=5000:w=0.7",
            "dynaudnorm=f=250:g=31:p=0.75:m=3.5:c=1",
            "alimiter=limit=0.812:attack=5:release=50",
        )
        profiles: dict[str, tuple[str, ...]] = {
            "sad": smooth_vocal_chain,
            "romantic": smooth_vocal_chain,
            "chill_lofi": smooth_vocal_chain,
            "party_upbeat": smooth_vocal_chain,
            "neutral": smooth_vocal_chain,
        }
        return mood, list(profiles.get(mood, smooth_vocal_chain))

    def _extract_audio_sync(
        self,
        source_path: str,
        video_id: str,
        title: str = "",
        artist: str = "",
    ) -> str | None:
        from violetmusic.helpers._media_cache import CACHE_AUDIO_DIR

        CACHE_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        out_path = CACHE_AUDIO_DIR / f"{video_id}.m4a"
        tmp_path = CACHE_AUDIO_DIR / f"{video_id}.tmp.m4a"

        try:
            src_resolved = Path(source_path).resolve()
            out_resolved = out_path.resolve()
        except OSError:
            src_resolved = None
            out_resolved = None

        if out_path.is_file() and out_path.stat().st_size > 10240:
            if src_resolved and out_resolved and src_resolved != out_resolved:
                try:
                    from violetmusic import anon

                    if not anon.is_file_in_use(source_path) and os.path.isfile(source_path):
                        os.remove(source_path)
                except OSError:
                    pass
            return str(out_path)

        can_stream_copy = False
        if not config.AUDIO_PEAK_PROTECT and not config.AUDIO_VIBE_ENHANCE:
            probe = self._probe_audio_sync(source_path)
            can_stream_copy = (
                probe is not None
                and probe[0] == "aac"
                and probe[1] == config.AUDIO_SAMPLE_RATE
                and probe[2] == config.AUDIO_CHANNELS
            )

        mood, mood_filters = self.get_eq_profile(title, artist)

        def _build_transcode_cmd(with_filters: bool) -> list[str]:
            base = [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-threads",
                "1",
                "-filter_threads",
                "1",
                "-i",
                source_path,
                "-vn",
                "-sn",
                "-dn",
                "-map_metadata",
                "-1",
                "-c:a",
                "aac",
                "-b:a",
                config.AUDIO_BITRATE,
                "-ar",
                str(config.AUDIO_SAMPLE_RATE),
                "-ac",
                str(config.AUDIO_CHANNELS),
                "-movflags",
                "+faststart",
            ]
            if with_filters:
                filters = []
                if config.AUDIO_VIBE_ENHANCE:
                    filters.extend(
                        f
                        for f in mood_filters
                        if not f.startswith(("equalizer=", "loudnorm=", "alimiter=", "aresample="))
                    )
                if config.AUDIO_VIBE_ENHANCE or config.AUDIO_PEAK_PROTECT:
                    aresample_filter = f"aresample={config.AUDIO_SAMPLE_RATE}"
                    if "highpass=f=32" in filters:
                        hp_idx = filters.index("highpass=f=32")
                        filters.insert(hp_idx + 1, aresample_filter)
                    else:
                        filters.append(aresample_filter)
                    filters.append("alimiter=limit=0.812:attack=5:release=50")
                if filters:
                    base.extend(["-af", ",".join(filters)])
            base.append(str(tmp_path))
            return base

        if can_stream_copy:
            cmd = [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-i",
                source_path,
                "-vn",
                "-c:a",
                "copy",
                str(tmp_path),
            ]
            has_filters = False
        else:
            has_filters = config.AUDIO_VIBE_ENHANCE or config.AUDIO_PEAK_PROTECT
            if config.AUDIO_VIBE_ENHANCE:
                logger.info(
                    "Adaptive EQ [%s] for %s (%r)",
                    mood,
                    video_id,
                    title or "unknown",
                )
            cmd = _build_transcode_cmd(with_filters=has_filters)

        extracted_ok = False
        inc_ffmpeg()
        try:
            with _FFMPEG_MASTERING_LOCK:
                proc = _run_ffmpeg_throttled(cmd, timeout=120)
                if (proc.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0) and has_filters:
                    if proc.stderr:
                        logger.debug(
                            "FFmpeg filter chain failed for %s, retrying plain AAC: %s",
                            video_id,
                            sanitize_error(proc.stderr.strip()),
                        )
                    if tmp_path.exists():
                        try:
                            os.remove(tmp_path)
                        except OSError:
                            pass
                    proc = _run_ffmpeg_throttled(
                        _build_transcode_cmd(with_filters=False),
                        timeout=120,
                    )

            if proc.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
                os.replace(tmp_path, out_path)
                extracted_ok = True
                return str(out_path)
            if proc.stderr:
                last_line = proc.stderr.strip().splitlines()[-1]
                logger.warning(
                    "FFmpeg audio extraction failed for %s (code %s): %s",
                    video_id,
                    proc.returncode,
                    sanitize_error(last_line),
                )
        except Exception as ex:
            logger.warning("FFmpeg audio extraction failed for %s: %s", video_id, sanitize_error(ex))
        finally:
            dec_ffmpeg()
            if tmp_path.exists():
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            if extracted_ok:
                try:
                    from violetmusic import anon

                    if (
                        Path(source_path).resolve() != out_path.resolve()
                        and not anon.is_file_in_use(source_path)
                    ):
                        os.remove(source_path)
                except OSError:
                    pass
        return None

    async def _extract_audio(
        self,
        source_path: str,
        video_id: str,
        title: str = "",
        artist: str = "",
        priority: int = PRIORITY_HIGH,
    ) -> str | None:
        task = self._inflight_extractions.get(video_id)
        if task is None or task.done():
            async def _run_extract() -> str | None:
                if priority >= PRIORITY_LOW:
                    await wait_for_playback_idle(timeout=4.0)
                    await asyncio.sleep(0)
                async with MEDIA_SCHEDULER.slot(priority=priority):
                    async with FFMPEG_TRANS_SEM:
                        return await asyncio.to_thread(
                            self._extract_audio_sync, source_path, video_id, title, artist
                        )

            task = asyncio.create_task(_run_extract())
            self._inflight_extractions[video_id] = task
            task.add_done_callback(
                lambda done_task, vid=video_id: (
                    self._inflight_extractions.pop(vid, None)
                    if self._inflight_extractions.get(vid) is done_task
                    else None
                )
            )
        return await asyncio.shield(task)

    @staticmethod
    def _is_stream_url_fresh(stream_url: str) -> bool:
        try:
            qs = parse_qs(urlparse(stream_url).query)
            exp_vals = qs.get("expire")
            if exp_vals and exp_vals[0].isdigit():
                return int(exp_vals[0]) - time.time() > 180
        except Exception:
            pass
        return True

    async def get_stream_url(
        self,
        video_id: str,
        video: bool = False,
        use_prefetch_sem: bool = False,
    ) -> str | None:
        t0 = time.perf_counter()
        cache_key = f"{video_id}:{'v' if video else 'a'}"
        cached = self._stream_url_cache.get(cache_key)
        if cached is not None:
            stream_url, _, _, _, ts = cached
            if time.time() - ts < self._stream_cache_ttl and self._is_stream_url_fresh(stream_url):
                self._stream_url_cache.move_to_end(cache_key)
                record_cache_hit()
                elapsed = (time.perf_counter() - t0) * 1000
                record_metric("resolve_ms", elapsed)
                logger.info("get_stream_url lru_hit (%s) in %.0fms", video_id, elapsed)
                return stream_url
            self._stream_url_cache.pop(cache_key, None)

        record_cache_miss()
        url = self.base + video_id
        cookie = self.get_cookies()
        opts: dict = {
            "quiet": True,
            "noplaylist": True,
            "skip_download": True,
            "no_warnings": True,
            "source_address": "0.0.0.0",
            "socket_timeout": 5,
            "extractor_retries": 1,
            "retries": 1,
            "nocheckcertificate": True,
            "cookiefile": cookie,
            "extractor_args": self._yt_extractor_args(cookie),
            "format": self._yt_format_selector(video),
        }
        if config.YTDLP_PROXY_URL:
            opts["proxy"] = config.YTDLP_PROXY_URL

        def _extract():
            def _parse_stream_info(_, info):
                if info:
                    s_url = info.get("url")
                    if s_url and s_url.startswith(("http://", "https://")):
                        return (
                            s_url,
                            info.get("title") or "",
                            str(info.get("duration") or ""),
                            info.get("channel") or info.get("uploader") or "",
                        )
                return None

            return self._run_ydl_with_recovery(
                opts,
                url=url,
                video_id=video_id,
                download=False,
                video=video,
                cookie=cookie,
                consume_fn=_parse_stream_info,
            )

        sem = PREFETCH_RESOLVE_SEM if use_prefetch_sem else INTERACTIVE_RESOLVE_SEM
        try:
            async with sem:
                extracted = await asyncio.wait_for(asyncio.to_thread(_extract), timeout=8.5)
        except asyncio.TimeoutError:
            elapsed = (time.perf_counter() - t0) * 1000
            logger.warning("get_stream_url timed out after %.0fms for %s", elapsed, video_id)
            return None

        stream_url = None
        if extracted:
            stream_url, title, dur, ch = extracted
            self._stream_url_cache[cache_key] = (stream_url, title, dur, ch, time.time())
            if len(self._stream_url_cache) > self._stream_cache_max:
                self._stream_url_cache.popitem(last=False)

        elapsed = (time.perf_counter() - t0) * 1000
        if stream_url:
            record_metric("resolve_ms", elapsed)
        logger.info(
            "get_stream_url %s (%s) in %.0fms",
            "hit" if stream_url else "miss",
            video_id,
            elapsed,
        )
        return stream_url

    def schedule_background_cache(
        self, video_id: str, title: str = "", artist: str = ""
    ) -> None:
        async def _bg():
            try:
                await self.download(
                    video_id,
                    video=False,
                    title=title,
                    artist=artist,
                    use_prefetch_sem=True,
                )
            except asyncio.CancelledError:
                raise
            except Exception as ex:
                logger.debug("Background cache failed for %s: %s", video_id, sanitize_error(ex))

        spawn_tracked_task(_bg(), name=f"bg_cache:{video_id}")

    @staticmethod
    def _is_progressive_container_ready(file_path: str, ext: str) -> bool:
        norm_ext = (ext or "").lower().lstrip(".")
        if norm_ext not in ("webm", "opus", "ogg"):
            return False
        try:
            if not os.path.isfile(file_path) or os.path.getsize(file_path) < 262144:
                return False
            with open(file_path, "rb") as fp:
                header = fp.read(4)
            if norm_ext == "webm":
                if header != b"\x1a\x45\xdf\xa3":
                    return False
            elif header != b"OggS":
                return False
            proc = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", file_path, "-t", "1", "-f", "null", "-"],
                capture_output=True,
                timeout=0.3,
                check=False,
            )
            return proc.returncode == 0
        except Exception:
            return False

    def set_upload_state(self, video_id: str, state: str) -> None:
        if video_id:
            self._upload_states[video_id] = (state, time.time())

    def get_upload_state(self, video_id: str) -> str | None:
        entry = self._upload_states.get(video_id)
        return entry[0] if entry else None

    def is_upload_active(self, video_id: str, orphan_timeout: float = 1800.0) -> bool:
        if video_id in self._inflight_tg_uploads:
            entry = self._upload_states.get(video_id)
            if not entry or (time.time() - entry[1]) < orphan_timeout:
                return True
        entry = self._upload_states.get(video_id)
        if not entry:
            return False
        state, updated_at = entry
        if state in ("UPLOAD_PENDING", "UPLOADING", "RETRY_PENDING"):
            return (time.time() - updated_at) < orphan_timeout
        return False

    def is_path_upload_active(
        self, file_path: str | Path, orphan_timeout: float = 1800.0
    ) -> bool:
        video_id = Path(file_path).name.split(".", 1)[0]
        return self.is_upload_active(video_id, orphan_timeout=orphan_timeout)

    def mark_disk_expired(self, video_id: str) -> None:
        if video_id in self._upload_states:
            state, _ = self._upload_states[video_id]
            if state in ("DOWNLOADED", "TG_CACHED", "UPLOAD_FAILED"):
                self.set_upload_state(video_id, "DISK_EXPIRED")

    async def search_assistant_storage_channel(
        self,
        video_id: str,
        title: str = "",
        duration: int = 0,
    ) -> str | None:
        storage_chat_id = config.get_storage_chat_id()
        if not storage_chat_id or not video_id:
            return None
        now_mono = time.monotonic()
        neg_until = self._assistant_neg_cache.get(video_id, 0.0)
        if now_mono < neg_until:
            return None

        from pyrogram import errors as pyro_errors
        from violetmusic import userbot
        from violetmusic.helpers._media_cache import (
            CACHE_AUDIO_DIR,
            save_tg_cached_audio,
        )

        ub = userbot.clients[0] if getattr(userbot, "clients", None) else getattr(userbot, "one", None)
        if ub is None or not hasattr(ub, "search_messages"):
            return None

        queries = [f"#vid_{video_id}"]
        if title:
            queries.append(title[:40])

        matched_msg = None
        try:
            for q in queries:
                async for msg in ub.search_messages(storage_chat_id, query=q, limit=3):
                    audio_obj = getattr(msg, "audio", None)
                    if not audio_obj:
                        continue
                    caption = (getattr(msg, "caption", None) or "")
                    if f"#vid_{video_id}" in caption or video_id in caption or (title and title[:20].lower() in (getattr(audio_obj, "title", "") or "").lower()):
                        matched_msg = msg
                        break
                if matched_msg is not None:
                    break
        except pyro_errors.FloodWait as fw:
            wait_sec = min(float(getattr(fw, "value", 30) or 30), 300.0)
            self._assistant_neg_cache[video_id] = time.monotonic() + wait_sec
            logger.debug("Assistant storage search FloodWait (%ss) for %s", wait_sec, video_id)
            return None
        except (pyro_errors.ChannelPrivate, pyro_errors.ChatAdminRequired) as ex:
            self._assistant_neg_cache[video_id] = time.monotonic() + 300.0
            logger.debug("Assistant storage channel inaccessible for %s: %s", video_id, sanitize_error(ex))
            return None
        except Exception as ex:
            logger.debug("Assistant storage search error for %s: %s", video_id, sanitize_error(ex))
            return None

        if not matched_msg:
            now_mono = time.monotonic()
            if len(self._assistant_neg_cache) > 512:
                expired = [k for k, exp in self._assistant_neg_cache.items() if exp <= now_mono]
                for k in expired:
                    self._assistant_neg_cache.pop(k, None)
            self._assistant_neg_cache[video_id] = now_mono + 1800.0
            return None

        CACHE_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        audio_obj = getattr(matched_msg, "audio", None)
        audio_mime = (getattr(audio_obj, "mime_type", None) or "").lower()
        audio_fname = (getattr(audio_obj, "file_name", None) or "").lower()
        ext = ".opus" if ("opus" in audio_mime or audio_fname.endswith(".opus")) else ".m4a"
        target_path = CACHE_AUDIO_DIR / f"{video_id}{ext}"
        from violetmusic.helpers._media_cache import cleanup_partial_media_file
        try:
            downloaded = await asyncio.wait_for(
                ub.download_media(matched_msg, file_name=str(target_path)),
                timeout=4.5,
            )
            if downloaded and os.path.isfile(downloaded) and os.path.getsize(downloaded) > 10240:
                await save_tg_cached_audio(
                    video_id=video_id,
                    tg_file_id=getattr(audio_obj, "file_id", "") or "",
                    tg_chat_id=matched_msg.chat.id,
                    tg_message_id=matched_msg.id,
                    title=(getattr(audio_obj, "title", None) or title or "Unknown")[:64],
                    duration=int(getattr(audio_obj, "duration", 0) or duration or 0),
                    media_type=getattr(audio_obj, "mime_type", None) or ("audio/opus" if ext == ".opus" else "audio/mp4"),
                )
                logger.info("assistant_storage_hit ok id=%s msg_id=%s", video_id, matched_msg.id)
                return str(downloaded)
        except asyncio.TimeoutError:
            await asyncio.to_thread(cleanup_partial_media_file, target_path)
            logger.debug("Assistant storage download timed out for %s", video_id)
        except asyncio.CancelledError:
            await asyncio.to_thread(cleanup_partial_media_file, target_path)
            raise
        except Exception as ex:
            await asyncio.to_thread(cleanup_partial_media_file, target_path)
            logger.debug("Assistant storage download failed for %s: %s", video_id, sanitize_error(ex))
        return None

    def schedule_tg_upload(
        self,
        video_id: str,
        file_path: str,
        title: str = "",
        duration: int = 0,
        uploader: str = "",
    ) -> None:
        storage_chat_id = config.get_storage_chat_id()
        if (
            not storage_chat_id
            or not video_id
            or not file_path
            or video_id in self._inflight_tg_uploads
            or not os.path.isfile(file_path)
        ):
            return
        self._inflight_tg_uploads.add(video_id)
        self.set_upload_state(video_id, "UPLOAD_PENDING")
        set_pending_uploads(len(self._inflight_tg_uploads))

        async def _upload() -> None:
            from pyrogram import errors as pyro_errors
            from violetmusic import app
            from violetmusic.helpers._media_cache import (
                get_tg_cached_audio,
                save_tg_cached_audio,
            )

            max_attempts = 3
            try:
                existing = await get_tg_cached_audio(video_id)
                if existing and existing.get("tg_file_id"):
                    self.set_upload_state(video_id, "TG_CACHED")
                    return

                safe_title = (title or "Unknown")[:64]
                safe_uploader = (uploader or "Violet Music")[:48]
                caption = f"#vid_{video_id} | {safe_title} | {safe_uploader}"
                for attempt in range(1, max_attempts + 1):
                    if not os.path.isfile(file_path):
                        self.set_upload_state(video_id, "UPLOAD_FAILED")
                        record_upload_failure()
                        return
                    await wait_for_playback_idle(timeout=4.0)
                    await asyncio.sleep(0)
                    self.set_upload_state(video_id, "UPLOADING")
                    try:
                        async with get_tg_upload_sem():
                            await wait_for_playback_idle(timeout=4.0)
                            up_t0 = time.perf_counter()
                            msg = await app.send_audio(
                                chat_id=storage_chat_id,
                                audio=file_path,
                                file_name=os.path.basename(file_path),
                                title=safe_title,
                                duration=int(duration or 0),
                                performer=safe_uploader,
                                caption=caption,
                            )
                        audio_obj = getattr(msg, "audio", None)
                        if msg and audio_obj and getattr(audio_obj, "file_id", None):
                            default_mime = (
                                "audio/opus" if file_path.lower().endswith(".opus") else "audio/mp4"
                            )
                            await save_tg_cached_audio(
                                video_id=video_id,
                                tg_file_id=audio_obj.file_id,
                                tg_chat_id=msg.chat.id,
                                tg_message_id=msg.id,
                                title=safe_title,
                                duration=int(duration or 0),
                                media_type=getattr(audio_obj, "mime_type", None) or default_mime,
                            )
                            self.set_upload_state(video_id, "TG_CACHED")
                            record_upload_success()
                            elapsed_ms = (time.perf_counter() - up_t0) * 1000.0
                            logger.info(
                                "tg_cloud_upload ok id=%s msg_id=%s elapsed=%.0fms",
                                video_id,
                                msg.id,
                                elapsed_ms,
                            )
                            return
                        raise RuntimeError("Telegram send_audio returned no audio file_id")
                    except asyncio.CancelledError:
                        raise
                    except pyro_errors.FloodWait as fw:
                        delay = min(float(getattr(fw, "value", 5) or 5) + 1.0, 60.0)
                        if attempt < max_attempts:
                            self.set_upload_state(video_id, "RETRY_PENDING")
                            await asyncio.sleep(delay)
                            continue
                        self.set_upload_state(video_id, "UPLOAD_FAILED")
                        record_upload_failure()
                        logger.warning(
                            "tg_cloud_upload FloodWait exhausted for %s", video_id
                        )
                        return
                    except Exception as ex:
                        if attempt < max_attempts:
                            delay = min(2.0 ** attempt, 16.0)
                            self.set_upload_state(video_id, "RETRY_PENDING")
                            await asyncio.sleep(delay)
                            continue
                        self.set_upload_state(video_id, "UPLOAD_FAILED")
                        record_upload_failure()
                        logger.warning(
                            "tg_cloud_upload failed for %s after %d attempts: %s",
                            video_id,
                            max_attempts,
                            sanitize_error(ex),
                        )
                        return
            finally:
                self._inflight_tg_uploads.discard(video_id)
                set_pending_uploads(len(self._inflight_tg_uploads))

        spawn_tracked_task(_upload(), name=f"tg_upload:{video_id}")

    async def prepare_progressive_or_full(
        self,
        video_id: str,
        video: bool = False,
        title: str = "",
        artist: str = "",
        duration: int = 0,
        use_prefetch_sem: bool = False,
        priority: int | None = None,
    ) -> tuple[str | None, bool]:
        if not video:
            from violetmusic.helpers._media_cache import (
                find_cached_audio_on_disk,
                get_valid_cached_audio,
            )

            if disk_cached := find_cached_audio_on_disk(video_id):
                return disk_cached, False
            if cached_audio := await get_valid_cached_audio(f"{video_id}:audio"):
                return cached_audio, False
        elif cached := self._find_cached_file(video_id, video):
            return cached, False

        eff_priority = priority if priority is not None else (PRIORITY_LOW if use_prefetch_sem else PRIORITY_HIGH)
        full_path = await self.download(
            video_id,
            video=video,
            title=title,
            artist=artist,
            duration=duration,
            use_prefetch_sem=use_prefetch_sem,
            priority=eff_priority,
        )
        return full_path, False

    async def download(
        self,
        video_id: str,
        video: bool = False,
        title: str = "",
        artist: str = "",
        duration: int = 0,
        use_prefetch_sem: bool = False,
        priority: int | None = None,
    ) -> str | None:
        if not video:
            from violetmusic.helpers._media_cache import (
                find_cached_audio_on_disk,
                get_valid_cached_audio,
            )

            if disk_cached := find_cached_audio_on_disk(video_id):
                return disk_cached
            if cached_audio := await get_valid_cached_audio(f"{video_id}:audio"):
                return cached_audio
        elif cached := self._find_cached_file(video_id, video):
            return cached

        eff_priority = priority if priority is not None else (PRIORITY_LOW if use_prefetch_sem else PRIORITY_HIGH)
        key = (video_id, video)
        task = self._inflight_downloads.get(key)
        if task is None or task.done():
            task = asyncio.create_task(
                self._download_impl(
                    video_id,
                    video,
                    title=title,
                    artist=artist,
                    duration=duration,
                    use_prefetch_sem=use_prefetch_sem,
                    priority=eff_priority,
                )
            )
            self._inflight_downloads[key] = task
            task.add_done_callback(
                lambda done_task, k=key: (
                    self._inflight_downloads.pop(k, None)
                    if self._inflight_downloads.get(k) is done_task
                    else None
                )
            )

        return await asyncio.shield(task)

    async def _download_impl(
        self,
        video_id: str,
        video: bool = False,
        title: str = "",
        artist: str = "",
        duration: int = 0,
        use_prefetch_sem: bool = False,
        priority: int = PRIORITY_HIGH,
        ready_event: asyncio.Event | None = None,
        ready_info: dict | None = None,
    ) -> str | None:
        if not video:
            from violetmusic.helpers._media_cache import (
                CACHE_AUDIO_DIR,
                find_cached_audio_on_disk,
                get_valid_cached_audio,
                put_cached_audio,
            )

            if disk_cached := find_cached_audio_on_disk(video_id):
                return disk_cached
            if cached_audio := await get_valid_cached_audio(f"{video_id}:audio"):
                return cached_audio

        source_path: str | None = None
        if self.api:
            source_path = await self.api.download(video_id, video)

        if not source_path:
            source_path = self._find_cached_file(video_id, video)

        if not self._deno_logged:
            self._deno_logged = True
            logger.info("yt-dlp runtime check: deno_path=%s", shutil.which("deno") or "NOT_FOUND")

        t_start = time.perf_counter()
        metrics: dict = {
            "t_hook_init": None,
            "ydl_init_ms": 0.0,
            "extract_info_ms": 0.0,
            "t_first_dl": None,
            "t_finished": None,
            "dl_bytes": 0,
            "ext": "",
            "acodec": "",
            "last_probe_ts": 0.0,
        }

        if not source_path:
            url = self.base + video_id
            outtmpl = "downloads/%(id)s.%(ext)s"

            loop = asyncio.get_running_loop()

            def _progress_hook(d: dict) -> None:
                status = d.get("status")
                info_dict = d.get("info_dict") or {}
                if info_dict.get("ext"):
                    metrics["ext"] = info_dict["ext"]
                if info_dict.get("acodec"):
                    metrics["acodec"] = info_dict["acodec"]

                now = time.perf_counter()
                if status == "downloading":
                    if metrics["t_first_dl"] is None:
                        metrics["t_first_dl"] = now
                    dl_bytes = int(d.get("downloaded_bytes") or 0)
                    metrics["dl_bytes"] = max(metrics["dl_bytes"], dl_bytes)

                    if (
                        ready_event is not None
                        and ready_info is not None
                        and not ready_event.is_set()
                        and not video
                    ):
                        target_file = d.get("filename") or ""
                        elapsed_dl = now - metrics["t_first_dl"]
                        rate_bps = dl_bytes / max(elapsed_dl, 0.05)
                        cur_ext = (
                            metrics["ext"] or Path(target_file).suffix.lstrip(".")
                        ).lower()
                        if (
                            target_file
                            and cur_ext in ("webm", "opus", "ogg")
                            and dl_bytes >= 262144
                            and elapsed_dl >= 0.25
                            and rate_bps >= 24 * 1024
                            and (now - metrics["last_probe_ts"]) >= 0.4
                        ):
                            metrics["last_probe_ts"] = now
                            if self._is_progressive_container_ready(target_file, cur_ext):
                                ready_info["path"] = target_file
                                ready_info["progressive"] = True
                                loop.call_soon_threadsafe(ready_event.set)
                elif status == "finished":
                    if metrics["t_finished"] is None:
                        metrics["t_finished"] = now
                    metrics["dl_bytes"] = max(
                        metrics["dl_bytes"],
                        int(d.get("downloaded_bytes") or d.get("total_bytes") or 0),
                    )

            cookie = self.get_cookies()
            base_opts = {
                "outtmpl": outtmpl,
                "quiet": True,
                "noplaylist": True,
                "nopart": False,
                "updatetime": False,
                "source_address": "0.0.0.0",
                "socket_timeout": 6,
                "extractor_retries": 1,
                "retries": 1,
                "fragment_retries": 1,
                "concurrent_fragment_downloads": 1 if use_prefetch_sem else 4,
                "geo_bypass": True,
                "no_warnings": True,
                "no_color": True,
                "cachedir": False,
                "overwrites": True,
                "nocheckcertificate": True,
                "progress_hooks": [_progress_hook],
            }
            if cookie:
                base_opts["cookiefile"] = cookie
            if config.YTDLP_PROXY_URL:
                base_opts["proxy"] = config.YTDLP_PROXY_URL

            if video:
                ydl_opts = {
                    **base_opts,
                    "format": self._yt_format_selector(True),
                    "merge_output_format": "mp4",
                    "extractor_args": self._yt_extractor_args(cookie),
                }
            else:
                ydl_opts = {
                    **base_opts,
                    "format": self._yt_format_selector(False),
                    "extractor_args": self._yt_extractor_args(cookie),
                }

            extracted_meta: dict = {"title": title, "artist": artist, "duration": duration}
            dl_status: dict = {"reason": "extract_failed"}

            def _download():
                def _consume_info(active_ydl, info) -> str | None:
                    if not info:
                        return None
                    if not extracted_meta["title"]:
                        extracted_meta["title"] = info.get("title") or ""
                    if not extracted_meta["artist"]:
                        extracted_meta["artist"] = (
                            info.get("channel") or info.get("uploader") or ""
                        )
                    if not extracted_meta["duration"] and info.get("duration"):
                        extracted_meta["duration"] = int(info.get("duration") or 0)
                    if info.get("ext") and not metrics["ext"]:
                        metrics["ext"] = info["ext"]
                    if info.get("acodec") and not metrics["acodec"]:
                        metrics["acodec"] = info["acodec"]
                    prepared = active_ydl.prepare_filename(info)
                    try:
                        if prepared and Path(prepared).is_file() and Path(prepared).stat().st_size > 10240:
                            return prepared
                    except OSError:
                        pass
                    return None

                t_ydl_start = time.perf_counter()
                metrics["t_hook_init"] = t_ydl_start
                try:
                    downloaded_path = self._run_ydl_with_recovery(
                        ydl_opts,
                        url=url,
                        video_id=video_id,
                        download=True,
                        video=video,
                        cookie=cookie,
                        consume_fn=_consume_info,
                        status_out=dl_status,
                    )
                    if downloaded_path:
                        return downloaded_path
                finally:
                    metrics["extract_info_ms"] = (time.perf_counter() - t_ydl_start) * 1000.0
                if not video:
                    return find_cached_audio_on_disk(video_id)
                return self._find_cached_file(video_id, video)

            sem = PREFETCH_RESOLVE_SEM if use_prefetch_sem else INTERACTIVE_RESOLVE_SEM
            async with sem:
                source_path = await asyncio.to_thread(_download)
            title = extracted_meta["title"]
            artist = extracted_meta["artist"]
            duration = int(extracted_meta.get("duration") or duration or 0)

        if not source_path:
            self.record_track_failure(video_id, dl_status.get("reason") or "extract_failed")
            return None
        try:
            if not os.path.isfile(source_path) or os.path.getsize(source_path) <= 10240:
                self._cleanup_partial_downloads(video_id, video=video)
                self.record_track_failure(video_id, "partial_file")
                return None
        except OSError:
            self.record_track_failure(video_id, "partial_file")
            return None
        if video:
            self.clear_track_failure(video_id)
            return source_path

        final_path: str | None = None
        extracted = await self._extract_audio(
            source_path, video_id, title=title, artist=artist, priority=priority
        )
        if extracted and os.path.isfile(extracted) and os.path.getsize(extracted) > 10240:
            final_path = extracted
        else:
            logger.warning("Audio extraction failed validation for %s; rejecting partial/unplayable source", video_id)
            self._cleanup_partial_downloads(video_id, video=video)
            self.record_track_failure(video_id, "ffmpeg_failed")
            return None

        if final_path:
            self.clear_track_failure(video_id)
            if not self.is_upload_active(video_id):
                self.set_upload_state(video_id, "DOWNLOADED")
            await put_cached_audio(
                f"{video_id}:audio",
                video_id,
                final_path,
                ttl_days=config.CACHE_TTL_DAYS,
            )
            self.schedule_tg_upload(
                video_id=video_id,
                file_path=final_path,
                title=title,
                duration=duration,
                uploader=artist,
            )

        t_end = time.perf_counter()
        t_first = metrics["t_first_dl"] or metrics["t_finished"] or t_end
        t_hook_init = metrics["t_hook_init"] or t_start
        t_fin = metrics["t_finished"] or t_end
        ydl_init_ms = metrics["ydl_init_ms"]
        extract_info_ms = metrics["extract_info_ms"]
        first_hook_ms = max(0.0, (t_first - t_hook_init) * 1000.0)
        if first_hook_ms > 0:
            record_metric("cold_extract_ms", first_hook_ms)
        download_ms = max(0.0, (t_fin - t_first) * 1000.0)
        postprocess_ms = max(0.0, (t_end - t_fin) * 1000.0)
        try:
            final_bytes = (
                os.path.getsize(final_path)
                if final_path and os.path.isfile(final_path)
                else metrics["dl_bytes"]
            )
        except OSError:
            final_bytes = metrics["dl_bytes"]
        size_kb = final_bytes / 1024.0
        avg_kbps = (size_kb / max(download_ms / 1000.0, 0.001)) if download_ms > 0 else 0.0
        ext_label = metrics["ext"] or (Path(final_path).suffix.lstrip(".") if final_path else "unknown")
        acodec_label = metrics["acodec"] or "unknown"
        logger.info(
            "cold_dl_stats id=%s fmt=%s/%s ydl_init=%.0fms extract_info=%.0fms first_hook=%.0fms dl=%.0fms post=%.0fms size=%.1fKB speed=%.1fKB/s",
            video_id,
            ext_label,
            acodec_label,
            ydl_init_ms,
            extract_info_ms,
            first_hook_ms,
            download_ms,
            postprocess_ms,
            size_kb,
            avg_kbps,
        )
        return final_path
