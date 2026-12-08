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

    async def test_extract_audio_sync_skips_ffprobe_when_eq_or_limiter_enabled(self):
        from violetmusic.helpers import _media_cache

        orig_cache_dir = _media_cache.CACHE_AUDIO_DIR
        cache_dir = self.tmp_path / "eq_probe_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        _media_cache.CACHE_AUDIO_DIR = cache_dir
        try:
            yt_inst = YouTube()
            src = self.tmp_path / "raw_in.webm"
            src.write_bytes(b"12345")
            captured_cmds = []

            def _fake_run(cmd, **kwargs):
                captured_cmds.append(cmd)
                Path(cmd[-1]).write_bytes(b"OggS" + b"0" * 20480)
                return SimpleNamespace(returncode=0, stderr="")

            with patch.object(config, "AUDIO_VIBE_ENHANCE", True), \
                 patch.object(config, "AUDIO_PEAK_PROTECT", True), \
                 patch.object(yt_inst, "_probe_audio_sync", side_effect=AssertionError("ffprobe should be skipped")) as mock_probe, \
                 patch("violetmusic.core.youtube.subprocess.run", side_effect=_fake_run):
                out = yt_inst._extract_audio_sync(str(src), "eqProbeVid1", title="Sad Song", artist="Arijit")

            mock_probe.assert_not_called()
            self.assertIsNotNone(out)
            self.assertTrue(out.endswith(".m4a"))
            self.assertEqual(len(captured_cmds), 1)
            cmd_str = " ".join(captured_cmds[0])
            self.assertIn("-c:a aac", cmd_str)
            self.assertIn(config.AUDIO_BITRATE, cmd_str)
            self.assertIn("48000", cmd_str)
            self.assertIn("-movflags +faststart", cmd_str)
            self.assertIn("volume=-1.5dB", cmd_str)
            self.assertIn("highpass=f=32", cmd_str)
            self.assertIn("bass=g=0.5:f=95:w=0.65", cmd_str)
            self.assertIn("treble=g=-1.2:f=5000:w=0.7", cmd_str)
            self.assertIn("dynaudnorm=f=250:g=31:p=0.75:m=3.5:c=1", cmd_str)
            self.assertIn("alimiter=limit=0.812:attack=5:release=50", cmd_str)
            self.assertIn("aresample=48000", cmd_str)
            self.assertLess(cmd_str.index("aresample=48000"), cmd_str.index("alimiter="))
            self.assertNotIn("loudnorm=", cmd_str)
            self.assertNotIn("equalizer=", cmd_str)
        finally:
            _media_cache.CACHE_AUDIO_DIR = orig_cache_dir

    async def test_replay_reresolves_missing_local_file(self):
        chat_id = -100777222111
        await db.add_call(chat_id)
        queue.clear(chat_id)
        missing_path = str(self.tmp_path / "deleted.opus")
        repaired_path = self.tmp_path / "repaired.opus"
        repaired_path.write_bytes(b"OggS" + b"r" * 20000)

        track = Track(id="repVid00001", title="Replay Track", file_path=missing_path, video=False)
        queue.add(chat_id, track)

        calls = TgCall()
        fake_msg = SimpleNamespace(id=303)
        with patch("violetmusic.core.calls.app.send_message", new_callable=AsyncMock, return_value=fake_msg, create=True), \
             patch.object(calls, "resolve_playable_path", new_callable=AsyncMock, return_value=str(repaired_path)) as mock_res, \
             patch.object(calls, "play_media", new_callable=AsyncMock) as mock_play:
            await calls.replay(chat_id)

        mock_res.assert_awaited_once()
        mock_play.assert_awaited_once()
        self.assertEqual(track.file_path, str(repaired_path))

    async def test_manual_skip_bypasses_and_clears_loop(self):
        chat_id = -100777222222
        await db.add_call(chat_id)
        await db.set_loop(chat_id, 3)
        queue.clear(chat_id)
        queue.add(chat_id, Track(id="loopCurr001", title="Looping Track"))
        queue.add(chat_id, Track(id="loopNext002", title="Next Track", file_path="next.opus"))

        calls = TgCall()
        fake_msg = SimpleNamespace(id=404)
        with patch("violetmusic.core.calls.app.send_message", new_callable=AsyncMock, return_value=fake_msg, create=True), \
             patch.object(calls, "replay", new_callable=AsyncMock) as mock_replay, \
             patch.object(calls, "play_media", new_callable=AsyncMock) as mock_play:
            await calls.play_next(chat_id, bypass_loop=True)

        mock_replay.assert_not_awaited()
        mock_play.assert_awaited_once()
        self.assertEqual(mock_play.call_args.args[2].id, "loopNext002")
        self.assertEqual(await db.get_loop(chat_id), 0)

    async def test_anonymous_admin_from_user_none_does_not_crash(self):
        from pyrogram import enums
        from violetmusic.helpers._admins import admin_check, can_manage_vc
        from violetmusic.plugins import auth as auth_plugin

        anon_msg = SimpleNamespace(
            from_user=None,
            chat=SimpleNamespace(id=-100888111, type=enums.ChatType.SUPERGROUP),
            reply_text=AsyncMock(),
        )
        wrapped_admin = admin_check(AsyncMock())
        wrapped_vc = can_manage_vc(AsyncMock())
        self.assertFalse(await wrapped_admin(None, anon_msg))
        self.assertFalse(await wrapped_vc(None, anon_msg))
        await auth_plugin._admincache(None, anon_msg)

        # Also verify behavior when types.Message is a real class (not a stub) and when chat is missing
        class _FakeRealMessage:
            pass

        no_chat_update = SimpleNamespace(from_user=None, message=None)
        with patch("violetmusic.helpers._admins.types.Message", _FakeRealMessage):
            self.assertFalse(await wrapped_admin(None, anon_msg))
            self.assertFalse(await wrapped_vc(None, anon_msg))
            self.assertFalse(await wrapped_admin(None, no_chat_update))
            self.assertFalse(await wrapped_vc(None, no_chat_update))

    async def test_play_media_stops_on_fatal_assistant_or_permission_errors(self):
        class UserBannedInChannel(Exception):
            pass

        chat_id = -100777333001
        await db.add_call(chat_id)
        queue.clear(chat_id)
        opus_file = self.tmp_path / "fatal.opus"
        opus_file.write_bytes(b"OggS" + b"0" * 16000)
        track = Track(id="fatalVid001", title="Fatal Test", file_path=str(opus_file))
        queue.add(chat_id, track)

        calls = TgCall()
        fake_msg = SimpleNamespace(id=505)
        fake_client = SimpleNamespace(play=AsyncMock(side_effect=UserBannedInChannel()))

        with patch("violetmusic.core.calls.db.get_assistant", new_callable=AsyncMock, return_value=fake_client), \
             patch.object(calls, "play_next", new_callable=AsyncMock) as mock_next, \
             patch.object(calls, "stop", new_callable=AsyncMock) as mock_stop, \
             patch("violetmusic.core.calls.utils.safe_edit_message", new_callable=AsyncMock):
            await calls.play_media(chat_id, fake_msg, track)

        mock_stop.assert_awaited_once_with(chat_id)
        mock_next.assert_not_awaited()

    async def test_tgcall_history_is_bounded_for_long_run(self):
        calls = TgCall()
        for i in range(600):
            calls._record_history(-100000 - i, f"vid_{i:04d}", f"Title {i}")
        self.assertLessEqual(len(calls._history), 512)
        self.assertLessEqual(len(calls._title_history), 512)

    async def test_graceful_stop_closes_db_even_if_task_or_client_errors(self):
        import asyncio
        import violetmusic

        async def _boom_task():
            raise RuntimeError("bg task failed")

        bad_task = asyncio.create_task(_boom_task())
        await asyncio.sleep(0)
        orig_tasks = list(violetmusic.tasks)
        violetmusic.tasks.clear()
        violetmusic.tasks.append(bad_task)
        try:
            with patch.object(violetmusic.anon, "stop_all", new_callable=AsyncMock) as mock_stop_all, \
                 patch.object(violetmusic.app, "exit", new_callable=AsyncMock, side_effect=RuntimeError("exit fail")), \
                 patch.object(violetmusic.userbot, "exit", new_callable=AsyncMock), \
                 patch.object(violetmusic.db, "close", new_callable=AsyncMock) as mock_db_close, \
                 patch.object(violetmusic.thumb, "close", new_callable=AsyncMock):
                await violetmusic.stop()
            mock_stop_all.assert_awaited_once()
            mock_db_close.assert_awaited_once()
        finally:
            violetmusic.tasks.clear()
            violetmusic.tasks.extend(orig_tasks)

    async def test_periodic_media_cleanup_runs_wal_checkpoint(self):
        from violetmusic.helpers import _media_cache

        self.assertTrue(
            hasattr(_media_cache, "run_periodic_media_cleanup"),
            "Expected run_periodic_media_cleanup in _media_cache",
        )
        with patch.object(_media_cache, "purge_hot_disk_cache", new_callable=AsyncMock, return_value=0) as mock_hot, \
             patch.object(_media_cache, "purge_expired_media_cache", new_callable=AsyncMock, return_value=0) as mock_exp, \
             patch.object(db, "wal_checkpoint", new_callable=AsyncMock) as mock_wal:
            await _media_cache.run_periodic_media_cleanup()
        mock_hot.assert_awaited_once()
        mock_exp.assert_awaited_once()
        mock_wal.assert_awaited_once()

    async def test_delsudo_cannot_remove_owner(self):
        from violetmusic import app
        from violetmusic.plugins import sudoers as sudoers_plugin

        owner_id = 777000111
        orig_owner = app.owner
        fake_sudoers = {owner_id}
        try:
            app.owner = owner_id
            m = SimpleNamespace(
                command=["delsudo", str(owner_id)],
                reply_to_message=None,
                chat=SimpleNamespace(id=-100888222),
                from_user=SimpleNamespace(id=owner_id),
                reply_text=AsyncMock(),
                lang={
                    "user_not_found": "not found",
                    "sudo_rm": "removed {0}",
                    "sudo_not": "not sudo",
                },
            )
            fake_user = SimpleNamespace(id=owner_id, mention="@owner")
            with patch.object(app, "sudoers", fake_sudoers), \
                 patch.object(sudoers_plugin.utils, "extract_user", new_callable=AsyncMock, return_value=fake_user), \
                 patch.object(db, "del_sudo", new_callable=AsyncMock) as mock_del_sudo:
                await sudoers_plugin._sudo(None, m)
            self.assertIn(owner_id, fake_sudoers)
            mock_del_sudo.assert_not_awaited()
        finally:
            app.owner = orig_owner

    async def test_maintenance_mode_blocks_non_sudoer_callback_query(self):
        from pyrogram import StopPropagation
        from violetmusic import app
        from violetmusic.plugins import fsub as fsub_plugin

        self.assertTrue(
            hasattr(fsub_plugin, "_maintenance_callback_guard"),
            "Expected _maintenance_callback_guard in violetmusic.plugins.fsub",
        )
        orig_maint = db.maintenance_mode
        try:
            db.maintenance_mode = True
            query = SimpleNamespace(
                from_user=SimpleNamespace(id=999888777, is_bot=False),
                answer=AsyncMock(),
            )
            with self.assertRaises(StopPropagation):
                await fsub_plugin._maintenance_callback_guard(None, query)
            query.answer.assert_awaited_once()

            sudo_id = 123456789
            with patch.object(app, "sudoers", {sudo_id}):
                sudo_query = SimpleNamespace(
                    from_user=SimpleNamespace(id=sudo_id, is_bot=False),
                    answer=AsyncMock(),
                )
                await fsub_plugin._maintenance_callback_guard(None, sudo_query)
                sudo_query.answer.assert_not_awaited()
        finally:
            db.maintenance_mode = orig_maint

    async def test_blacklist_negative_group_id_not_added_to_bl_users(self):
        from violetmusic import app
        from violetmusic.plugins import blacklist as bl_plugin

        neg_group_id = -123456789
        fake_bl_users = set()
        m = SimpleNamespace(
            command=["blacklist", str(neg_group_id)],
            reply_to_message=None,
            chat=SimpleNamespace(id=-100888333),
            from_user=SimpleNamespace(id=111222333),
            reply_text=AsyncMock(),
            lang={
                "bl_usage": "usage",
                "bl_invalid": "invalid",
                "bl_already": "already",
                "bl_added": "added",
            },
        )
        with patch.object(app, "bl_users", fake_bl_users), \
             patch.object(db, "add_blacklist", new_callable=AsyncMock) as mock_add_bl:
            await bl_plugin._blacklist(None, m)
        mock_add_bl.assert_awaited_once_with(neg_group_id)
        self.assertNotIn(neg_group_id, fake_bl_users)

    async def test_calls_build_stream_uses_audio_quality_studio(self):
        import inspect
        import violetmusic.core.calls as calls_mod

        src = inspect.getsource(calls_mod.TgCall.play_media)
        self.assertIn("types.AudioQuality.HIGH", src)
        self.assertIn("VC_AUDIO_QUALITY", src)

    async def test_eq_profiles_all_end_with_alimiter(self):
        samples = [
            ("Sad Song", "Arijit Singh"),
            ("Romantic Love Song", "Atif Aslam"),
            ("Lofi Chill Beats", "Study"),
            ("Party Dance Club Remix", "DJ"),
            ("Instrumental Track", "Unknown"),
        ]
        seen_moods = set()
        for title, artist in samples:
            mood, filters = YouTube.get_eq_profile(title=title, artist=artist)
            seen_moods.add(mood)
            self.assertTrue(filters, f"Expected non-empty filters for {mood}")
            self.assertTrue(
                filters[-1].startswith("alimiter="),
                f"Expected alimiter at end of {mood} EQ profile, got {filters[-1]}",
            )
        self.assertEqual(seen_moods, {"sad", "romantic", "chill_lofi", "party_upbeat", "neutral"})

    async def test_config_initializes_vc_and_autoplay_fields(self):
        from config import Config

        cfg = Config()
        self.assertIsInstance(cfg.AUTO_LEAVE, bool)
        self.assertIsInstance(cfg.AUTO_END, bool)
        self.assertGreaterEqual(cfg.VC_IDLE_GRACE, 15)
        self.assertIsInstance(cfg.AUTOPLAY_DEFAULT, bool)
        self.assertGreaterEqual(cfg.AUTOPLAY_MAX_CONSECUTIVE, 1)
        self.assertEqual(cfg.AUDIO_BITRATE, "192k")
        self.assertGreaterEqual(cfg.VC_MUTE_LEAVE_SECONDS, 15)
        self.assertGreaterEqual(cfg.ASSISTANT_LEAVE_INACTIVE_SECONDS, 60)

    async def test_mute_watchdog_cancels_on_unmute_and_leaves_on_timeout(self):
        import asyncio

        chat_id = -100777444001
        await db.add_call(chat_id)
        calls = TgCall()

        with patch.object(calls, "stop", new_callable=AsyncMock) as mock_stop:
            calls.handle_assistant_mute_state(chat_id, True)
            self.assertIn(chat_id, calls._mute_leave_tasks)
            calls.handle_assistant_mute_state(chat_id, False)
            await asyncio.sleep(0)
            self.assertNotIn(chat_id, calls._mute_leave_tasks)
            mock_stop.assert_not_awaited()

            calls.schedule_mute_leave(chat_id, delay=0.01)
            mute_task = calls._mute_leave_tasks.get(chat_id)
            if mute_task is not None:
                await mute_task
            mock_stop.assert_awaited_once_with(chat_id)

    async def test_group_inactive_leave_cancels_on_play_and_protects_storage(self):
        import asyncio

        calls = TgCall()
        protected_id = config.STORAGE_CHANNEL_ID or -100999888777
        with patch.object(config, "STORAGE_CHANNEL_ID", protected_id):
            calls.schedule_group_leave(protected_id, delay=0.01)
            self.assertNotIn(protected_id, calls._group_leave_tasks)

        chat_id = -100777444002
        fake_ub = SimpleNamespace(leave_chat=AsyncMock())
        with patch("violetmusic.core.calls.db.get_client", new_callable=AsyncMock, return_value=fake_ub):
            calls.schedule_group_leave(chat_id, delay=0.05)
            self.assertIn(chat_id, calls._group_leave_tasks)
            calls.cancel_group_leave(chat_id)
            await asyncio.sleep(0.08)
            fake_ub.leave_chat.assert_not_awaited()

            calls.schedule_group_leave(chat_id, delay=0.01)
            leave_task = calls._group_leave_tasks.get(chat_id)
            if leave_task is not None:
                await leave_task
            fake_ub.leave_chat.assert_awaited_once_with(chat_id)

    async def test_extract_audio_sync_spotify_mastering_chain(self):
        from config import Config
        from violetmusic.helpers import _media_cache

        fresh_cfg = Config()
        self.assertEqual(fresh_cfg.AUDIO_BITRATE, "192k")
        orig_cache_dir = _media_cache.CACHE_AUDIO_DIR
        cache_dir = self.tmp_path / "compat_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        _media_cache.CACHE_AUDIO_DIR = cache_dir
        try:
            yt_inst = YouTube()
            src = self.tmp_path / "spotify_in.webm"
            src.write_bytes(b"12345")
            captured_cmds = []

            def _fake_run(cmd, **kwargs):
                captured_cmds.append(cmd)
                Path(cmd[-1]).write_bytes(b"ftypM4A" + b"0" * 20480)
                return SimpleNamespace(returncode=0, stderr="")

            with patch.object(config, "AUDIO_BITRATE", "192k"), \
                 patch.object(config, "AUDIO_VIBE_ENHANCE", True), \
                 patch.object(config, "AUDIO_PEAK_PROTECT", True), \
                 patch("violetmusic.core.youtube.subprocess.run", side_effect=_fake_run):
                out = yt_inst._extract_audio_sync(str(src), "spotVid0001", title="Romantic Song", artist="Atif")

            self.assertIsNotNone(out)
            self.assertTrue(out.endswith(".m4a"))
            cmd_str = " ".join(captured_cmds[0])
            self.assertIn("-c:a aac", cmd_str)
            self.assertIn("-threads 1", cmd_str)
            self.assertIn("-filter_threads 1", cmd_str)
            self.assertIn("-b:a 192k", cmd_str)
            self.assertIn("-ar 48000", cmd_str)
            self.assertIn("-ac 2", cmd_str)
            self.assertIn("-movflags +faststart", cmd_str)
            self.assertIn("volume=-1.5dB", cmd_str)
            self.assertIn("highpass=f=32", cmd_str)
            self.assertIn("bass=g=0.5:f=95:w=0.65", cmd_str)
            self.assertIn("treble=g=-1.2:f=5000:w=0.7", cmd_str)
            self.assertIn("dynaudnorm=f=250:g=31:p=0.75:m=3.5:c=1", cmd_str)
            self.assertIn("alimiter=limit=0.812:attack=5:release=50", cmd_str)
            self.assertIn("aresample=48000", cmd_str)
            self.assertLess(cmd_str.index("aresample=48000"), cmd_str.index("alimiter="))
            self.assertNotIn("loudnorm=", cmd_str)
            self.assertNotIn("equalizer=", cmd_str)

            # Backwards compatibility: .opus fallback when .m4a absent, .m4a preferred when both exist
            opus_old = cache_dir / "compat00001.opus"
            opus_old.write_bytes(b"OggS" + b"1" * 20000)
            self.assertEqual(_media_cache.find_cached_audio_on_disk("compat00001"), str(opus_old))
            m4a_new = cache_dir / "compat00001.m4a"
            m4a_new.write_bytes(b"ftypM4A" + b"2" * 20000)
            self.assertEqual(_media_cache.find_cached_audio_on_disk("compat00001"), str(m4a_new))
        finally:
            _media_cache.CACHE_AUDIO_DIR = orig_cache_dir

    async def test_ui_copy_has_no_7day_references_and_formats_cleanly(self):
        from violetmusic import app
        from violetmusic.plugins import start as start_plugin

        orig_name = getattr(app, "name", None)
        app.name = "Violet Music"
        try:
            for tab in start_plugin.HELP_TEXTS:
                rendered = start_plugin.build_help_caption(tab)
                self.assertNotIn("7-day", rendered.lower())
                self.assertNotIn("7 day", rendered.lower())
            self.assertIn("Permanent Telegram Cloud Storage", start_plugin.build_help_caption("audio"))
            pm_start = start_plugin.build_start_caption("Tester", private=True)
            gp_start = start_plugin.build_start_caption("Tester", private=False)
            self.assertNotIn("7-day", pm_start.lower())
            self.assertIn("Permanent Cloud Cache", pm_start)
            self.assertIn("Studio Audio", gp_start)
        finally:
            if orig_name is None and hasattr(app, "name"):
                delattr(app, "name")
            elif orig_name is not None:
                app.name = orig_name

    async def test_vc_audio_quality_config_and_lean_disk_stream_params(self):
        import inspect
        from pyrogram import types as pyro_types
        from pytgcalls import types as pytg_types
        from config import Config
        import violetmusic.core.calls as calls_mod

        fresh_cfg = Config()
        self.assertEqual(fresh_cfg.VC_AUDIO_QUALITY, "HIGH")
        src = inspect.getsource(calls_mod.TgCall.play_media)
        self.assertIn("VC_AUDIO_QUALITY", src)
        self.assertIn("types.AudioQuality.HIGH", src)
        self.assertIn("-probesize 65536 -analyzeduration 250000", src)
        self.assertIs(getattr(pytg_types.AudioQuality, fresh_cfg.VC_AUDIO_QUALITY), pytg_types.AudioQuality.HIGH)
        self.assertIs(getattr(pytg_types.AudioQuality, "STUDIO"), pytg_types.AudioQuality.STUDIO)
        self.assertIs(getattr(pytg_types.AudioQuality, "MEDIUM"), pytg_types.AudioQuality.MEDIUM)
        self.assertIs(getattr(pytg_types.AudioQuality, "INVALID", pytg_types.AudioQuality.HIGH), pytg_types.AudioQuality.HIGH)
        _ = pyro_types

    async def test_cached_url_skips_ytdlp_extraction_on_fast_path(self):
        from violetmusic.helpers import _media_cache

        vid = "fastPath001"
        orig_cache_dir = _media_cache.CACHE_AUDIO_DIR
        cache_dir = self.tmp_path / "fast_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        _media_cache.CACHE_AUDIO_DIR = cache_dir
        try:
            cached_m4a = cache_dir / f"{vid}.m4a"
            cached_m4a.write_bytes(b"ftypM4A" + b"0" * 20480)
            await db.save_tg_cached_audio(vid, "FID_FAST", -1001, 42, title="Fast Cached Title", duration=195)
            yt_inst = YouTube()
            with patch("violetmusic.core.youtube.yt_dlp.YoutubeDL", side_effect=AssertionError("yt-dlp should be skipped")):
                track = await yt_inst.search(f"https://www.youtube.com/watch?v={vid}", 777, video=False)
            self.assertIsNotNone(track)
            self.assertEqual(track.id, vid)
            self.assertEqual(track.file_path, str(cached_m4a))
            self.assertEqual(track.title, "Fast Cached Title")
        finally:
            _media_cache.CACHE_AUDIO_DIR = orig_cache_dir

    async def test_concurrent_download_prefetch_calls_deduplicated(self):
        import asyncio

        yt_inst = YouTube()
        call_count = 0

        async def _slow_dl(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            await asyncio.sleep(0.05)
            return str(self.tmp_path / "dedup.m4a")

        with patch.object(yt_inst, "_download_impl", side_effect=_slow_dl):
            res1, res2 = await asyncio.gather(
                yt_inst.download("dedupVid001", video=False),
                yt_inst.download("dedupVid001", video=False),
            )
        self.assertEqual(call_count, 1)
        self.assertEqual(res1, res2)

    async def test_now_playing_ui_error_does_not_block_or_crash_stream_start(self):
        import asyncio

        chat_id = -100777555001
        await db.add_call(chat_id)
        queue.clear(chat_id)
        m4a_file = self.tmp_path / "ui_nonblock.m4a"
        m4a_file.write_bytes(b"ftypM4A" + b"0" * 20480)
        track = Track(id="uiNonBlk001", title="UI Non-Block", file_path=str(m4a_file), duration="3:00")
        queue.add(chat_id, track)

        calls = TgCall()
        fake_msg = SimpleNamespace(id=606)
        fake_client = SimpleNamespace(play=AsyncMock())

        with patch("violetmusic.core.calls.db.get_assistant", new_callable=AsyncMock, return_value=fake_client), \
             patch("violetmusic.core.calls.utils.safe_edit_message", new_callable=AsyncMock, side_effect=RuntimeError("TG UI fail")), \
             patch("violetmusic.core.calls.utils.safe_send", new_callable=AsyncMock, side_effect=RuntimeError("TG send fail")):
            await calls.play_media(chat_id, fake_msg, track)
            await asyncio.sleep(0.02)

        fake_client.play.assert_awaited_once()
        self.assertIn(chat_id, calls._assistant_vc_connected)

    async def test_tg_cloud_upload_defers_during_active_playback_transition(self):
        import asyncio
        from violetmusic.core import perf

        vid = "isoUpload01"
        f_path = self.tmp_path / f"{vid}.m4a"
        f_path.write_bytes(b"ftypM4A" + b"1" * 20000)

        events: list[str] = []

        async def _fake_send_audio(**kwargs):
            events.append("upload_started")
            return SimpleNamespace(
                id=889,
                chat=SimpleNamespace(id=-1001234567890),
                audio=SimpleNamespace(file_id="ISO_FILE_ID"),
            )

        yt_inst = YouTube()
        with patch.object(config, "STORAGE_CHANNEL_ID", -1001234567890), \
             patch("violetmusic.app.send_audio", side_effect=_fake_send_audio):
            async with perf.playback_transition():
                events.append("playback_started")
                yt_inst.schedule_tg_upload(vid, str(f_path), title="Iso Track", duration=120)
                await asyncio.sleep(0.05)
                self.assertNotIn("upload_started", events)
                events.append("playback_finished")

            for _ in range(30):
                if "upload_started" in events and vid not in yt_inst._inflight_tg_uploads:
                    break
                await asyncio.sleep(0.02)

        self.assertEqual(events, ["playback_started", "playback_finished", "upload_started"])

    async def test_multi_group_play_media_paces_concurrent_tgcalls_play(self):
        import asyncio
        import time

        m4a_file = self.tmp_path / "pace_track.m4a"
        m4a_file.write_bytes(b"ftypM4A" + b"2" * 20480)
        calls = TgCall()
        shared_client = SimpleNamespace()
        play_timestamps: list[float] = []

        async def _fake_play(**kwargs):
            play_timestamps.append(time.monotonic())

        shared_client.play = _fake_play
        chat_ids = [-100777666001, -100777666002, -100777666003]
        for cid in chat_ids:
            await db.add_call(cid)
            queue.clear(cid)
            queue.add(cid, Track(id="paceVid0001", title="Pace Track", file_path=str(m4a_file), duration="2:00"))

        with patch("violetmusic.core.calls.db.get_assistant", new_callable=AsyncMock, return_value=shared_client):
            await asyncio.gather(
                *[
                    calls.play_media(cid, SimpleNamespace(id=idx + 1), queue.get_current(cid))
                    for idx, cid in enumerate(chat_ids)
                ]
            )

        self.assertEqual(len(play_timestamps), 3)
        deltas = [play_timestamps[i + 1] - play_timestamps[i] for i in range(len(play_timestamps) - 1)]
        for delta in deltas:
            self.assertGreaterEqual(delta, 0.045)

    async def test_extract_audio_sync_skips_ffmpeg_when_m4a_exists_and_strips_metadata(self):
        from violetmusic.helpers import _media_cache

        orig_cache_dir = _media_cache.CACHE_AUDIO_DIR
        cache_dir = self.tmp_path / "post_opt_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        _media_cache.CACHE_AUDIO_DIR = cache_dir
        try:
            vid = "existM4a001"
            existing_out = cache_dir / f"{vid}.m4a"
            existing_out.write_bytes(b"ftypM4A" + b"e" * 20000)
            redundant_src = self.tmp_path / f"{vid}.webm"
            redundant_src.write_bytes(b"webm_dummy")

            yt_inst = YouTube()
            with patch("violetmusic.core.youtube.subprocess.run", side_effect=AssertionError("FFmpeg should be skipped")):
                res = yt_inst._extract_audio_sync(str(redundant_src), vid, title="Already Mastered")
            self.assertEqual(res, str(existing_out))
            self.assertFalse(redundant_src.exists())

            fresh_vid = "freshMeta01"
            fresh_src = self.tmp_path / f"{fresh_vid}.webm"
            fresh_src.write_bytes(b"webm_dummy_2")
            captured = []

            def _fake_run(cmd, **kwargs):
                captured.append(cmd)
                Path(cmd[-1]).write_bytes(b"ftypM4A" + b"f" * 20000)
                return SimpleNamespace(returncode=0, stderr="")

            with patch.object(config, "AUDIO_BITRATE", "192k"), \
                 patch.object(config, "AUDIO_VIBE_ENHANCE", True), \
                 patch.object(config, "AUDIO_PEAK_PROTECT", True), \
                 patch("violetmusic.core.youtube.subprocess.run", side_effect=_fake_run):
                out2 = yt_inst._extract_audio_sync(str(fresh_src), fresh_vid, title="Balanced Song")

            self.assertEqual(out2, str(cache_dir / f"{fresh_vid}.m4a"))
            cmd_str = " ".join(captured[0])
            self.assertIn("-sn -dn -map_metadata -1", cmd_str)
            self.assertIn("-threads 1", cmd_str)
            self.assertIn("-filter_threads 1", cmd_str)
            self.assertIn("-c:a aac", cmd_str)
            self.assertIn("-b:a 192k", cmd_str)
            self.assertIn("volume=-1.5dB", cmd_str)
            self.assertIn("highpass=f=32", cmd_str)
            self.assertIn("alimiter=limit=0.812:attack=5:release=50", cmd_str)
            self.assertIn("aresample=48000", cmd_str)
            self.assertLess(cmd_str.index("aresample=48000"), cmd_str.index("alimiter="))
            self.assertNotIn("loudnorm=", cmd_str)
            self.assertNotIn("equalizer=", cmd_str)
        finally:
            _media_cache.CACHE_AUDIO_DIR = orig_cache_dir

    async def test_low_priority_extract_and_prefetch_defer_during_playback_transition(self):
        import asyncio
        import importlib
        import sys
        from violetmusic.core import perf

        orig_misc = sys.modules.get("violetmusic.plugins.misc")
        if orig_misc is None or not hasattr(orig_misc, "_prefetch_upcoming"):
            sys.modules.pop("violetmusic.plugins.misc", None)
            misc_plugin = importlib.import_module("violetmusic.plugins.misc")
        else:
            misc_plugin = orig_misc

        try:
            yt_inst = YouTube()
            events: list[str] = []

            def _fake_sync(source_path, video_id, title="", artist=""):
                events.append("extract_started")
                return str(self.tmp_path / f"{video_id}.m4a")

            chat_id = -100777888001
            await db.add_call(chat_id)
            queue.clear(chat_id)
            queue.add(chat_id, Track(id="currPlay001", title="Current", file_path="curr.m4a"))
            queue.add(chat_id, Track(id="nextPref002", title="Next Prefetch"))

            with patch.object(yt_inst, "_extract_audio_sync", side_effect=_fake_sync), \
                 patch.object(misc_plugin.anon, "resolve_playable_path", new_callable=AsyncMock, side_effect=lambda *a, **kw: events.append("prefetch_started") or "pref.m4a"):
                async with perf.playback_transition():
                    events.append("transition_start")
                    ext_task = asyncio.create_task(
                        yt_inst._extract_audio("in.webm", "lowExt001", priority=perf.PRIORITY_LOW)
                    )
                    pref_task = asyncio.create_task(misc_plugin._prefetch_upcoming(chat_id, lookahead=1))
                    await asyncio.sleep(0.05)
                    self.assertEqual(events, ["transition_start"])
                    events.append("transition_end")
                await asyncio.gather(ext_task, pref_task)

            self.assertEqual(events[:2], ["transition_start", "transition_end"])
            self.assertIn("extract_started", events[2:])
            self.assertIn("prefetch_started", events[2:])
        finally:
            if orig_misc is not None and sys.modules.get("violetmusic.plugins.misc") is not orig_misc:
                sys.modules["violetmusic.plugins.misc"] = orig_misc

    async def test_yt_extractor_args_lean_clients_and_slow_tgcalls_play_warning(self):
        args_nocookie = YouTube._yt_extractor_args(None)["youtube"]
        self.assertEqual(args_nocookie["player_client"], ["android_vr", "default", "web_safari"])
        self.assertIn("hls", args_nocookie["skip"])

        args_cookie = YouTube._yt_extractor_args("cookies.txt")["youtube"]
        self.assertEqual(args_cookie["player_client"], ["tv", "web_safari", "default"])
        self.assertNotIn("hls", args_cookie["skip"])

        chat_id = -100777999001
        await db.add_call(chat_id)
        queue.clear(chat_id)
        m4a_file = self.tmp_path / "slow_tgcalls.m4a"
        m4a_file.write_bytes(b"ftypM4A" + b"s" * 20480)
        track = Track(id="slowTg00001", title="Slow Spike", file_path=str(m4a_file), duration="2:00")
        queue.add(chat_id, track)

        calls = TgCall()
        fake_msg = SimpleNamespace(id=707)
        t_now = 100.0

        async def _slow_play(**kwargs):
            nonlocal t_now
            t_now += 0.65

        fake_client = SimpleNamespace(play=AsyncMock(side_effect=_slow_play))
        fake_ub = SimpleNamespace(resolve_peer=AsyncMock())

        with patch("violetmusic.core.calls.db.get_assistant", new_callable=AsyncMock, return_value=fake_client), \
             patch("violetmusic.core.calls.db.get_client", new_callable=AsyncMock, return_value=fake_ub), \
             patch("violetmusic.core.calls.time.perf_counter", side_effect=lambda: t_now), \
             patch("violetmusic.core.calls.logger.warning") as mock_warn:
            await calls.play_media(chat_id, fake_msg, track)

        fake_ub.resolve_peer.assert_awaited_once_with(chat_id)
        self.assertIn(chat_id, calls._assistant_member_chats)
        warn_msgs = [str(call.args[0]) for call in mock_warn.call_args_list]
        self.assertTrue(any("Slow tgcalls_play detected" in msg for msg in warn_msgs))

    async def test_slow_tg_cache_download_times_out_cleans_partial_preserves_row_and_falls_back_to_disk_dl(self):
        import asyncio
        import os
        from violetmusic.helpers import _media_cache

        vid = "slowTgHit01"
        orig_cache_dir = _media_cache.CACHE_AUDIO_DIR
        cache_dir = self.tmp_path / "tg_timeout_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        _media_cache.CACHE_AUDIO_DIR = cache_dir
        try:
            await db.save_tg_cached_audio(vid, "FID_SLOW", -1001, 55, title="Slow TG Cache", duration=180)
            partial_file = cache_dir / f"{vid}.m4a"
            partial_temp = cache_dir / f"{vid}.m4a.temp"
            cold_file = self.tmp_path / f"{vid}_cold.m4a"
            cold_file.write_bytes(b"ftypM4A" + b"c" * 20480)

            async def _stalling_download(*args, file_name=None, **kwargs):
                Path(file_name).write_bytes(b"partial")
                Path(f"{file_name}.temp").write_bytes(b"temp")
                await asyncio.sleep(1.0)
                return file_name

            calls = TgCall()
            calls.TG_CACHE_DL_TIMEOUT = 0.05
            track = Track(id=vid, title="Slow TG Cache", duration_sec=180, video=False)

            with patch("violetmusic.core.calls.app.get_messages", new_callable=AsyncMock, side_effect=RuntimeError("skip msg"), create=True), \
                 patch("violetmusic.core.calls.app.download_media", side_effect=_stalling_download, create=True), \
                 patch("violetmusic.core.calls.yt.search_assistant_storage_channel", new_callable=AsyncMock, return_value=None), \
                 patch("violetmusic.core.calls.yt.prepare_progressive_or_full", new_callable=AsyncMock, return_value=(str(cold_file), False)) as mock_cold:
                resolved = await calls.resolve_playable_path(track)

            self.assertEqual(resolved, str(cold_file))
            mock_cold.assert_awaited_once()
            self.assertFalse(partial_file.exists())
            self.assertFalse(partial_temp.exists())
            # Timeout must NOT wipe valid SQLite cloud metadata
            self.assertIsNotNone(await _media_cache.get_tg_cached_audio(vid))
        finally:
            _media_cache.CACHE_AUDIO_DIR = orig_cache_dir

    async def test_tgcalls_play_active_switch_skips_resolve_and_seek_skips_pace(self):
        chat_id = -100777999002
        await db.add_call(chat_id)
        queue.clear(chat_id)
        m4a_file = self.tmp_path / "active_switch.m4a"
        m4a_file.write_bytes(b"ftypM4A" + b"a" * 20480)
        track = Track(id="actSw000001", title="Active Switch", file_path=str(m4a_file), duration="2:00")
        queue.add(chat_id, track)

        calls = TgCall()
        calls._assistant_vc_connected.add(chat_id)
        t_now = 200.0

        async def _slow_seek_play(**kwargs):
            nonlocal t_now
            t_now += 0.60

        fake_client = SimpleNamespace(play=AsyncMock(side_effect=_slow_seek_play))
        fake_ub = SimpleNamespace(resolve_peer=AsyncMock())

        with patch("violetmusic.core.calls.db.get_assistant", new_callable=AsyncMock, return_value=fake_client), \
             patch("violetmusic.core.calls.db.get_client", new_callable=AsyncMock, return_value=fake_ub), \
             patch.object(calls, "_pace_tgcalls_play", new_callable=AsyncMock) as mock_pace, \
             patch("violetmusic.core.calls.time.perf_counter", side_effect=lambda: t_now), \
             patch("violetmusic.core.calls.logger.warning") as mock_warn:
            await calls.play_media(chat_id, SimpleNamespace(id=808), track, seek_time=30)

        fake_ub.resolve_peer.assert_not_awaited()
        mock_pace.assert_not_awaited()
        slow_calls = [call for call in mock_warn.call_args_list if "Slow tgcalls_play detected" in str(call.args[0])]
        self.assertEqual(len(slow_calls), 1)
        self.assertEqual(slow_calls[0].args[3], "active_switch")
        self.assertEqual(slow_calls[0].args[5], "HIGH")

    async def test_pytgcalls_audio_quality_baseline_and_ffmpeg_diagnostics(self):
        import inspect
        import os
        from violetmusic.core import perf
        import violetmusic.core.calls as calls_mod

        details = TgCall.inspect_pytgcalls_audio_quality()
        self.assertEqual(details["requested"], "HIGH")
        self.assertNotEqual(details["requested"], "MEDIUM")

        perf.set_active_ffmpeg_pid(os.getpid())
        try:
            diag = perf.get_ffmpeg_diagnostics()
            self.assertEqual(diag["pid"], os.getpid())
            self.assertGreaterEqual(diag["elapsed_s"], 0.0)
            for k in ("live_ffmpeg", "live_pids", "live_cpu_pct", "loop_lag_ms", "cpu_per_core"):
                self.assertIn(k, diag)
        finally:
            perf.set_active_ffmpeg_pid(None)

        src = inspect.getsource(calls_mod.TgCall.play_media)
        self.assertIn("-probesize 65536 -analyzeduration 250000", src)
        self.assertNotIn("-threads 1", src)
        self.assertNotIn("-af ", src)

    async def test_autoplay_stage_b_settles_before_cold_download(self):
        import asyncio

        chat_id = -100777999003
        await db.set_autoplay(chat_id, True)
        calls = TgCall()
        calls.AUTOPLAY_STAGE_B_SETTLE_SEC = 0.06
        curr = Track(id="currSett01", title="Current Song", duration_sec=180, video=False)
        uncached = Track(id="uncachStgB1", title="Uncached Stage B", duration_sec=190, video=False)
        events = []

        async def _fake_resolve(cand, cache_only=False, **kwargs):
            if cache_only:
                events.append("stage_a")
                return None
            events.append("stage_b")
            return str(self.tmp_path / "stage_b.m4a")

        with patch.object(calls, "_has_human_listeners", new_callable=AsyncMock, return_value=True), \
             patch("violetmusic.core.calls.yt.search_related_candidates", new_callable=AsyncMock, return_value=[uncached]), \
             patch.object(calls, "resolve_playable_path", side_effect=_fake_resolve):
            calls.schedule_autoplay_prefetch(chat_id, curr)
            await asyncio.sleep(0.02)
            self.assertEqual(events, ["stage_a"])
            await calls._autoplay_prefetch_tasks[chat_id]

        self.assertEqual(events, ["stage_a", "stage_b"])

    async def test_prefetch_enabled_toggle_and_play_media_stage_timing_diagnostics(self):
        import importlib
        import sys
        from config import Config

        self.assertTrue(Config().PREFETCH_ENABLED)
        orig_misc = sys.modules.get("violetmusic.plugins.misc")
        if orig_misc is None or not hasattr(orig_misc, "_prefetch_tasks"):
            sys.modules.pop("violetmusic.plugins.misc", None)
            misc_plugin = importlib.import_module("violetmusic.plugins.misc")
        else:
            misc_plugin = orig_misc

        try:
            chat_id = -100777999004
            await db.add_call(chat_id)
            queue.clear(chat_id)
            m4a_file = self.tmp_path / "stage_timing.m4a"
            m4a_file.write_bytes(b"ftypM4A" + b"t" * 20480)
            track = Track(id="stageTm0001", title="Stage Track", file_path=str(m4a_file), duration="2:00")
            queue.add(chat_id, track)
            queue.add(chat_id, Track(id="stageNext02", title="Next Queued"))

            calls = TgCall()
            with patch.object(config, "PREFETCH_ENABLED", False), \
                 patch.object(calls, "schedule_autoplay_prefetch", wraps=calls.schedule_autoplay_prefetch):
                calls.schedule_autoplay_prefetch(chat_id, track)
                self.assertNotIn(chat_id, calls._autoplay_prefetch_tasks)
                misc_plugin.schedule_prefetch(chat_id, lookahead=1)
                self.assertNotIn(chat_id, misc_plugin._prefetch_tasks)

            fake_client = SimpleNamespace(play=AsyncMock())
            with patch("violetmusic.core.calls.db.get_assistant", new_callable=AsyncMock, return_value=fake_client), \
                 patch("violetmusic.core.calls.logger.info") as mock_info:
                await calls.play_media(chat_id, SimpleNamespace(id=909), track)

            pm_logs = [str(call.args[0]) for call in mock_info.call_args_list if call.args and "play_media chat=" in str(call.args[0])]
            self.assertEqual(len(pm_logs), 1)
            for token in ("lock=%.0fms", "peer=%.0fms", "pace=%.0fms", "live_ffmpeg=%s", "bg_ffmpeg=%s", "loop_lag=%sms"):
                self.assertIn(token, pm_logs[0])
        finally:
            if orig_misc is not None and sys.modules.get("violetmusic.plugins.misc") is not orig_misc:
                sys.modules["violetmusic.plugins.misc"] = orig_misc

    async def test_ytdlp_format_unavailable_triggers_broad_fallback_and_preserves_audio_priority(self):
        from yt_dlp.utils import DownloadError
        from violetmusic.core.youtube import YouTube

        primary_fmt = YouTube._yt_format_selector(False, broad=False)
        self.assertTrue(
            primary_fmt.startswith(
                "bestaudio[ext=webm][acodec=opus]/bestaudio[acodec=opus]/bestaudio[ext=m4a]/bestaudio[acodec!*=iamf]/bestaudio/"
            )
        )
        self.assertTrue(primary_fmt.endswith("/bestaudio*/best[acodec!*=iamf]/best"))

        yt_inst = YouTube()
        video_id = "fmtFallb001"
        fallback_media = self.tmp_path / f"{video_id}.m4a"
        fallback_media.write_bytes(b"ftypM4A" + b"a" * 20480)
        seen_opts: list[dict] = []

        class _FakeYDL:
            def __init__(self, opts):
                self._opts = opts
                seen_opts.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=True):
                if len(seen_opts) == 1:
                    raise DownloadError(
                        "ERROR: [youtube] fmtFallb001: Requested format is not available."
                    )
                if not download:
                    return {
                        "url": "https://cdn.example/stream.m4a",
                        "title": "Fallback Song",
                        "duration": 180,
                        "channel": "Artist",
                    }
                return {
                    "title": "Fallback Song",
                    "channel": "Artist",
                    "duration": 180,
                    "ext": "m4a",
                    "acodec": "mp4a.40.2",
                }

            def prepare_filename(self, info):
                return str(fallback_media)

        with patch("yt_dlp.YoutubeDL", side_effect=lambda opts: _FakeYDL(opts)), \
             patch.object(yt_inst, "get_cookies", return_value=None), \
             patch.object(yt_inst, "_extract_audio", new_callable=AsyncMock, return_value=str(fallback_media)), \
             patch.object(yt_inst, "schedule_tg_upload"), \
             patch("violetmusic.helpers._media_cache.put_cached_audio", new_callable=AsyncMock), \
             patch("violetmusic.core.youtube.logger.warning") as mock_warn:
            out_path = await yt_inst._download_impl(video_id, video=False)

        self.assertEqual(out_path, str(fallback_media))
        self.assertEqual(len(seen_opts), 2)
        self.assertNotIn("dash", seen_opts[1]["extractor_args"]["youtube"]["skip"])
        warn_texts = " | ".join(
            str(c.args[0] % c.args[1:]) if len(c.args) > 1 else str(c.args[0])
            for c in mock_warn.call_args_list
            if c.args
        )
        self.assertIn("format_unavailable", warn_texts)

        # Also verify get_stream_url retries once on format unavailability
        seen_opts.clear()
        yt_inst._stream_url_cache.clear()
        with patch("yt_dlp.YoutubeDL", side_effect=lambda opts: _FakeYDL(opts)), \
             patch.object(yt_inst, "get_cookies", return_value=None):
            stream_url = await yt_inst.get_stream_url("fmtFallb002")

        self.assertEqual(stream_url, "https://cdn.example/stream.m4a")
        self.assertEqual(len(seen_opts), 2)

    async def test_autoplay_recovery_searches_fallback_and_remains_bounded(self):
        chat_id = -100777999005
        queue.clear(chat_id)
        calls = TgCall()
        last_media = Track(id="seedTrack01", title="Seed Song", duration_sec=200, video=False)
        status_msg = SimpleNamespace(id=505)

        bad_cands = [
            Track(id="badCand0001", title="Bad 1", duration_sec=180),
            Track(id="badCand0002", title="Bad 2", duration_sec=180),
            Track(id="badCand0003", title="Bad 3", duration_sec=180),
        ]
        good_cand = Track(id="goodCand004", title="Good Recovery Song", duration_sec=210)
        good_path = str(self.tmp_path / "goodCand004.m4a")

        async def _fake_resolve_recovery(cand, **kwargs):
            return good_path if cand.id == "goodCand004" else None

        from violetmusic import yt as shared_yt
        shared_yt._failed_track_cooldown.clear()
        try:
            with patch.object(calls, "_has_human_listeners", new_callable=AsyncMock, return_value=True), \
                 patch("violetmusic.core.calls.utils.safe_send", new_callable=AsyncMock, return_value=status_msg), \
                 patch(
                     "violetmusic.core.calls.yt.search_related_candidates",
                     new_callable=AsyncMock,
                     side_effect=[bad_cands, [good_cand]],
                 ) as mock_search, \
                 patch.object(calls, "resolve_playable_path", side_effect=_fake_resolve_recovery), \
                 patch.object(calls, "play_media", new_callable=AsyncMock) as mock_play:
                ok = await calls._try_autoplay(chat_id, last_media)

            self.assertTrue(ok)
            self.assertEqual(mock_search.await_count, 2)
            self.assertEqual(mock_play.await_count, 1)
            self.assertEqual(mock_play.await_args.args[2].id, "goodCand004")
            for b in bad_cands:
                self.assertTrue(shared_yt.is_track_in_cooldown(b.id))
                self.assertNotIn(b.id, calls._history[chat_id])

            # Verify bounded termination when all primary + recovery candidates fail
            chat_id_fail = -100777999006
            queue.clear(chat_id_fail)
            bad_primary = [Track(id=f"failP0000{i}", title=f"Fail P {i}") for i in range(6)]
            bad_recovery = [Track(id=f"failR0000{i}", title=f"Fail R {i}") for i in range(4)]

            with patch.object(calls, "_has_human_listeners", new_callable=AsyncMock, return_value=True), \
                 patch("violetmusic.core.calls.utils.safe_send", new_callable=AsyncMock, return_value=status_msg), \
                 patch("violetmusic.core.calls.utils.safe_edit_message", new_callable=AsyncMock) as mock_edit, \
                 patch(
                     "violetmusic.core.calls.yt.search_related_candidates",
                     new_callable=AsyncMock,
                     side_effect=[bad_primary, bad_recovery],
                 ), \
                 patch.object(calls, "resolve_playable_path", new_callable=AsyncMock, return_value=None) as mock_res:
                ok_fail = await calls._try_autoplay(chat_id_fail, last_media)

            self.assertFalse(ok_fail)
            self.assertLessEqual(mock_res.await_count, 5)
            self.assertTrue(mock_edit.await_count >= 1)
        finally:
            shared_yt._failed_track_cooldown.clear()

    async def test_pytgcalls_decorators_log_premature_stream_end_and_unhandled_updates(self):
        import time
        from pytgcalls import types

        handlers = []

        class _FakeClient:
            def on_update(self):
                def _reg(fn):
                    handlers.append(fn)
                    return fn
                return _reg

        calls = TgCall()
        await calls.decorators(_FakeClient())
        self.assertEqual(len(handlers), 1)
        update_handler = handlers[0]

        chat_id = -100777999007
        calls._stream_started_at[chat_id] = time.monotonic() - 12.0
        calls._stream_expected_sec[chat_id] = 180

        class _PrematureEnded(types.StreamEnded):
            def __init__(self, cid):
                self.chat_id = cid
                self.stream_type = types.StreamEnded.Type.AUDIO

        class _WeirdChatUpdate(types.ChatUpdate):
            def __init__(self, cid):
                self.chat_id = cid
                self.status = "UNEXPECTED_STATUS"

        class _TransportErrorUpdate(types.Update):
            def __init__(self, cid):
                self.chat_id = cid
                self.status = "DISCONNECTED"
                self.error = "ICE_FAILED"

        with patch.object(calls, "play_next", new_callable=AsyncMock) as mock_next, \
             patch("violetmusic.core.calls.logger.warning") as mock_warn:
            await update_handler(None, _PrematureEnded(chat_id))
            await update_handler(None, _WeirdChatUpdate(chat_id))
            await update_handler(None, _TransportErrorUpdate(chat_id))

        self.assertEqual(mock_next.await_count, 1)
        warn_msgs = [str(c.args[0]) for c in mock_warn.call_args_list if c.args]
        self.assertTrue(any("Premature StreamEnded" in m for m in warn_msgs))
        self.assertTrue(any("Unhandled ChatUpdate" in m for m in warn_msgs))
        self.assertTrue(any("Unhandled PyTgCalls update" in m for m in warn_msgs))

    async def test_ytdlp_http_403_triggers_fresh_extraction_and_sanitizes_secrets(self):
        from yt_dlp.utils import DownloadError
        from violetmusic.core.youtube import YouTube, sanitize_error

        sanitized = sanitize_error(
            "HTTP Error 403 on https://rr3---sn.googlevideo.com/videoplayback?sig=SECRET123 Cookie: SID=abc Authorization: Bearer tok"
        )
        self.assertNotIn("SECRET123", sanitized)
        self.assertNotIn("SID=abc", sanitized)
        self.assertNotIn("Bearer tok", sanitized)
        self.assertIn("<url>", sanitized)
        self.assertIn("<redacted>", sanitized)

        from violetmusic.helpers import _media_cache

        orig_cache_dir = _media_cache.CACHE_AUDIO_DIR
        cache_dir = self.tmp_path / "http403_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        _media_cache.CACHE_AUDIO_DIR = cache_dir
        try:
            yt_inst = YouTube()
            vid = "http403Rec1"
            raw_dl = self.tmp_path / f"{vid}.webm"
            raw_dl.write_bytes(b"OggS" + b"h" * 20480)
            expected_m4a = cache_dir / f"{vid}.m4a"
            attempts: list[dict] = []

            class _Fake403YDL:
                def __init__(self, opts):
                    self._opts = opts
                    attempts.append(opts)

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def extract_info(self, url, download=True):
                    if len(attempts) == 1:
                        raise DownloadError(
                            "ERROR: unable to download video data: HTTP Error 403: Forbidden at https://signed.example/videoplayback?sig=TOPSECRET"
                        )
                    return {
                        "title": "Recovered Track",
                        "channel": "Channel",
                        "duration": 200,
                        "ext": "webm",
                        "acodec": "opus",
                    }

                def prepare_filename(self, info):
                    return str(raw_dl)

            def _fake_ffmpeg(cmd, *args, **kwargs):
                Path(cmd[-1]).write_bytes(b"ftypM4A" + b"m" * 20480)
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with patch("yt_dlp.YoutubeDL", side_effect=lambda opts: _Fake403YDL(opts)), \
                 patch.object(yt_inst, "get_cookies", return_value=None), \
                 patch("violetmusic.core.youtube.subprocess.run", side_effect=_fake_ffmpeg), \
                 patch.object(yt_inst, "schedule_tg_upload"), \
                 patch("violetmusic.core.youtube.logger.warning") as mock_warn:
                out_path = await yt_inst._download_impl(vid, video=False)

            self.assertEqual(out_path, str(expected_m4a))
            self.assertTrue(expected_m4a.is_file() and expected_m4a.stat().st_size > 10240)
            self.assertEqual(len(attempts), 2)
            self.assertFalse(attempts[1]["cachedir"])
            self.assertNotEqual(
                attempts[0]["extractor_args"]["youtube"]["player_client"],
                attempts[1]["extractor_args"]["youtube"]["player_client"],
            )
            warn_texts = " | ".join(str(c.args[0] % c.args[1:]) if len(c.args) > 1 else str(c.args[0]) for c in mock_warn.call_args_list if c.args)
            self.assertNotIn("TOPSECRET", warn_texts)
            self.assertIn("http_403", warn_texts)

            # All 3 recovery attempts fail with 403 -> clean bounded exit returning None
            attempts.clear()

            class _Always403YDL(_Fake403YDL):
                def extract_info(self, url, download=True):
                    raise DownloadError("HTTP Error 403: Forbidden")

            with patch("yt_dlp.YoutubeDL", side_effect=lambda opts: _Always403YDL(opts)), \
                 patch.object(yt_inst, "get_cookies", return_value=None):
                fail_path = await yt_inst._download_impl("http403Fail", video=False)

            self.assertIsNone(fail_path)
            self.assertEqual(len(attempts), 3)
        finally:
            _media_cache.CACHE_AUDIO_DIR = orig_cache_dir

    async def test_prefetch_disabled_allows_normal_autoplay_and_releases_locks(self):
        from violetmusic.helpers import utils

        chat_id = -100777999008
        queue.clear(chat_id)
        await db.add_call(chat_id)
        await db.set_autoplay(chat_id, True)
        finished = Track(id="pfOffSeed01", title="Seed Song", duration_sec=180)
        queue.add(chat_id, finished)

        cand_bad = Track(id="pfOffBad001", title="Broken Track")
        cand_good = Track(id="pfOffGood02", title="Working Track")
        good_file = self.tmp_path / "pfOffGood02.m4a"
        good_file.write_bytes(b"ftypM4A" + b"p" * 20480)

        calls = TgCall()

        async def _fake_resolve(cand, **kwargs):
            return str(good_file) if cand.id == "pfOffGood02" else None

        from violetmusic import yt as shared_yt
        shared_yt._failed_track_cooldown.clear()
        try:
            with patch.object(config, "PREFETCH_ENABLED", False), \
                 patch.object(calls, "_has_human_listeners", new_callable=AsyncMock, return_value=True), \
                 patch("violetmusic.core.calls.utils.safe_send", new_callable=AsyncMock, return_value=SimpleNamespace(id=77)), \
                 patch(
                     "violetmusic.core.calls.yt.search_related_candidates",
                     new_callable=AsyncMock,
                     return_value=[cand_bad, cand_good],
                 ), \
                 patch.object(calls, "resolve_playable_path", side_effect=_fake_resolve), \
                 patch.object(calls, "play_media", new_callable=AsyncMock) as mock_play:
                calls.schedule_autoplay_prefetch(chat_id, finished)
                self.assertNotIn(chat_id, calls._autoplay_prefetch_tasks)
                async with utils.get_chat_lock(chat_id):
                    await calls.play_next(chat_id)

            self.assertFalse(utils.get_chat_lock(chat_id).locked())
            self.assertEqual(mock_play.await_count, 1)
            self.assertEqual(mock_play.await_args.args[2].id, "pfOffGood02")
            self.assertTrue(shared_yt.is_track_in_cooldown("pfOffBad001"))
            self.assertNotIn("pfOffBad001", calls._history[chat_id])
        finally:
            shared_yt._failed_track_cooldown.clear()

    async def test_partial_download_rejected_and_not_cached_or_played(self):
        from violetmusic.core.youtube import YouTube

        yt_inst = YouTube()
        vid = "partVid0001"
        partial_file = self.tmp_path / f"{vid}.webm"
        partial_file.write_bytes(b"partial-1234")  # <= 10240 bytes

        class _PartialYDL:
            def __init__(self, opts):
                self._opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=True):
                return {"title": "Partial Song", "duration": 120, "ext": "webm"}

            def prepare_filename(self, info):
                return str(partial_file)

        with patch("yt_dlp.YoutubeDL", side_effect=lambda opts: _PartialYDL(opts)), \
             patch.object(yt_inst, "get_cookies", return_value=None), \
             patch.object(yt_inst, "_extract_audio", new_callable=AsyncMock) as mock_ext, \
             patch("violetmusic.helpers._media_cache.put_cached_audio", new_callable=AsyncMock) as mock_put:
            res = await yt_inst._download_impl(vid, video=False)

        self.assertIsNone(res)
        mock_ext.assert_not_awaited()
        mock_put.assert_not_awaited()

        # Also verify resolve_playable_path rejects <=10KB local paths
        calls = TgCall()
        media = Track(id="tinyPlay001", title="Tiny File", duration_sec=100, video=False)
        with patch("violetmusic.core.calls.yt.prepare_progressive_or_full", new_callable=AsyncMock, return_value=(str(partial_file), False)), \
             patch("violetmusic.core.calls.yt.search_assistant_storage_channel", new_callable=AsyncMock, return_value=None):
            resolved = await calls.resolve_playable_path(media)
        self.assertIsNone(resolved)

        # Also verify failed _extract_audio does NOT fall back to raw source_path
        valid_src = self.tmp_path / "raw_bad.webm"
        valid_src.write_bytes(b"OggS" + b"x" * 20480)

        class _ValidSrcYDL(_PartialYDL):
            def prepare_filename(self, info):
                return str(valid_src)

        with patch("yt_dlp.YoutubeDL", side_effect=lambda opts: _ValidSrcYDL(opts)), \
             patch.object(yt_inst, "get_cookies", return_value=None), \
             patch.object(yt_inst, "_extract_audio", new_callable=AsyncMock, return_value=None), \
             patch("violetmusic.helpers._media_cache.put_cached_audio", new_callable=AsyncMock) as mock_put2:
            res2 = await yt_inst._download_impl("badTransc01", video=False)

        self.assertIsNone(res2)
        mock_put2.assert_not_awaited()

        # Verify cleanup removes partial <vid>.* without touching cache_audio, prefix siblings, or active sibling mode
        import asyncio
        import os
        from violetmusic.helpers import _media_cache

        orig_cwd = os.getcwd()
        orig_cache_dir2 = _media_cache.CACHE_AUDIO_DIR
        os.chdir(self.tmp_path)
        try:
            dl_dir = Path("downloads")
            dl_dir.mkdir(exist_ok=True)
            cache_sub = dl_dir / "cache_audio"
            cache_sub.mkdir(exist_ok=True)
            _media_cache.CACHE_AUDIO_DIR = cache_sub

            part_target = dl_dir / "partClean1.webm.part"
            part_target.write_bytes(b"half")
            prefix_sibling = dl_dir / "partClean1Extra.webm"
            prefix_sibling.write_bytes(b"OggS" + b"9" * 20000)
            cached_m4a = cache_sub / "partClean1.m4a"
            cached_m4a.write_bytes(b"ftypM4A" + b"v" * 20480)
            video_dl = dl_dir / "partClean1.mp4"
            video_dl.write_bytes(b"ftypmp42" + b"v" * 20480)

            active_sib = asyncio.create_task(asyncio.sleep(0.05))
            yt_inst._inflight_downloads[("partClean1", True)] = active_sib
            try:
                yt_inst._cleanup_partial_downloads("partClean1", video=False)
                self.assertTrue(part_target.exists())
                self.assertTrue(video_dl.exists())
            finally:
                yt_inst._inflight_downloads.pop(("partClean1", True), None)
                await active_sib

            yt_inst._cleanup_partial_downloads("partClean1", video=False)
            self.assertFalse(part_target.exists())
            self.assertTrue(prefix_sibling.exists())
            self.assertTrue(cached_m4a.exists())
        finally:
            _media_cache.CACHE_AUDIO_DIR = orig_cache_dir2
            os.chdir(orig_cwd)

    async def test_concurrent_downloads_single_flight_and_lock_release(self):
        import asyncio
        from violetmusic.core.youtube import YouTube
        from violetmusic.helpers import utils

        yt_inst = YouTube()
        vid = "concSingle1"
        out_file = self.tmp_path / f"{vid}.m4a"
        out_file.write_bytes(b"ftypM4A" + b"s" * 20480)
        impl_calls = 0

        async def _slow_impl(*args, **kwargs):
            nonlocal impl_calls
            impl_calls += 1
            await asyncio.sleep(0.03)
            return str(out_file)

        with patch.object(yt_inst, "_download_impl", side_effect=_slow_impl), \
             patch("violetmusic.helpers._media_cache.find_cached_audio_on_disk", return_value=None), \
             patch("violetmusic.helpers._media_cache.get_valid_cached_audio", new_callable=AsyncMock, return_value=None):
            results = await asyncio.gather(*[yt_inst.download(vid) for _ in range(4)])

        self.assertEqual(impl_calls, 1)
        self.assertEqual(results, [str(out_file)] * 4)

        # Verify total autoplay/download failure leaves chat lock unlocked and call removed
        chat_id = -100777999009
        queue.clear(chat_id)
        await db.add_call(chat_id)
        queue.add(chat_id, Track(id="failAll0001", title="Failing Track", duration_sec=180))
        calls = TgCall()

        with patch.object(calls, "_has_human_listeners", new_callable=AsyncMock, return_value=True), \
             patch("violetmusic.core.calls.yt.search_related_candidates", new_callable=AsyncMock, return_value=[]), \
             patch.object(calls, "schedule_idle_leave"):
            async with utils.get_chat_lock(chat_id):
                await calls.play_next(chat_id)

        self.assertFalse(utils.get_chat_lock(chat_id).locked())
        self.assertFalse(await db.get_call(chat_id))

    async def test_failed_track_cooldown_expiry_manual_bypass_and_permanent_error_stop(self):
        from yt_dlp.utils import DownloadError
        from violetmusic import yt as shared_yt
        from violetmusic.core.youtube import YouTube
        from violetmusic.helpers import _media_cache

        shared_yt._failed_track_cooldown.clear()
        try:
            # 1. Record temporary cooldown -> excluded from autoplay -> expires -> eligible again
            t_clock = [1000.0]
            with patch("violetmusic.core.youtube.time.monotonic", side_effect=lambda: t_clock[0]):
                shared_yt.FAILED_TRACK_COOLDOWN_SEC = 10.0
                shared_yt.record_track_failure("coolVid0001", "http_403")
                self.assertTrue(shared_yt.is_track_in_cooldown("coolVid0001"))
                self.assertIn("coolVid0001", shared_yt.get_cooldown_ids())

                # Repeated same-cycle candidate skipped by autoplay when search returns it anyway
                calls = TgCall()
                chat_id = -100777999010
                seed = Track(id="coolSeed001", title="Seed")
                dup_bad = Track(id="coolVid0001", title="Cooling Bad")
                good = Track(id="coolGood002", title="Fresh Track")
                resolved_ids: list[str] = []

                async def _resolve_check(cand, **kwargs):
                    resolved_ids.append(cand.id)
                    return str(self.tmp_path / f"{cand.id}.m4a") if cand.id == "coolGood002" else None

                (self.tmp_path / "coolGood002.m4a").write_bytes(b"ftypM4A" + b"g" * 20480)
                with patch.object(calls, "_has_human_listeners", new_callable=AsyncMock, return_value=True), \
                     patch("violetmusic.core.calls.utils.safe_send", new_callable=AsyncMock, return_value=SimpleNamespace(id=88)), \
                     patch("violetmusic.core.calls.yt.search_related_candidates", new_callable=AsyncMock, return_value=[dup_bad, dup_bad, good]) as mock_sr, \
                     patch.object(calls, "resolve_playable_path", side_effect=_resolve_check), \
                     patch.object(calls, "play_media", new_callable=AsyncMock):
                    ok = await calls._try_autoplay(chat_id, seed)

                self.assertTrue(ok)
                self.assertEqual(resolved_ids, ["coolGood002"])
                self.assertIn("coolVid0001", mock_sr.await_args.kwargs["exclude_ids"])

                # 2. Manual play bypasses cooldown and clears cooldown on success
                manual_file = self.tmp_path / "coolVid0001.m4a"
                manual_file.write_bytes(b"ftypM4A" + b"m" * 20480)
                manual_track = Track(id="coolVid0001", title="Manual Track", duration_sec=180, video=False)
                orig_cache_dir = _media_cache.CACHE_AUDIO_DIR
                _media_cache.CACHE_AUDIO_DIR = self.tmp_path / "manual_bypass_cache"
                _media_cache.CACHE_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
                try:
                    with patch("violetmusic.core.calls.yt.prepare_progressive_or_full", new_callable=AsyncMock, return_value=(str(manual_file), False)), \
                         patch("violetmusic.core.calls.yt.search_assistant_storage_channel", new_callable=AsyncMock, return_value=None):
                        manual_path = await calls.resolve_playable_path(manual_track)
                    self.assertEqual(manual_path, str(manual_file))
                    self.assertFalse(shared_yt.is_track_in_cooldown("coolVid0001"))
                finally:
                    _media_cache.CACHE_AUDIO_DIR = orig_cache_dir

                # 3. Cooldown expiry makes track eligible for autoplay again
                shared_yt.record_track_failure("coolVid0001", "http_403")
                self.assertTrue(shared_yt.is_track_in_cooldown("coolVid0001"))
                t_clock[0] += 11.0
                self.assertFalse(shared_yt.is_track_in_cooldown("coolVid0001"))
                self.assertNotIn("coolVid0001", shared_yt.get_cooldown_ids())
        finally:
            shared_yt._failed_track_cooldown.clear()
            shared_yt.FAILED_TRACK_COOLDOWN_SEC = 300.0

        # 4. Permanent error stops immediately on attempt 1 (no pointless retries), transient backs off & recovers
        yt_inst = YouTube()
        yt_inst.RETRY_BACKOFF_BASE_SEC = 0.01
        perm_attempts = 0

        class _PermanentYDL:
            def __init__(self, opts):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=True):
                nonlocal perm_attempts
                perm_attempts += 1
                raise DownloadError("ERROR: Video unavailable. This video is private.")

        with patch("yt_dlp.YoutubeDL", side_effect=lambda opts: _PermanentYDL(opts)), \
             patch.object(yt_inst, "get_cookies", return_value=None):
            res_perm = await yt_inst._download_impl("permPriv001", video=False)

        self.assertIsNone(res_perm)
        self.assertEqual(perm_attempts, 1)
        self.assertTrue(yt_inst.is_track_in_cooldown("permPriv001"))

    async def test_smooth_vocal_filter_chain_and_peak_only_order_preserve_bitrate_and_high_quality(self):
        from config import Config
        from violetmusic.helpers import _media_cache

        cfg = Config()
        self.assertEqual(cfg.AUDIO_BITRATE, "192k")
        self.assertEqual(cfg.VC_AUDIO_QUALITY, "HIGH")

        mood, chain = YouTube.get_eq_profile("Hindi Acoustic", "Arijit")
        self.assertEqual(
            chain,
            [
                "volume=-1.5dB",
                "highpass=f=32",
                "aresample=48000",
                "bass=g=0.5:f=95:w=0.65",
                "treble=g=-1.2:f=5000:w=0.7",
                "dynaudnorm=f=250:g=31:p=0.75:m=3.5:c=1",
                "alimiter=limit=0.812:attack=5:release=50",
            ],
        )

        # When AUDIO_VIBE_ENHANCE=False and AUDIO_PEAK_PROTECT=True, aresample still precedes alimiter
        orig_cache_dir = _media_cache.CACHE_AUDIO_DIR
        cache_dir = self.tmp_path / "peak_only_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        _media_cache.CACHE_AUDIO_DIR = cache_dir
        try:
            src = self.tmp_path / "peak_only_in.webm"
            src.write_bytes(b"OggS" + b"p" * 20480)
            captured = []

            def _fake_run(cmd, **kwargs):
                captured.append(cmd)
                Path(cmd[-1]).write_bytes(b"ftypM4A" + b"o" * 20480)
                return SimpleNamespace(returncode=0, stderr="")

            with patch.object(config, "AUDIO_BITRATE", "192k"), \
                 patch.object(config, "AUDIO_VIBE_ENHANCE", False), \
                 patch.object(config, "AUDIO_PEAK_PROTECT", True), \
                 patch("violetmusic.core.youtube.subprocess.run", side_effect=_fake_run):
                out = YouTube()._extract_audio_sync(str(src), "peakOnly01", title="Acoustic")

            self.assertTrue(out and out.endswith(".m4a"))
            cmd_str = " ".join(captured[0])
            self.assertIn("-b:a 192k", cmd_str)
            self.assertIn("-af aresample=48000,alimiter=limit=0.812:attack=5:release=50", cmd_str)
        finally:
            _media_cache.CACHE_AUDIO_DIR = orig_cache_dir


if __name__ == "__main__":
    unittest.main()
