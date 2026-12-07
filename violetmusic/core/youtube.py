# Licensed under the MIT License.
# Violet Music


import os
import re
import subprocess
import time
import yt_dlp
import random
import asyncio
import aiohttp
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path

from py_yt import Playlist, VideosSearch

from violetmusic import config, logger
from violetmusic.helpers import ExternalMediaApi, Track, utils


class YouTube:
    def __init__(self):
        self.api = None
        self.base = "https://www.youtube.com/watch?v="
        self.cookies = []
        self.checked = False
        self.cookie_dir = "violetmusic/cookies"
        self.warned = False
        self._inflight: dict[tuple[str, bool], asyncio.Task[str | None]] = {}
        self._inflight_extractions: dict[str, asyncio.Task[str | None]] = {}
        self._search_cache: OrderedDict[tuple[str, bool], tuple[float, Track]] = OrderedDict()
        self._cache_ttl = 3600
        self._cache_max = 512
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
                config.VIDEO_API_URL
            )

    def get_cookies(self):
        if not self.checked:
            if os.path.isdir(self.cookie_dir):
                for file in os.listdir(self.cookie_dir):
                    if file.endswith(".txt"):
                        self.cookies.append(f"{self.cookie_dir}/{file}")
            self.checked = True
        if not self.cookies:
            if not self.warned:
                self.warned = True
                logger.warning("Cookies are missing; downloads might fail.")
            return None
        return random.choice(self.cookies)

    async def save_cookies(self, urls: list[str]) -> None:
        logger.info("Saving cookies from urls...")
        async with aiohttp.ClientSession() as session:
            for url in urls:
                if not utils.validate_external_url(url):
                    logger.warning("Skipping invalid cookies URL: %s", url)
                    continue
                name = url.split("/")[-1]
                link = "https://batbin.me/raw/" + name
                if not utils.validate_external_url(link):
                    logger.warning("Skipping blocked cookies link: %s", link)
                    continue
                async with session.get(link) as resp:
                    resp.raise_for_status()
                    with open(f"{self.cookie_dir}/{name}.txt", "wb") as fw:
                        fw.write(await resp.read())
        logger.info(f"Cookies saved in {self.cookie_dir}.")

    def valid(self, url: str) -> bool:
        return bool(re.match(self.regex, url))

    def invalid(self, url: str) -> bool:
        return bool(re.match(self.iregex, url))

    async def search(self, query: str, m_id: int, video: bool = False) -> Track | None:
        cache_key = (query.strip().lower(), video)
        now = time.monotonic()
        cached = self._search_cache.get(cache_key)
        if cached is not None:
            ts, cached_track = cached
            if now - ts < self._cache_ttl:
                self._search_cache.move_to_end(cache_key)
                return replace(cached_track, message_id=m_id, file_path=None, user=None, time=0)
            self._search_cache.pop(cache_key, None)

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
            self._search_cache[cache_key] = (now, replace(track, message_id=0))
            if len(self._search_cache) > self._cache_max:
                self._search_cache.popitem(last=False)
            return track
        return None

    async def search_related(
        self,
        title: str,
        channel_name: str | None = None,
        exclude_ids: set[str] | None = None,
        m_id: int = 0,
        video: bool = False,
    ) -> Track | None:
        excluded = exclude_ids or set()
        queries = []
        clean_title = (title or "").strip()
        clean_channel = (channel_name or "").strip()
        if clean_title and clean_channel:
            queries.append(f"{clean_title} {clean_channel}")
        if clean_title:
            queries.append(f"{clean_title} similar song")
        if clean_channel:
            queries.append(f"{clean_channel} top songs")

        for query in queries:
            try:
                _search = VideosSearch(query, limit=8, with_live=False)
                results = await _search.next()
            except Exception:
                continue

            for data in (results or {}).get("result", []):
                vid_id = data.get("id")
                dur_str = data.get("duration")
                if not vid_id or vid_id in excluded or not dur_str:
                    continue
                try:
                    dur_sec = utils.to_seconds(dur_str)
                except Exception:
                    continue
                if dur_sec <= 0 or dur_sec > config.DURATION_LIMIT:
                    continue
                thumbs = data.get("thumbnails") or [{}]
                thumb_url = (thumbs[-1].get("url") or "").split("?")[0]
                return Track(
                    id=vid_id,
                    channel_name=data.get("channel", {}).get("name"),
                    duration=dur_str,
                    duration_sec=dur_sec,
                    message_id=m_id,
                    title=(data.get("title") or "Unknown")[:25],
                    thumbnail=thumb_url,
                    url=data.get("link"),
                    view_count=data.get("viewCount", {}).get("short"),
                    video=video,
                )
        return None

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

    def _find_cached_file(self, video_id: str, video: bool) -> str | None:
        exts = ("mp4",) if video else ("webm", "opus", "m4a", "mp3")
        for ext in exts:
            candidate = f"downloads/{video_id}.{ext}"
            if Path(candidate).exists():
                return candidate
        return None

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
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode != 0 or not proc.stdout:
                return None
            parts = [p.strip() for p in proc.stdout.strip().splitlines()[0].split(",")]
            if len(parts) < 3:
                return None
            return parts[0].lower(), int(parts[1]), int(parts[2])
        except Exception:
            return None

    def _extract_audio_sync(self, source_path: str, video_id: str) -> str | None:
        from violetmusic.helpers._media_cache import CACHE_AUDIO_DIR

        CACHE_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        out_path = CACHE_AUDIO_DIR / f"{video_id}.opus"
        tmp_path = CACHE_AUDIO_DIR / f"{video_id}.tmp.opus"

        probe = self._probe_audio_sync(source_path)
        can_stream_copy = (
            not config.AUDIO_PEAK_PROTECT
            and probe is not None
            and probe[0] == "opus"
            and probe[1] == config.AUDIO_SAMPLE_RATE
            and probe[2] == config.AUDIO_CHANNELS
        )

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
        else:
            cmd = [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-threads",
                "0",
                "-i",
                source_path,
                "-vn",
                "-ar",
                str(config.AUDIO_SAMPLE_RATE),
                "-ac",
                str(config.AUDIO_CHANNELS),
                "-c:a",
                "libopus",
                "-b:a",
                config.AUDIO_BITRATE,
                "-vbr",
                "on",
                "-compression_level",
                "5",
                "-application",
                "audio",
            ]
            if config.AUDIO_PEAK_PROTECT:
                cmd.extend(["-af", "alimiter=limit=0.95:attack=5:release=50"])
            cmd.append(str(tmp_path))

        extracted_ok = False
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
                os.replace(tmp_path, out_path)
                extracted_ok = True
                return str(out_path)
            if proc.stderr:
                logger.warning(
                    "FFmpeg audio extraction failed for %s (code %s): %s",
                    video_id,
                    proc.returncode,
                    proc.stderr.strip(),
                )
        except Exception as ex:
            logger.warning("FFmpeg audio extraction failed for %s: %s", video_id, ex)
        finally:
            if tmp_path.exists():
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            if extracted_ok:
                try:
                    if Path(source_path).resolve().parent != CACHE_AUDIO_DIR.resolve():
                        os.remove(source_path)
                except OSError:
                    pass
        return None

    async def _extract_audio(self, source_path: str, video_id: str) -> str | None:
        task = self._inflight_extractions.get(video_id)
        if task is None or task.done():
            task = asyncio.create_task(
                asyncio.to_thread(self._extract_audio_sync, source_path, video_id)
            )
            self._inflight_extractions[video_id] = task
            task.add_done_callback(
                lambda done_task, vid=video_id: (
                    self._inflight_extractions.pop(vid, None)
                    if self._inflight_extractions.get(vid) is done_task
                    else None
                )
            )
        return await asyncio.shield(task)

    async def download(self, video_id: str, video: bool = False) -> str | None:
        if not video:
            from violetmusic.helpers._media_cache import get_valid_cached_audio

            if cached_audio := await get_valid_cached_audio(f"{video_id}:audio"):
                return cached_audio
        elif cached := self._find_cached_file(video_id, video):
            return cached

        key = (video_id, video)
        task = self._inflight.get(key)
        if task is None or task.done():
            task = asyncio.create_task(self._download_impl(video_id, video))
            self._inflight[key] = task
            task.add_done_callback(
                lambda done_task, k=key: (
                    self._inflight.pop(k, None)
                    if self._inflight.get(k) is done_task
                    else None
                )
            )

        return await asyncio.shield(task)

    async def _download_impl(self, video_id: str, video: bool = False) -> str | None:
        if not video:
            from violetmusic.helpers._media_cache import (
                CACHE_AUDIO_DIR,
                get_valid_cached_audio,
                put_cached_audio,
            )

            if cached_audio := await get_valid_cached_audio(f"{video_id}:audio"):
                return cached_audio

        source_path: str | None = None
        if self.api:
            source_path = await self.api.download(video_id, video)

        if not source_path:
            source_path = self._find_cached_file(video_id, video)

        if not source_path:
            url = self.base + video_id
            ext = "mp4" if video else "webm"
            filename = f"downloads/{video_id}.{ext}"

            cookie = self.get_cookies()
            base_opts = {
                "outtmpl": "downloads/%(id)s.%(ext)s",
                "quiet": True,
                "noplaylist": True,
                "nopart": True,
                "updatetime": False,
                "socket_timeout": 10,
                "retries": 2,
                "fragment_retries": 2,
                "concurrent_fragment_downloads": 4,
                "geo_bypass": True,
                "no_warnings": True,
                "overwrites": False,
                "nocheckcertificate": True,
                "cookiefile": cookie,
            }
            if config.YTDLP_PROXY_URL:
                base_opts["proxy"] = config.YTDLP_PROXY_URL

            if video:
                ydl_opts = {
                    **base_opts,
                    "format": "(bestvideo[height<=?720][width<=?1280][ext=mp4])+(bestaudio)",
                    "merge_output_format": "mp4",
                }
            else:
                ydl_opts = {
                    **base_opts,
                    "format": "bestaudio[ext=webm][acodec=opus]/bestaudio[acodec=opus]/bestaudio[ext=m4a]/bestaudio/best",
                }

            def _download():
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    try:
                        info = ydl.extract_info(url, download=True)
                        if info:
                            prepared = ydl.prepare_filename(info)
                            if prepared and Path(prepared).exists():
                                return prepared
                    except (yt_dlp.utils.DownloadError, yt_dlp.utils.ExtractorError):
                        return None
                    except Exception as ex:
                        logger.warning("Download failed: %s", ex)
                        return None
                return filename if Path(filename).exists() else self._find_cached_file(video_id, video)

            source_path = await asyncio.to_thread(_download)

        if not source_path or video:
            return source_path

        extracted = await self._extract_audio(source_path, video_id)
        if extracted and os.path.isfile(extracted) and os.path.getsize(extracted) > 0:
            await put_cached_audio(
                f"{video_id}:audio",
                video_id,
                extracted,
                ttl_days=config.CACHE_TTL_DAYS,
            )
            return extracted

        if os.path.isfile(source_path) and os.path.getsize(source_path) > 0:
            return source_path
        return None
