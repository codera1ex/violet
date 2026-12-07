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

    def _extract_audio_sync(self, source_path: str, video_id: str) -> str | None:
        from violetmusic.helpers._media_cache import CACHE_AUDIO_DIR

        CACHE_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        out_path = CACHE_AUDIO_DIR / f"{video_id}.opus"
        tmp_path = CACHE_AUDIO_DIR / f"{video_id}.tmp.opus"
        cmd = [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-i",
            source_path,
            "-vn",
            "-c:a",
            "libopus",
            "-b:a",
            "128k",
            str(tmp_path),
        ]
        try:
            proc = subprocess.run(cmd, check=False)
            if proc.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
                os.replace(tmp_path, out_path)
                return str(out_path)
        except Exception as ex:
            logger.warning("FFmpeg audio extraction failed for %s: %s", video_id, ex)
        finally:
            if tmp_path.exists():
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
        return None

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
                "geo_bypass": True,
                "no_warnings": True,
                "overwrites": False,
                "nocheckcertificate": True,
                "cookiefile": cookie,
            }

            if video:
                ydl_opts = {
                    **base_opts,
                    "format": "(bestvideo[height<=?720][width<=?1280][ext=mp4])+(bestaudio)",
                    "merge_output_format": "mp4",
                }
            else:
                ydl_opts = {
                    **base_opts,
                    "format": "bestaudio[ext=webm][acodec=opus]/bestaudio",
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

        extracted = await asyncio.to_thread(self._extract_audio_sync, source_path, video_id)
        if extracted and os.path.isfile(extracted) and os.path.getsize(extracted) > 0:
            try:
                if Path(source_path).resolve().parent != CACHE_AUDIO_DIR.resolve():
                    os.remove(source_path)
            except OSError:
                pass
            await put_cached_audio(f"{video_id}:audio", video_id, extracted, ttl_days=7)
            return extracted

        if os.path.isfile(source_path) and os.path.getsize(source_path) > 0:
            await put_cached_audio(f"{video_id}:audio", video_id, source_path, ttl_days=7)
            return source_path
        return None
