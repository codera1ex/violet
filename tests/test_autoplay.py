import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

# Reuse the conditional third-party stubs & boot env setup from test_tg_cloud_cache
import tests.test_tg_cloud_cache  # noqa: F401

from violetmusic import config, db, queue
from violetmusic.core.calls import TgCall
from violetmusic.core.youtube import YouTube
from violetmusic.helpers import Track


class TestAutoplayPipeline(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmpdir.name)
        self.orig_sqlite = config.SQLITE_PATH
        config.SQLITE_PATH = str(self.tmp_path / "test_autoplay.db")
        if db._conn is not None:
            db._close_sync()
        db._db_path = Path(config.SQLITE_PATH)
        db._connect_sync()

    async def asyncTearDown(self):
        if db._conn is not None:
            db._close_sync()
        config.SQLITE_PATH = self.orig_sqlite
        self.tmpdir.cleanup()

    async def test_stream_ended_triggers_autoplay_with_candidate_fallback(self):
        chat_id = -100777888999
        await db.set_autoplay(chat_id, True)
        await db.add_call(chat_id)
        queue.clear(chat_id)
        finished = Track(
            id="prevVid0001",
            title="Prev Track",
            duration_sec=180,
            user="Listener",
            video=False,
        )
        queue.add(chat_id, finished)

        cand1 = Track(id="badCand0001", title="Unavailable Track", duration_sec=180, video=False)
        cand2 = Track(id="goodCand002", title="Good Next Track", duration_sec=190, video=False)

        calls = TgCall()
        fake_msg = SimpleNamespace(id=555)
        fake_client = SimpleNamespace(
            get_participants=AsyncMock(return_value=[SimpleNamespace(user_id=123456)])
        )
        fake_ub = SimpleNamespace(id=999999)

        async def _fake_resolve(track, use_prefetch_sem=False):
            if track.id == "badCand0001":
                return None
            return str(self.tmp_path / "good.opus")

        with patch("violetmusic.core.calls.db.get_assistant", new_callable=AsyncMock, return_value=fake_client), \
             patch("violetmusic.core.calls.db.get_client", new_callable=AsyncMock, return_value=fake_ub), \
             patch("violetmusic.core.calls.yt.search_related_candidates", new_callable=AsyncMock, return_value=[cand1, cand2]), \
             patch("violetmusic.core.calls.utils.safe_send", new_callable=AsyncMock, return_value=fake_msg), \
             patch.object(calls, "resolve_playable_path", side_effect=_fake_resolve), \
             patch.object(calls, "play_media", new_callable=AsyncMock) as mock_play, \
             patch.object(calls, "schedule_idle_leave") as mock_idle:
            await calls.play_next(chat_id)

        mock_play.assert_awaited_once()
        mock_idle.assert_not_called()
        played_media = mock_play.call_args.args[2]
        self.assertEqual(played_media.id, "goodCand002")
        self.assertEqual(played_media.user, "✨ Autoplay")

    async def test_has_human_listeners_handles_peer_and_empty(self):
        chat_id = -100111222333
        calls = TgCall()
        fake_ub = SimpleNamespace(id=999)

        # Participant with nested peer.user_id != ub.id
        p_human = SimpleNamespace(user_id=None, peer=SimpleNamespace(user_id=42))
        p_bot = SimpleNamespace(user_id=999, peer=None)

        client_with_human = SimpleNamespace(
            get_participants=AsyncMock(return_value=[p_bot, p_human])
        )
        client_only_bot = SimpleNamespace(
            get_participants=AsyncMock(return_value=[p_bot])
        )
        client_empty = SimpleNamespace(get_participants=AsyncMock(return_value=[]))

        with patch("violetmusic.core.calls.db.get_assistant", new_callable=AsyncMock, return_value=client_with_human), \
             patch("violetmusic.core.calls.db.get_client", new_callable=AsyncMock, return_value=fake_ub):
            self.assertTrue(await calls._has_human_listeners(chat_id))

        with patch("violetmusic.core.calls.db.get_assistant", new_callable=AsyncMock, return_value=client_only_bot), \
             patch("violetmusic.core.calls.db.get_client", new_callable=AsyncMock, return_value=fake_ub):
            self.assertFalse(await calls._has_human_listeners(chat_id))

        with patch("violetmusic.core.calls.db.get_assistant", new_callable=AsyncMock, return_value=client_empty), \
             patch("violetmusic.core.calls.db.get_client", new_callable=AsyncMock, return_value=fake_ub):
            self.assertTrue(await calls._has_human_listeners(chat_id))

    async def test_search_related_non_latin_titles_not_dropped(self):
        yt_inst = YouTube()
        fake_results = {
            "result": [
                {
                    "id": "jpTrack0001",
                    "title": "夜に駆ける",
                    "duration": "4:18",
                    "channel": {"name": "YOASOBI"},
                    "thumbnails": [{"url": "https://i.ytimg.com/vi/jpTrack0001/hqdefault.jpg"}],
                    "link": "https://www.youtube.com/watch?v=jpTrack0001",
                    "viewCount": {"short": "100M"},
                }
            ]
        }
        with patch("violetmusic.core.youtube.VideosSearch") as mock_vs:
            mock_vs.return_value.next = AsyncMock(return_value=fake_results)
            cands = await yt_inst.search_related_candidates(
                video_id="",
                title="アイドル",
                channel_name="YOASOBI",
                max_candidates=3,
            )

        self.assertEqual(len(cands), 1)
        self.assertEqual(cands[0].id, "jpTrack0001")

    async def test_autoplay_exception_recovers_without_crashing(self):
        chat_id = -100444555666
        await db.set_autoplay(chat_id, True)
        await db.add_call(chat_id)
        queue.clear(chat_id)
        queue.add(chat_id, Track(id="prevVid0002", title="Prev", duration_sec=100, video=False))

        calls = TgCall()
        with patch.object(calls, "_try_autoplay", new_callable=AsyncMock, side_effect=RuntimeError("boom")), \
             patch.object(calls, "schedule_idle_leave") as mock_idle:
            await calls.play_next(chat_id)

        mock_idle.assert_called_once()
        self.assertNotIn(chat_id, db.active_calls)


if __name__ == "__main__":
    unittest.main()
