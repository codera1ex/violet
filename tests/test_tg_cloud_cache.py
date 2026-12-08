import asyncio
import importlib.util
import os
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


def _install_missing_third_party_stubs() -> None:
    if "pyrogram" in sys.modules or importlib.util.find_spec("pyrogram") is not None:
        return

    class _DummyFloodWait(Exception):
        def __init__(self, value: int = 1):
            self.value = value
            super().__init__(f"FloodWait({value})")

    def _pkg(name: str):
        mod = types.ModuleType(name)
        mod.__path__ = []
        sys.modules[name] = mod
        return mod

    for mod_name in (
        "dotenv", "aiohttp", "aiofiles", "yt_dlp", "yt_dlp.utils", "py_yt",
        "ntgcalls", "pytgcalls", "pytgcalls.exceptions",
        "pytgcalls.pytgcalls_session", "pytgcalls.types",
        "PIL", "PIL.Image", "PIL.ImageDraw", "PIL.ImageEnhance", "PIL.ImageFilter", "PIL.ImageFont", "PIL.ImageOps",
        "pyrogram", "pyrogram.enums", "pyrogram.errors",
        "pyrogram.errors.exceptions", "pyrogram.errors.exceptions.bad_request_400",
        "pyrogram.filters", "pyrogram.types",
    ):
        _pkg(mod_name)

    sys.modules["PIL"].Image = MagicMock()
    sys.modules["PIL"].ImageDraw = MagicMock()
    sys.modules["PIL"].ImageEnhance = MagicMock()
    sys.modules["PIL"].ImageFilter = MagicMock()
    sys.modules["PIL"].ImageFont = MagicMock()
    sys.modules["PIL"].ImageOps = MagicMock()
    sys.modules["aiohttp"].ClientTimeout = MagicMock
    sys.modules["aiohttp"].ClientSession = MagicMock
    sys.modules["dotenv"].load_dotenv = lambda *a, **kw: False
    sys.modules["yt_dlp"].YoutubeDL = MagicMock
    sys.modules["yt_dlp.utils"].DownloadError = type("DownloadError", (Exception,), {})
    sys.modules["yt_dlp.utils"].ExtractorError = type("ExtractorError", (Exception,), {})
    sys.modules["py_yt"].Playlist = MagicMock
    sys.modules["py_yt"].VideosSearch = MagicMock
    sys.modules["ntgcalls"].ConnectionNotFound = type("ConnectionNotFound", (Exception,), {})
    sys.modules["ntgcalls"].TelegramServerError = type("TelegramServerError", (Exception,), {})
    sys.modules["ntgcalls"].RTMPStreamingUnsupported = type("RTMPStreamingUnsupported", (Exception,), {})
    sys.modules["ntgcalls"].ConnectionError = type("ConnectionError", (Exception,), {})
    sys.modules["pytgcalls"].PyTgCalls = type("PyTgCalls", (), {})
    sys.modules["pytgcalls"].exceptions = sys.modules["pytgcalls.exceptions"]
    sys.modules["pytgcalls"].types = sys.modules["pytgcalls.types"]
    sys.modules["pytgcalls.exceptions"].NoActiveGroupCall = type("NoActiveGroupCall", (Exception,), {})
    sys.modules["pytgcalls.exceptions"].NoAudioSourceFound = type("NoAudioSourceFound", (Exception,), {})
    sys.modules["pytgcalls.pytgcalls_session"].PyTgCallsSession = MagicMock
    sys.modules["pytgcalls.types"].MediaStream = type(
        "MediaStream",
        (),
        {
            "__init__": lambda self, *a, **kw: None,
            "Flags": SimpleNamespace(REQUIRED="REQUIRED", AUTO_DETECT="AUTO_DETECT", IGNORE="IGNORE"),
        },
    )
    sys.modules["pytgcalls.types"].AudioQuality = SimpleNamespace(HIGH="HIGH", STUDIO="STUDIO", MEDIUM="MEDIUM")
    sys.modules["pytgcalls.types"].VideoQuality = SimpleNamespace(HD_720p="HD_720p")
    sys.modules["pytgcalls.types"].GroupCallConfig = MagicMock
    sys.modules["pytgcalls.types"].Update = object
    sys.modules["pytgcalls.types"].StreamEnded = type("StreamEnded", (), {"Type": SimpleNamespace(AUDIO="AUDIO")})
    sys.modules["pytgcalls.types"].ChatUpdate = type("ChatUpdate", (), {})
    sys.modules["pyrogram"].Client = type(
        "Client",
        (),
        {
            "__init__": lambda self, *a, **kw: None,
            "download_media": AsyncMock(),
            "send_audio": AsyncMock(),
            "on_message": staticmethod(lambda *a, **kw: (lambda fn: fn)),
            "on_callback_query": staticmethod(lambda *a, **kw: (lambda fn: fn)),
        },
    )
    sys.modules["pyrogram"].StopPropagation = type("StopPropagation", (Exception,), {})
    sys.modules["pyrogram"].enums = sys.modules["pyrogram.enums"]
    sys.modules["pyrogram"].errors = sys.modules["pyrogram.errors"]
    sys.modules["pyrogram"].filters = sys.modules["pyrogram.filters"]
    sys.modules["pyrogram"].types = sys.modules["pyrogram.types"]
    sys.modules["pyrogram.enums"].ChatMemberStatus = SimpleNamespace(ADMINISTRATOR="ADMIN", OWNER="OWNER", BANNED="BANNED", RESTRICTED="RESTRICTED")
    sys.modules["pyrogram.enums"].ChatType = SimpleNamespace(SUPERGROUP="SUPERGROUP", GROUP="GROUP", PRIVATE="PRIVATE")
    sys.modules["pyrogram.enums"].ParseMode = SimpleNamespace(HTML="HTML")
    sys.modules["pyrogram.errors"].FloodWait = _DummyFloodWait
    sys.modules["pyrogram.errors"].ChatAdminRequired = type("ChatAdminRequired", (Exception,), {})
    sys.modules["pyrogram.errors"].ChannelPrivate = type("ChannelPrivate", (Exception,), {})
    sys.modules["pyrogram.errors"].PeerIdInvalid = type("PeerIdInvalid", (Exception,), {})
    sys.modules["pyrogram.errors"].UsernameNotOccupied = type("UsernameNotOccupied", (Exception,), {})
    sys.modules["pyrogram.errors"].UsernameInvalid = type("UsernameInvalid", (Exception,), {})
    sys.modules["pyrogram.errors"].MessageNotModified = type("MessageNotModified", (Exception,), {})
    sys.modules["pyrogram.errors"].UserAlreadyParticipant = type("UserAlreadyParticipant", (Exception,), {})
    sys.modules["pyrogram.errors"].UserNotParticipant = type("UserNotParticipant", (Exception,), {})
    sys.modules["pyrogram.errors.exceptions.bad_request_400"].UserNotParticipant = sys.modules["pyrogram.errors"].UserNotParticipant
    sys.modules["pyrogram.filters"].command = lambda *a, **kw: MagicMock()
    sys.modules["pyrogram.filters"].group = MagicMock()
    sys.modules["pyrogram.filters"].bot = MagicMock()
    sys.modules["pyrogram.filters"].service = MagicMock()
    sys.modules["pyrogram.filters"].private = MagicMock()
    sys.modules["pyrogram.filters"].user = lambda *a, **kw: MagicMock()
    sys.modules["pyrogram.filters"].regex = lambda *a, **kw: MagicMock()
    sys.modules["pyrogram.filters"].video_chat_started = MagicMock()
    sys.modules["pyrogram.filters"].video_chat_ended = MagicMock()
    sys.modules["pyrogram.filters"].new_chat_members = MagicMock()
    sys.modules["pyrogram.types"].Message = object
    sys.modules["pyrogram.types"].CallbackQuery = object
    sys.modules["pyrogram.types"].InlineKeyboardButton = MagicMock
    sys.modules["pyrogram.types"].InlineKeyboardMarkup = MagicMock
    sys.modules["pyrogram.types"].BotCommand = MagicMock
    sys.modules["pyrogram.types"].User = object
    sys.modules["pyrogram.types"].ChatPrivileges = MagicMock
    sys.modules["pyrogram.types"].LinkPreviewOptions = MagicMock

    import shutil
    _orig_which = shutil.which
    shutil.which = lambda cmd, *a, **kw: (
        f"C:\\stub\\{cmd}.exe" if cmd in ("deno", "ffmpeg") else _orig_which(cmd, *a, **kw)
    )


