import asyncio
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import tests.test_tg_cloud_cache  # noqa: F401

if "violetmusic.plugins.misc" not in sys.modules:
    _misc_stub = types.ModuleType("violetmusic.plugins.misc")
    _misc_stub.schedule_prefetch = MagicMock()
    sys.modules["violetmusic.plugins.misc"] = _misc_stub

if "violetmusic.plugins.discover" not in sys.modules:
    _disc_stub = types.ModuleType("violetmusic.plugins.discover")
    _disc_stub.record_and_announce_streak = AsyncMock()
    sys.modules["violetmusic.plugins.discover"] = _disc_stub

from pyrogram import enums
from violetmusic import config, db, queue
from violetmusic.core.calls import TgCall
from violetmusic.core.perf import (
    PRIORITY_HIGH,
    PRIORITY_LOW,
    PriorityMediaScheduler,
)
from violetmusic.core.youtube import YouTube
from violetmusic.helpers import Track, _media_cache
from violetmusic.plugins.dedicate import _resolve_dedicate_target


class TestPriorityAndDedicate(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmpdir.name)
        self.orig_sqlite = config.SQLITE_PATH
        self.orig_cache_dir = _media_cache.CACHE_AUDIO_DIR
        self.orig_storage_id = config.STORAGE_CHANNEL_ID

        config.SQLITE_PATH = str(self.tmp_path / "test_prio.db")
        config.STORAGE_CHANNEL_ID = -1005686199439
        _media_cache.CACHE_AUDIO_DIR = self.tmp_path / "cache_audio"
        _media_cache.CACHE_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
        if db._conn is not None:
            db._close_sync()
        db._db_path = Path(config.SQLITE_PATH)
        db._connect_sync()

    async def asyncTearDown(self):
        if db._conn is not None:
            db._close_sync()
        config.SQLITE_PATH = self.orig_sqlite
        config.STORAGE_CHANNEL_ID = self.orig_storage_id
        _media_cache.CACHE_AUDIO_DIR = self.orig_cache_dir
        self.tmpdir.cleanup()

    async def test_query_normalization_ttl_cache_and_single_pass_url_meta(self):
        yt_inst = YouTube()
        fake_vs_result = {
            "result": [
                {
                    "id": "normVid0001",
                    "title": "Tum Hi Ho",
                    "duration": "4:22",
                    "channel": {"name": "Arijit Singh"},
                    "thumbnails": [{"url": "https://i.ytimg.com/vi/normVid0001/hqdefault.jpg"}],
                    "link": "https://www.youtube.com/watch?v=normVid0001",
                    "viewCount": {"short": "500M"},
                }
            ]
        }
        with patch("violetmusic.core.youtube.VideosSearch") as mock_vs:
            mock_vs.return_value.next = AsyncMock(return_value=fake_vs_result)
            t1 = await yt_inst.search("  Tum Hi Ho Official Video  ", m_id=1)
            t2 = await yt_inst.search("tum   hi   ho", m_id=2)

        self.assertIsNotNone(t1)
        self.assertIsNotNone(t2)
        self.assertEqual(t1.id, "normVid0001")
        self.assertEqual(t2.id, "normVid0001")
        self.assertEqual(mock_vs.return_value.next.await_count, 1)

    async def test_sqlite_msg_recovery_and_assistant_fallback_with_neg_cache(self):
        vid = "msgRecov001"
        await db.save_tg_cached_audio(
            video_id=vid,
            tg_file_id="OLD_FILE_ID",
            tg_chat_id=-1005686199439,
            tg_message_id=321,
            title="Recovered Song",
            duration=210,
            media_type="audio/opus",
        )
        calls = TgCall()
        media = Track(id=vid, title="Recovered Song", duration_sec=210, video=False)
        fake_msg = SimpleNamespace(id=321, audio=SimpleNamespace(file_id="OLD_FILE_ID"))

        async def _fake_dl(obj, file_name):
            Path(file_name).write_bytes(b"OggS" + b"a" * 20000)
            return file_name

        with patch("violetmusic.core.calls.app.get_messages", new_callable=AsyncMock, return_value=fake_msg, create=True) as mock_get, \
             patch("violetmusic.core.calls.app.download_media", side_effect=_fake_dl):
            path = await calls.resolve_playable_path(media)

        mock_get.assert_awaited_once_with(-1005686199439, 321)
        self.assertTrue(path and os.path.isfile(path))

        # Now test Assistant fallback on SQLite miss + negative cache TTL
        vid2 = "assistMiss1"
        yt_inst = YouTube()

        async def _empty_search(*args, **kwargs):
            if False:
                yield None

        fake_ub = SimpleNamespace(search_messages=MagicMock(side_effect=_empty_search))
        with patch("violetmusic.userbot.clients", [fake_ub]):
            res1 = await yt_inst.search_assistant_storage_channel(vid2, title="Missing")
            res2 = await yt_inst.search_assistant_storage_channel(vid2, title="Missing")

        self.assertIsNone(res1)
        self.assertIsNone(res2)
        # Second call hit negative cache, so search_messages only called for first call
        self.assertEqual(fake_ub.search_messages.call_count, 2)  # 2 queries on 1st call, 0 on 2nd

    async def test_priority_scheduler_preempts_and_prevents_starvation(self):
        sched = PriorityMediaScheduler(max_slots=1, max_consecutive_high=2, aging_seconds=60.0)
        order: list[str] = []

        await sched.acquire(PRIORITY_HIGH)  # Occupy slot 0
        t_low = asyncio.create_task(self._sched_worker(sched, PRIORITY_LOW, "low1", order))
        await asyncio.sleep(0.01)
        t_high1 = asyncio.create_task(self._sched_worker(sched, PRIORITY_HIGH, "high1", order))
        t_high2 = asyncio.create_task(self._sched_worker(sched, PRIORITY_HIGH, "high2", order))
        t_high3 = asyncio.create_task(self._sched_worker(sched, PRIORITY_HIGH, "high3", order))
        await asyncio.sleep(0.01)

        sched.release()
        await asyncio.gather(t_low, t_high1, t_high2, t_high3)

        # High1 preempted low1 (even though low1 was queued first),
        # then anti-starvation promoted low1 after max_consecutive_high=2
        self.assertEqual(order, ["high1", "low1", "high2", "high3"])

    @staticmethod
    async def _sched_worker(sched: PriorityMediaScheduler, prio: int, label: str, order: list[str]):
        async with sched.slot(priority=prio):
            order.append(label)
            await asyncio.sleep(0.005)

    async def test_autoplay_split_prefetch_and_cleanup(self):
        chat_id = -100999000111
        await db.set_autoplay(chat_id, True)
        calls = TgCall()
        curr = Track(id="currVid0001", title="Current Song", duration_sec=180, video=False)
        cand = Track(id="nextCached1", title="Next Cached", duration_sec=190, video=False)
        cached_opus = _media_cache.CACHE_AUDIO_DIR / f"{cand.id}.opus"
        cached_opus.write_bytes(b"OggS" + b"b" * 20000)

        with patch.object(calls, "_has_human_listeners", new_callable=AsyncMock, return_value=True), \
             patch("violetmusic.core.calls.yt.search_related_candidates", new_callable=AsyncMock, return_value=[cand]), \
             patch("violetmusic.core.calls.yt.prepare_progressive_or_full", new_callable=AsyncMock) as mock_cold:
            calls.schedule_autoplay_prefetch(chat_id, curr)
            await asyncio.sleep(0.08)

        mock_cold.assert_not_awaited()
        self.assertIn(chat_id, calls._staged_autoplay)
        self.assertEqual(calls._staged_autoplay[chat_id].file_path, str(cached_opus))

        calls.invalidate_autoplay(chat_id)
        self.assertNotIn(chat_id, calls._staged_autoplay)

    async def test_dedicate_target_parsing_modes(self):
        # 1. Reply mode
        reply_user = SimpleNamespace(id=222, first_name="Alice", is_bot=False)
        m_reply = SimpleNamespace(
            entities=None,
            command=["dedicate", "kesariya", "song"],
            text="/dedicate kesariya song",
            reply_to_message=SimpleNamespace(from_user=reply_user),
        )
        u, q, err = await _resolve_dedicate_target(m_reply)
        self.assertIsNone(err)
        self.assertEqual(u.id, 222)
        self.assertEqual(q, "kesariya song")

        # 2. @username mode
        at_user = SimpleNamespace(id=333, first_name="Bob", is_bot=False)
        m_at = SimpleNamespace(
            entities=None,
            command=["dedicate", "@bob", "tum", "hi", "ho"],
            text="/dedicate @bob tum hi ho",
            reply_to_message=None,
        )
        with patch("violetmusic.plugins.dedicate.app.get_users", new_callable=AsyncMock, return_value=at_user, create=True):
            u2, q2, err2 = await _resolve_dedicate_target(m_at)
        self.assertIsNone(err2)
        self.assertEqual(u2.id, 333)
        self.assertEqual(q2, "tum hi ho")

        # 3. Numeric user ID mode
        id_user = SimpleNamespace(id=444555, first_name="Charlie", is_bot=False)
        m_id = SimpleNamespace(
            entities=None,
            command=["dedicate", "444555", "perfect"],
            text="/dedicate 444555 perfect",
            reply_to_message=None,
        )
        with patch("violetmusic.plugins.dedicate.app.get_users", new_callable=AsyncMock, return_value=id_user, create=True):
            u3, q3, err3 = await _resolve_dedicate_target(m_id)
        self.assertIsNone(err3)
        self.assertEqual(u3.id, 444555)
        self.assertEqual(q3, "perfect")

        # 4. Track dedication metadata persistence
        t = Track(
            id="dedVid00001",
            title="Perfect",
            dedicated_to_id=444555,
            dedicated_to_name="Charlie",
            dedicated_by_id=111,
            dedicated_by_name="Sender",
        )
        self.assertEqual(t.dedicated_to_id, 444555)
        self.assertEqual(t.dedicated_to_name, "Charlie")


if __name__ == "__main__":
    unittest.main()
