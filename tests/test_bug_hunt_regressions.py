import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import tests.test_tg_cloud_cache  # noqa: F401
import tests.test_priority_and_dedicate  # noqa: F401

from pyrogram import enums, errors as pyro_errors
from pytgcalls import exceptions as pytg_exceptions
from violetmusic import config, db, queue
from violetmusic.core.calls import TgCall
from violetmusic.core.youtube import YouTube
from violetmusic.helpers import Track
from violetmusic.plugins.dedicate import _ensure_assistant_in_chat
from violetmusic.plugins import fsub


class TestBugHuntRegressions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmpdir.name)
        self.orig_sqlite = config.SQLITE_PATH
        config.SQLITE_PATH = str(self.tmp_path / "test_regress.db")
        if db._conn is not None:
            db._close_sync()
        db._db_path = Path(config.SQLITE_PATH)
        db._connect_sync()

    async def asyncTearDown(self):
        if db._conn is not None:
            db._close_sync()
        config.SQLITE_PATH = self.orig_sqlite
        self.tmpdir.cleanup()

    async def test_youtube_url_validation_attributes_initialized(self):
        yt_inst = YouTube()
        self.assertTrue(yt_inst.valid("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertFalse(yt_inst.invalid("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertTrue(yt_inst.invalid("https://www.youtube.com/channel/UC123"))

    async def test_try_autoplay_falls_back_when_staged_candidate_fails(self):
        chat_id = -100555666777
        calls = TgCall()
        last_media = Track(id="lastVid0001", title="Last Song", duration_sec=180, video=False)
        bad_staged = Track(id="badStaged01", title="Stale Staged", duration_sec=180, video=False)
        good_fallback = Track(id="goodFall001", title="Fallback Song", duration_sec=200, video=False)
        calls._staged_autoplay[chat_id] = bad_staged

        fake_msg = SimpleNamespace(id=321)

        async def _fake_resolve(track, **kwargs):
            if track.id == "badStaged01":
                return None
            return str(self.tmp_path / "fallback.opus")

        with patch.object(calls, "_has_human_listeners", new_callable=AsyncMock, return_value=True), \
             patch("violetmusic.core.calls.yt.search_related_candidates", new_callable=AsyncMock, return_value=[good_fallback]) as mock_search, \
             patch("violetmusic.core.calls.utils.safe_send", new_callable=AsyncMock, return_value=fake_msg), \
             patch.object(calls, "resolve_playable_path", side_effect=_fake_resolve), \
             patch.object(calls, "play_media", new_callable=AsyncMock) as mock_play:
            ok = await calls._try_autoplay(chat_id, last_media)

        self.assertTrue(ok)
        mock_search.assert_awaited_once()
        mock_play.assert_awaited_once()
        self.assertEqual(mock_play.call_args.args[2].id, "goodFall001")

    async def test_play_media_error_disables_autoplay_recursion(self):
        chat_id = -100888999000
        calls = TgCall()
        media = Track(
            id="brokenVid01",
            title="Broken Track",
            duration_sec=120,
            file_path=str(self.tmp_path / "broken.opus"),
            video=False,
        )
        msg = SimpleNamespace(id=111)
        fake_client = SimpleNamespace(
            play=AsyncMock(side_effect=pytg_exceptions.NoActiveGroupCall() if hasattr(pytg_exceptions, "NoActiveGroupCall") else RuntimeError("no"))
        )
        # Specifically test FileNotFoundError / general Exception -> play_next(chat_id, allow_autoplay=False)
        fake_client_err = SimpleNamespace(play=AsyncMock(side_effect=FileNotFoundError("missing")))

        with patch("violetmusic.core.calls.db.get_assistant", new_callable=AsyncMock, return_value=fake_client_err), \
             patch("violetmusic.core.calls.utils.safe_edit_message", new_callable=AsyncMock), \
             patch.object(calls, "play_next", new_callable=AsyncMock) as mock_next:
            await calls.play_media(chat_id, msg, media)

        mock_next.assert_awaited_once()
        self.assertEqual(mock_next.call_args.kwargs.get("allow_autoplay"), False)

    async def test_dedicate_ensure_assistant_surfaces_join_error(self):
        chat_id = -100333444555
        m = SimpleNamespace(
            chat=SimpleNamespace(id=chat_id, username=None),
            lang={"play_banned": "banned", "admin_required": "need admin"},
            reply_text=AsyncMock(),
        )
        fake_client = SimpleNamespace(
            id=999,
            mention="@ub",
            username="ub",
            join_chat=AsyncMock(side_effect=RuntimeError("INVITE_HASH_INVALID")),
            resolve_peer=AsyncMock(),
        )
        with patch("violetmusic.plugins.dedicate.db.get_client", new_callable=AsyncMock, return_value=fake_client), \
             patch("violetmusic.plugins.dedicate.app.get_chat_member", new_callable=AsyncMock, side_effect=RuntimeError("UserNotParticipant"), create=True), \
             patch("violetmusic.plugins.dedicate.app.get_chat", new_callable=AsyncMock, return_value=SimpleNamespace(invite_link="https://t.me/+abc"), create=True):
            ok = await _ensure_assistant_in_chat(m)

        self.assertFalse(ok)
        m.reply_text.assert_awaited_once()

    async def test_dedicate_ensure_assistant_allows_user_already_participant(self):
        chat_id = -100333444556
        m = SimpleNamespace(
            chat=SimpleNamespace(id=chat_id, username="testgroup"),
            lang={"play_banned": "banned", "admin_required": "need admin"},
            reply_text=AsyncMock(),
        )
        fake_client = SimpleNamespace(
            id=999,
            mention="@ub",
            username="ub",
            join_chat=AsyncMock(side_effect=pyro_errors.UserAlreadyParticipant()),
            resolve_peer=AsyncMock(),
        )
        with patch("violetmusic.plugins.dedicate.db.get_client", new_callable=AsyncMock, return_value=fake_client), \
             patch("violetmusic.plugins.dedicate.app.get_chat_member", new_callable=AsyncMock, side_effect=RuntimeError("UserNotParticipant"), create=True):
            ok = await _ensure_assistant_in_chat(m)

        self.assertTrue(ok)
        m.reply_text.assert_not_awaited()

    async def test_fsub_chat_admin_required_cools_down_and_fails_open(self):
        fsub._fsub_uncheckable_until.clear()
        with patch("violetmusic.plugins.fsub.app.get_chat_member", new_callable=AsyncMock, side_effect=pyro_errors.ChatAdminRequired(), create=True) as mock_gcm:
            res1 = await fsub._is_subscribed("heysticky", 12345)
            res2 = await fsub._is_subscribed("heysticky", 67890)

        self.assertTrue(res1)
        self.assertTrue(res2)
        self.assertEqual(mock_gcm.await_count, 1)

    async def test_misc_import_without_loop_and_start_background_tasks(self):
        import asyncio
        import importlib
        import sys
        from violetmusic import tasks

        orig_misc = sys.modules.pop("violetmusic.plugins.misc", None)
        orig_tasks = list(tasks)
        tasks.clear()
        try:
            # Import in a worker thread with no running asyncio event loop
            misc_mod = await asyncio.to_thread(importlib.import_module, "violetmusic.plugins.misc")
            self.assertEqual(len(tasks), 0)

            created = misc_mod.start_background_tasks()
            first_count = len(created)
            self.assertGreaterEqual(first_count, 3)

            # Second call is idempotent
            created_again = misc_mod.start_background_tasks()
            self.assertEqual(len(created_again), first_count)
        finally:
            for t in list(tasks):
                if not t.done():
                    t.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            tasks.clear()
            tasks.extend(orig_tasks)
            if orig_misc is not None:
                sys.modules["violetmusic.plugins.misc"] = orig_misc

    async def test_chat_lock_pruning_preserves_locked_and_active_locks(self):
        import time
        from violetmusic.helpers._utilities import Utilities

        u = Utilities()
        lock_active = u.get_chat_lock(-1001)
        lock_locked = u.get_chat_lock(-1002)
        lock_expired = u.get_chat_lock(-1003)
        lock_recent = u.get_chat_lock(-1004)

        self.assertIs(u.get_chat_lock(-1001), lock_active)

        # Backdate active, locked, and expired locks beyond 900s
        old_ts = time.monotonic() - 1200.0
        u._chat_lock_last_used[-1001] = old_ts
        u._chat_lock_last_used[-1002] = old_ts
        u._chat_lock_last_used[-1003] = old_ts

        await lock_locked.acquire()
        try:
            removed = u.prune_chat_locks(
                active_chat_ids={-1001},
                max_idle_seconds=900.0,
                max_locks=512,
            )
            self.assertEqual(removed, 1)
            self.assertIn(-1001, u._chat_locks)   # active chat preserved
            self.assertIn(-1002, u._chat_locks)   # locked() preserved
            self.assertNotIn(-1003, u._chat_locks)  # expired & unlocked evicted
            self.assertIn(-1004, u._chat_locks)   # recent preserved
            self.assertIs(u.get_chat_lock(-1002), lock_locked)
        finally:
            lock_locked.release()

        # Overflow cap eviction keeps newest locks
        u.get_chat_lock(-1005)
        u._chat_lock_last_used[-1005] = time.monotonic() + 10.0
        removed_overflow = u.prune_chat_locks(
            active_chat_ids={-1001},
            max_idle_seconds=900.0,
            max_locks=2,
        )
        self.assertGreaterEqual(removed_overflow, 1)
        self.assertIn(-1001, u._chat_locks)
        self.assertIn(-1005, u._chat_locks)

    async def test_replay_returns_safely_when_queue_empty(self):
        chat_id = -100777111222
        await db.add_call(chat_id)
        queue.clear(chat_id)
        calls = TgCall()
        # Must not raise AttributeError when queue.get_current(chat_id) is None
        await calls.replay(chat_id)

    async def test_play_media_rejects_zero_byte_local_file(self):
        chat_id = -100777111333
        calls = TgCall()
        empty_file = self.tmp_path / "corrupt.opus"
        empty_file.write_bytes(b"")
        media = Track(
            id="corrupt0001",
            title="Corrupt Track",
            duration_sec=120,
            file_path=str(empty_file),
            video=False,
        )
        msg = SimpleNamespace(id=111)
        with patch("violetmusic.core.calls.db.get_assistant", new_callable=AsyncMock) as mock_ast, \
             patch("violetmusic.core.calls.utils.safe_edit_message", new_callable=AsyncMock), \
             patch.object(calls, "play_next", new_callable=AsyncMock) as mock_next:
            await calls.play_media(chat_id, msg, media)

        mock_ast.return_value.play.assert_not_called()
        mock_next.assert_awaited_once()
        self.assertEqual(mock_next.call_args.kwargs.get("allow_autoplay"), False)

    async def test_stale_now_playing_callback_is_rejected(self):
        from violetmusic.plugins import callbacks

        chat_id = -100777111444
        await db.add_call(chat_id)
        queue.clear(chat_id)
        queue.add(chat_id, Track(id="newTrack001", title="New Track", message_id=999))

        query = SimpleNamespace(
            data=f"controls skip {chat_id}",
            from_user=SimpleNamespace(id=1, mention="@admin"),
            message=SimpleNamespace(id=100, chat=SimpleNamespace(id=chat_id)),
            lang={"play_expired": "Expired", "user_no_perms": "No perms", "not_playing": "Not playing"},
        )
        with patch("violetmusic.plugins.callbacks.app.sudoers", {1}), \
             patch("violetmusic.plugins.callbacks.utils.safe_answer_callback", new_callable=AsyncMock) as mock_ans, \
             patch("violetmusic.plugins.callbacks.anon.play_next", new_callable=AsyncMock) as mock_next:
            await callbacks._controls(None, query)

        mock_next.assert_not_awaited()
        mock_ans.assert_awaited()

    async def test_autoplay_excludes_played_ids_and_near_duplicate_titles(self):
        yt_inst = YouTube()
        fake_results = {
            "result": [
                {
                    "id": "sameVid0001",
                    "title": "Tum Hi Ho (Official Video)",
                    "duration": "4:22",
                    "channel": {"name": "T-Series"},
                    "thumbnails": [{"url": "https://i.ytimg.com/vi/sameVid0001/hqdefault.jpg"}],
                    "link": "https://www.youtube.com/watch?v=sameVid0001",
                    "viewCount": {"short": "100M"},
                },
                {
                    "id": "reupload002",
                    "title": "Tum Hi Ho (Lyrics) | Arijit Singh",
                    "duration": "4:22",
                    "channel": {"name": "LyricHub"},
                    "thumbnails": [{"url": "https://i.ytimg.com/vi/reupload002/hqdefault.jpg"}],
                    "link": "https://www.youtube.com/watch?v=reupload002",
                    "viewCount": {"short": "10M"},
                },
                {
                    "id": "reupload003",
                    "title": "Tum Hi Ho (Film Version)",
                    "duration": "4:20",
                    "channel": {"name": "T-Series"},
                    "thumbnails": [{"url": "https://i.ytimg.com/vi/reupload003/hqdefault.jpg"}],
                    "link": "https://www.youtube.com/watch?v=reupload003",
                    "viewCount": {"short": "20M"},
                },
                {
                    "id": "nextSong004",
                    "title": "Channa Mereya (Full Song)",
                    "duration": "4:49",
                    "channel": {"name": "Sony Music India"},
                    "thumbnails": [{"url": "https://i.ytimg.com/vi/nextSong004/hqdefault.jpg"}],
                    "link": "https://www.youtube.com/watch?v=nextSong004",
                    "viewCount": {"short": "200M"},
                },
            ]
        }
        with patch("violetmusic.core.youtube.VideosSearch") as mock_vs:
            mock_vs.return_value.next = AsyncMock(return_value=fake_results)
            cands = await yt_inst.search_related_candidates(
                video_id="",
                title="Tum Hi Ho (Aashiqui 2",  # truncated [:25] with unclosed '('
                channel_name="Arijit Singh",
                exclude_ids={"sameVid0001"},
                max_candidates=3,
            )

        self.assertEqual([c.id for c in cands], ["nextSong004"])

    async def test_autoplay_staged_duplicate_is_rejected_and_advances(self):
        chat_id = -100777111555
        calls = TgCall()
        last_media = Track(id="played00001", title="Kesariya (Official Video)", duration_sec=200, video=False)
        dup_staged = Track(id="dupUpload02", title="Kesariya (Lyrics) | Arijit", duration_sec=200, video=False)
        fresh_next = Track(id="freshNext03", title="Apna Bana Le", duration_sec=210, video=False)

        calls._history[chat_id].append("played00001")
        calls._title_history[chat_id].append(YouTube.normalize_title("Kesariya (Official Video)"))
        calls._staged_autoplay[chat_id] = dup_staged

        fake_msg = SimpleNamespace(id=777)
        with patch.object(calls, "_has_human_listeners", new_callable=AsyncMock, return_value=True), \
             patch("violetmusic.core.calls.yt.search_related_candidates", new_callable=AsyncMock, return_value=[fresh_next]) as mock_search, \
             patch("violetmusic.core.calls.utils.safe_send", new_callable=AsyncMock, return_value=fake_msg), \
             patch.object(calls, "resolve_playable_path", new_callable=AsyncMock, return_value=str(self.tmp_path / "fresh.opus")), \
             patch.object(calls, "play_media", new_callable=AsyncMock) as mock_play:
            ok = await calls._try_autoplay(chat_id, last_media)

        self.assertTrue(ok)
        mock_search.assert_awaited_once()
        self.assertEqual(mock_play.call_args.args[2].id, "freshNext03")
        self.assertNotIn(chat_id, calls._staged_autoplay)

    async def test_cookies_validation_and_atomic_save_fallback(self):
        yt_inst = YouTube()
        cookie_dir = self.tmp_path / "cookies"
        cookie_dir.mkdir(parents=True, exist_ok=True)
        yt_inst.cookie_dir = str(cookie_dir)

        # Empty and HTML files must be ignored; valid Netscape cookie file selected
        (cookie_dir / "empty.txt").write_text("", encoding="utf-8")
        (cookie_dir / "html_err.txt").write_text("<html><body>404</body></html>", encoding="utf-8")
        valid_cookie = cookie_dir / "valid.txt"
        valid_cookie.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tPREF\t1\n", encoding="utf-8")

        chosen = yt_inst.get_cookies()
        self.assertEqual(Path(chosen).name, "valid.txt")

        # Missing cookies returns None cleanly without raising
        valid_cookie.unlink()
        yt_inst.checked = False
        self.assertIsNone(yt_inst.get_cookies())

        # save_cookies handles network failure gracefully without crashing startup
        with patch("violetmusic.core.youtube.utils.validate_external_url", return_value=True), \
             patch("violetmusic.core.youtube.aiohttp.ClientSession", side_effect=RuntimeError("network down")):
            await yt_inst.save_cookies(["https://batbin.me/abc123"])
        self.assertIsNone(yt_inst.get_cookies())

    async def test_hot_disk_reaper_preserves_staged_autoplay_file(self):
        import os
        import time
        from violetmusic import anon
        from violetmusic.helpers import _media_cache

        orig_cache_dir = _media_cache.CACHE_AUDIO_DIR
        cache_dir = self.tmp_path / "cache_audio_p5"
        cache_dir.mkdir(parents=True, exist_ok=True)
        _media_cache.CACHE_AUDIO_DIR = cache_dir
        vid = "stagedKeep1"
        staged_opus = cache_dir / f"{vid}.opus"
        staged_opus.write_bytes(b"OggS" + b"x" * 20000)
        old_ts = time.time() - 2000
        os.utime(staged_opus, (old_ts, old_ts))

        await db.save_tg_cached_audio(vid, "FID_STAGED", -1001, 1)
        anon._staged_autoplay[-100888] = Track(id=vid, title="Staged", file_path=str(staged_opus))
        try:
            removed = await _media_cache.purge_hot_disk_cache(hot_ttl_seconds=900, orphan_ttl_seconds=1800)
            self.assertEqual(removed, 0)
            self.assertTrue(staged_opus.is_file())
        finally:
            anon._staged_autoplay.pop(-100888, None)
            _media_cache.CACHE_AUDIO_DIR = orig_cache_dir

    async def test_stop_and_queue_clear_evict_per_chat_state(self):
        chat_id = -100666555444
        calls = TgCall()
        _ = calls.get_vc_join_lock(chat_id)
        calls.bump_generation(chat_id)
        queue.add(chat_id, Track(id="stopVid0001", title="Stop Track"))

        fake_client = SimpleNamespace(leave_call=AsyncMock())
        with patch("violetmusic.core.calls.db.get_assistant", new_callable=AsyncMock, return_value=fake_client):
            await calls.stop(chat_id)

        self.assertNotIn(chat_id, queue.queues)
        self.assertNotIn(chat_id, calls._vc_join_locks)
        self.assertNotIn(chat_id, calls._chat_generation)


if __name__ == "__main__":
    unittest.main()