_install_missing_third_party_stubs()

_BOOT_TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("API_ID", "12345")
os.environ.setdefault("API_HASH", "test_hash")
os.environ.setdefault("BOT_TOKEN", "12345:test_token")
os.environ.setdefault("LOGGER_ID", "-1001234567890")
os.environ.setdefault("OWNER_ID", "12345")
os.environ.setdefault("SESSION", "test_session")
os.environ.setdefault("SQLITE_PATH", str(Path(_BOOT_TMP.name) / "boot.db"))

from pyrogram import errors as pyro_errors

from violetmusic import config, db
from violetmusic.core import perf
from violetmusic.core.calls import TgCall
from violetmusic.core.mongo import MongoDB
from violetmusic.core.youtube import YouTube
from violetmusic.helpers import Track, _media_cache


class TestTelegramCloudCache(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmpdir.name)
        self.orig_sqlite = config.SQLITE_PATH
        self.orig_cache_dir = _media_cache.CACHE_AUDIO_DIR
        self.orig_storage_id = config.STORAGE_CHANNEL_ID

        config.SQLITE_PATH = str(self.tmp_path / "test_violet.db")
        config.STORAGE_CHANNEL_ID = -1001234567890
        _media_cache.CACHE_AUDIO_DIR = self.tmp_path / "cache_audio"
        _media_cache.CACHE_AUDIO_DIR.mkdir(parents=True, exist_ok=True)

        # Point db singleton to isolated temp SQLite file
        if db._conn is not None:
            db._close_sync()
        db._db_path = Path(config.SQLITE_PATH)
        db._connect_sync()

        # Reset perf counters/metrics
        for k in perf._counters:
            perf._counters[k] = 0
        for dq in perf._metrics.values():
            dq.clear()

    async def asyncTearDown(self):
        if db._conn is not None:
            db._close_sync()
        config.SQLITE_PATH = self.orig_sqlite
        config.STORAGE_CHANNEL_ID = self.orig_storage_id
        _media_cache.CACHE_AUDIO_DIR = self.orig_cache_dir
        self.tmpdir.cleanup()

    async def test_01_tg_cache_hit_and_15m_retention_preserves_tg_row(self):
        vid = "dQw4w9WgXcQ"
        await db.save_tg_cached_audio(
            video_id=vid,
            tg_file_id="FILE_ID_123",
            tg_chat_id=-1001234567890,
            tg_message_id=42,
            title="Test Song",
            duration=180,
        )

        # Simulate expired/missing local disk file: get_valid_cached_audio must NOT delete tg_file_id
        cached_local = await _media_cache.get_valid_cached_audio(f"{vid}:audio")
        self.assertIsNone(cached_local)
        row_after = await db.get_tg_cached_audio(vid)
        self.assertIsNotNone(row_after)
        self.assertEqual(row_after["tg_file_id"], "FILE_ID_123")

        # Now resolve_playable_path should hit Tier 2 (app.download_media)
        calls = TgCall()
        media = Track(id=vid, title="Test Song", duration_sec=180, video=False)

        async def _fake_download_media(file_id, file_name):
            Path(file_name).write_bytes(b"OggS" + b"0" * 20000)
            return file_name

        with patch("violetmusic.core.calls.app.download_media", side_effect=_fake_download_media), \
             patch("violetmusic.core.calls.yt.prepare_progressive_or_full", new_callable=AsyncMock) as mock_cold:
            path = await calls.resolve_playable_path(media)
            await asyncio.sleep(0.05)

        self.assertTrue(path and os.path.isfile(path))
        mock_cold.assert_not_awaited()
        self.assertEqual(perf._counters["tg_cache_hits"], 1)
        self.assertEqual(perf._counters["tg_cache_misses"], 0)
        row_touched = await db.get_tg_cached_audio(vid)
        self.assertGreaterEqual(row_touched["hit_count"], 1)

    async def test_02_tg_cache_miss_falls_back_to_cold(self):
        vid = "missVid1234"
        calls = TgCall()
        media = Track(id=vid, title="Cold Song", duration_sec=200, video=False)
        fake_file = str(_media_cache.CACHE_AUDIO_DIR / f"{vid}.m4a")

        async def _fake_cold(*args, **kwargs):
            Path(fake_file).write_bytes(b"ftypM4A" + b"1" * 20000)
            return fake_file, False

        with patch("violetmusic.core.calls.yt.prepare_progressive_or_full", side_effect=_fake_cold) as mock_cold:
            path = await calls.resolve_playable_path(media)

        self.assertEqual(path, fake_file)
        mock_cold.assert_awaited_once()
        self.assertEqual(perf._counters["tg_cache_misses"], 1)

    async def test_03_invalid_file_id_heals_and_falls_back(self):
        vid = "badFileId01"
        await db.save_tg_cached_audio(
            video_id=vid,
            tg_file_id="BROKEN_FILE_ID",
            tg_chat_id=-1001234567890,
            tg_message_id=99,
        )
        calls = TgCall()
        media = Track(id=vid, title="Heal Song", duration_sec=120, video=False)
        cold_file = str(_media_cache.CACHE_AUDIO_DIR / f"{vid}.opus")

        async def _fake_cold(*args, **kwargs):
            Path(cold_file).write_bytes(b"OggS" + b"2" * 20000)
            return cold_file, False

        with patch("violetmusic.core.calls.app.download_media", side_effect=RuntimeError("FILE_REFERENCE_EXPIRED")), \
             patch("violetmusic.core.calls.yt.prepare_progressive_or_full", side_effect=_fake_cold):
            path = await calls.resolve_playable_path(media)

        self.assertEqual(path, cold_file)
        self.assertEqual(perf._counters["cache_invalidations"], 1)
        self.assertIsNone(await db.get_tg_cached_audio(vid))

    async def test_04_upload_success_and_concurrent_dedup(self):
        vid = "uploadOk001"
        f_path = _media_cache.CACHE_AUDIO_DIR / f"{vid}.opus"
        f_path.write_bytes(b"OggS" + b"3" * 20000)

        yt_inst = YouTube()
        send_calls = 0

        async def _fake_send_audio(**kwargs):
            nonlocal send_calls
            send_calls += 1
            await asyncio.sleep(0.05)
            return SimpleNamespace(
                id=777,
                chat=SimpleNamespace(id=-1001234567890),
                audio=SimpleNamespace(file_id="NEW_TG_FILE_ID"),
            )

        with patch("violetmusic.app.send_audio", side_effect=_fake_send_audio):
            yt_inst.schedule_tg_upload(vid, str(f_path), title="Upload Song", duration=150)
            yt_inst.schedule_tg_upload(vid, str(f_path), title="Upload Song", duration=150)
            self.assertEqual(perf._counters["pending_uploads"], 1)
            await asyncio.sleep(0.15)

        self.assertEqual(send_calls, 1)
        self.assertEqual(yt_inst.get_upload_state(vid), "TG_CACHED")
        self.assertEqual(perf._counters["upload_success"], 1)
        self.assertEqual(perf._counters["pending_uploads"], 0)
        saved = await db.get_tg_cached_audio(vid)
        self.assertEqual(saved["tg_file_id"], "NEW_TG_FILE_ID")

    async def test_05_upload_retry_exhaustion(self):
        vid = "uploadFail1"
        f_path = _media_cache.CACHE_AUDIO_DIR / f"{vid}.opus"
        f_path.write_bytes(b"OggS" + b"4" * 20000)

        yt_inst = YouTube()
        orig_sleep = asyncio.sleep
        with patch("violetmusic.app.send_audio", side_effect=RuntimeError("RPC timeout")), \
             patch("violetmusic.core.youtube.asyncio.sleep", new_callable=AsyncMock):
            yt_inst.schedule_tg_upload(vid, str(f_path), title="Fail Song", duration=100)
            for _ in range(20):
                await orig_sleep(0.01)
                if vid not in yt_inst._inflight_tg_uploads:
                    break

        self.assertEqual(yt_inst.get_upload_state(vid), "UPLOAD_FAILED")
        self.assertEqual(perf._counters["upload_failure"], 1)
        self.assertEqual(perf._counters["pending_uploads"], 0)
        self.assertIsNone(await db.get_tg_cached_audio(vid))

    async def test_06_floodwait_recovery(self):
        vid = "floodWait01"
        f_path = _media_cache.CACHE_AUDIO_DIR / f"{vid}.opus"
        f_path.write_bytes(b"OggS" + b"5" * 20000)

        yt_inst = YouTube()
        orig_sleep = asyncio.sleep
        attempts = 0

        async def _flaky_send(**kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise pyro_errors.FloodWait(value=1)
            return SimpleNamespace(
                id=888,
                chat=SimpleNamespace(id=-1001234567890),
                audio=SimpleNamespace(file_id="FLOOD_RECOVERED_ID"),
            )

        with patch("violetmusic.app.send_audio", side_effect=_flaky_send), \
             patch("violetmusic.core.youtube.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            yt_inst.schedule_tg_upload(vid, str(f_path), title="Flood Song", duration=110)
            for _ in range(20):
                await orig_sleep(0.01)
                if vid not in yt_inst._inflight_tg_uploads:
                    break

        self.assertEqual(attempts, 2)
        mock_sleep.assert_awaited()
        self.assertEqual(yt_inst.get_upload_state(vid), "TG_CACHED")
        self.assertEqual(perf._counters["upload_success"], 1)

    async def test_07_cleanup_skips_active_playback_and_active_upload(self):
        vid_play = "activePlay1"
        vid_up = "activeUpld1"
        p_play = _media_cache.CACHE_AUDIO_DIR / f"{vid_play}.opus"
        p_up = _media_cache.CACHE_AUDIO_DIR / f"{vid_up}.opus"
        p_play.write_bytes(b"OggS" + b"6" * 20000)
        p_up.write_bytes(b"OggS" + b"7" * 20000)

        old_ts = time.time() - 2000
        os.utime(p_play, (old_ts, old_ts))
        os.utime(p_up, (old_ts, old_ts))

        await db.save_tg_cached_audio(vid_play, "FID_PLAY", -1001, 1)

        from violetmusic import anon, yt
        anon._acquire_playback_file(-100999, str(p_play))
        yt.set_upload_state(vid_up, "UPLOADING")
        try:
            removed = await _media_cache.purge_hot_disk_cache(hot_ttl_seconds=900, orphan_ttl_seconds=1800)
            self.assertEqual(removed, 0)
            self.assertTrue(p_play.is_file())
            self.assertTrue(p_up.is_file())

            # Release playback -> p_play is now eligible and should be reaped while p_up stays
            anon._release_playback_file(-100999)
            removed2 = await _media_cache.purge_hot_disk_cache(hot_ttl_seconds=900, orphan_ttl_seconds=1800)
            self.assertEqual(removed2, 1)
            self.assertFalse(p_play.is_file())
            self.assertTrue(p_up.is_file())
            self.assertEqual(yt.get_upload_state(vid_up), "UPLOADING")
            self.assertIsNotNone(await db.get_tg_cached_audio(vid_play))
        finally:
            anon._release_playback_file(-100999)
            yt._upload_states.pop(vid_up, None)

    async def test_08_sqlite_rollback_on_failure(self):
        vid = "rollback001"
        mock_conn = MagicMock()
        mock_conn.execute.side_effect = [None, sqlite3.OperationalError("disk I/O error")]
        with patch.object(db, "_run", side_effect=lambda fn, *a: fn(mock_conn, *a)):
            await db.save_tg_cached_audio(vid, "FID", -100, 1)
        mock_conn.rollback.assert_called_once()

    async def test_09_restart_with_pending_upload_recovers_cleanly(self):
        vid = "restart0001"
        p_file = _media_cache.CACHE_AUDIO_DIR / f"{vid}.opus"
        p_file.write_bytes(b"OggS" + b"8" * 20000)

        # Fresh YouTube() simulates bot restart: no stuck in-memory upload states
        yt_restarted = YouTube()
        self.assertFalse(yt_restarted.is_upload_active(vid))
        self.assertIsNone(await db.get_tg_cached_audio(vid))

        # File younger than 30m orphan TTL is preserved
        removed_early = await _media_cache.purge_hot_disk_cache(hot_ttl_seconds=900, orphan_ttl_seconds=1800)
        self.assertEqual(removed_early, 0)
        self.assertTrue(p_file.is_file())

        # File older than 30m orphan TTL is reaped
        old_ts = time.time() - 1900
        os.utime(p_file, (old_ts, old_ts))
        removed_late = await _media_cache.purge_hot_disk_cache(hot_ttl_seconds=900, orphan_ttl_seconds=1800)
        self.assertEqual(removed_late, 1)
        self.assertFalse(p_file.is_file())


if __name__ == "__main__":
    unittest.main()
