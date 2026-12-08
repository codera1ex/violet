# Licensed under the MIT License.
# Violet Music

import asyncio
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from random import randint
from time import time

try:
    from zoneinfo import ZoneInfo
    _IST = ZoneInfo("Asia/Kolkata")
except Exception:
    _IST = timezone(timedelta(hours=5, minutes=30))

_STREAK_MILESTONES = (3, 7, 14, 30, 50, 100, 365)


def _next_streak_milestone(current: int) -> int:
    for m in _STREAK_MILESTONES:
        if m > current:
            return m
    return current + 30

from violetmusic import config, logger, userbot


class Database:
    def __init__(self):
        """Initialize the local SQLite database configuration and in-memory caches."""
        self._db_path = Path(config.SQLITE_PATH)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

        self.admin_list = {}
        self.active_calls = {}
        self.admin_play = []
        self.blacklisted = []
        self.cmd_delete = []
        self.loop = {}
        self.notified = []
        self.logger = False

        self.assistant = {}
        self.auth = {}
        self.autoplay: dict[int, bool] = {}
        self.chats = []
        self.lang = {}
        self.users = []
        self.maintenance_mode: bool | None = None
        self.fsub_config: tuple[bool, str] | None = None
        self.sudoers_cache: list[int] | None = None

    def _connect_sync(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS chats (
                    chat_id INTEGER PRIMARY KEY,
                    cmd_delete INTEGER NOT NULL DEFAULT 0,
                    admin_play INTEGER NOT NULL DEFAULT 0,
                    lang TEXT,
                    autoplay INTEGER
                );
                CREATE TABLE IF NOT EXISTS users (
                    user_id INTEGER PRIMARY KEY
                );
                CREATE TABLE IF NOT EXISTS auth_users (
                    chat_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    PRIMARY KEY (chat_id, user_id)
                );
                CREATE TABLE IF NOT EXISTS assistants (
                    chat_id INTEGER PRIMARY KEY,
                    num INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sudoers (
                    user_id INTEGER PRIMARY KEY
                );
                CREATE TABLE IF NOT EXISTS blacklisted (
                    target_id INTEGER PRIMARY KEY,
                    is_chat INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_blacklisted_is_chat
                    ON blacklisted (is_chat);
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bot_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS media_cache (
                    cache_key TEXT PRIMARY KEY,
                    video_id TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    file_size INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    last_accessed_at REAL NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    tg_file_id TEXT,
                    tg_chat_id INTEGER,
                    tg_message_id INTEGER,
                    tg_cached_at REAL,
                    title TEXT NOT NULL DEFAULT '',
                    duration INTEGER NOT NULL DEFAULT 0,
                    media_type TEXT NOT NULL DEFAULT 'audio/opus'
                );
                CREATE INDEX IF NOT EXISTS idx_media_cache_expires_at
                    ON media_cache (expires_at);
                CREATE INDEX IF NOT EXISTS idx_media_cache_video_id
                    ON media_cache (video_id);
                CREATE TABLE IF NOT EXISTS user_favorites (
                    user_id INTEGER NOT NULL,
                    video_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    duration TEXT NOT NULL DEFAULT '00:00',
                    duration_sec INTEGER NOT NULL DEFAULT 0,
                    channel_name TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL DEFAULT '',
                    thumbnail TEXT NOT NULL DEFAULT '',
                    video INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (user_id, video_id)
                );
                CREATE INDEX IF NOT EXISTS idx_user_favorites_user_created
                    ON user_favorites (user_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS user_listens (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    chat_id INTEGER NOT NULL,
                    video_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    channel_name TEXT NOT NULL DEFAULT '',
                    mood TEXT NOT NULL DEFAULT 'neutral',
                    language TEXT NOT NULL DEFAULT 'english_other',
                    played_date TEXT NOT NULL,
                    played_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_user_listens_user_date
                    ON user_listens (user_id, played_date DESC);
                CREATE INDEX IF NOT EXISTS idx_user_listens_chat_user
                    ON user_listens (chat_id, user_id);
                CREATE TABLE IF NOT EXISTS user_streaks (
                    user_id INTEGER PRIMARY KEY,
                    current_streak INTEGER NOT NULL DEFAULT 0,
                    best_streak INTEGER NOT NULL DEFAULT 0,
                    total_listens INTEGER NOT NULL DEFAULT 0,
                    last_listen_date TEXT NOT NULL DEFAULT '',
                    last_announced_date TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS user_dedications (
                    user_id INTEGER PRIMARY KEY,
                    dedications_sent INTEGER NOT NULL DEFAULT 0,
                    dedications_received INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS fsub_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    fsub_enabled INTEGER NOT NULL DEFAULT 1,
                    fsub_channel TEXT NOT NULL DEFAULT 'heysticky'
                );
                INSERT OR IGNORE INTO fsub_settings (id, fsub_enabled, fsub_channel)
                VALUES (1, 1, 'heysticky');
                """
            )
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(chats)").fetchall()
            }
            if "autoplay" not in cols:
                conn.execute("ALTER TABLE chats ADD COLUMN autoplay INTEGER")
            ul_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(user_listens)").fetchall()
            }
            if "chat_id" not in ul_cols:
                conn.execute("ALTER TABLE user_listens ADD COLUMN chat_id INTEGER DEFAULT 0")
            if "played_at" not in ul_cols:
                conn.execute("ALTER TABLE user_listens ADD COLUMN played_at REAL DEFAULT 0")
            mc_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(media_cache)").fetchall()
            }
            if "tg_file_id" not in mc_cols:
                conn.execute("ALTER TABLE media_cache ADD COLUMN tg_file_id TEXT")
            if "tg_chat_id" not in mc_cols:
                conn.execute("ALTER TABLE media_cache ADD COLUMN tg_chat_id INTEGER")
            if "tg_message_id" not in mc_cols:
                conn.execute("ALTER TABLE media_cache ADD COLUMN tg_message_id INTEGER")
            if "tg_cached_at" not in mc_cols:
                conn.execute("ALTER TABLE media_cache ADD COLUMN tg_cached_at REAL")
            if "title" not in mc_cols:
                conn.execute("ALTER TABLE media_cache ADD COLUMN title TEXT NOT NULL DEFAULT ''")
            if "duration" not in mc_cols:
                conn.execute("ALTER TABLE media_cache ADD COLUMN duration INTEGER NOT NULL DEFAULT 0")
            if "media_type" not in mc_cols:
                conn.execute("ALTER TABLE media_cache ADD COLUMN media_type TEXT NOT NULL DEFAULT 'audio/opus'")
            conn.commit()
            self._conn = conn

    def _close_sync(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                except sqlite3.Error:
                    pass
                self._conn.close()
                self._conn = None

    async def _run(self, fn, *args):
        def _locked():
            with self._lock:
                if self._conn is None:
                    raise RuntimeError("SQLite database is not connected.")
                return fn(self._conn, *args)

        return await asyncio.to_thread(_locked)

    async def connect(self) -> None:
        """Open the SQLite WAL database and load initial caches."""
        try:
            start = time()
            await asyncio.to_thread(self._connect_sync)
            logger.info(
                f"SQLite WAL database ready at {self._db_path} ({time() - start:.2f}s)"
            )
            await self.load_cache()
        except Exception as e:
            raise SystemExit(f"Database connection failed: {type(e).__name__}: {e}") from e

    async def close(self) -> None:
        """Close the SQLite database connection."""
        await asyncio.to_thread(self._close_sync)
        logger.info("Database connection closed.")

    # RUNTIME CALL CACHE
    async def get_call(self, chat_id: int) -> bool:
        return chat_id in self.active_calls

    async def add_call(self, chat_id: int) -> None:
        self.active_calls[chat_id] = 1

    async def remove_call(self, chat_id: int) -> None:
        self.active_calls.pop(chat_id, None)

    async def playing(self, chat_id: int, paused: bool = None) -> bool | None:
        if paused is not None:
            self.active_calls[chat_id] = int(not paused)
        return bool(self.active_calls.get(chat_id, 0))

    async def get_admins(self, chat_id: int, reload: bool = False) -> list[int]:
        from violetmusic.helpers._admins import reload_admins

        if chat_id not in self.admin_list or reload:
            self.admin_list[chat_id] = await reload_admins(chat_id)
        return self.admin_list[chat_id]

    async def get_loop(self, chat_id: int) -> int:
        return self.loop.get(chat_id, 0)

    async def set_loop(self, chat_id: int, count: int) -> None:
        self.loop[chat_id] = count

    # AUTH METHODS
    async def _get_auth(self, chat_id: int) -> set[int]:
        if chat_id not in self.auth:
            def _q(conn: sqlite3.Connection, cid: int):
                rows = conn.execute(
                    "SELECT user_id FROM auth_users WHERE chat_id = ?", (cid,)
                ).fetchall()
                return {row["user_id"] for row in rows}

            self.auth[chat_id] = await self._run(_q, chat_id)
        return self.auth[chat_id]

    async def is_auth(self, chat_id: int, user_id: int) -> bool:
        return user_id in await self._get_auth(chat_id)

    async def add_auth(self, chat_id: int, user_id: int) -> None:
        users = await self._get_auth(chat_id)
        if user_id not in users:
            users.add(user_id)
            def _q(conn: sqlite3.Connection, cid: int, uid: int):
                conn.execute(
                    "INSERT OR IGNORE INTO auth_users (chat_id, user_id) VALUES (?, ?)",
                    (cid, uid),
                )
                conn.commit()

            await self._run(_q, chat_id, user_id)

    async def rm_auth(self, chat_id: int, user_id: int) -> None:
        users = await self._get_auth(chat_id)
        if user_id in users:
            users.discard(user_id)
            def _q(conn: sqlite3.Connection, cid: int, uid: int):
                conn.execute(
                    "DELETE FROM auth_users WHERE chat_id = ? AND user_id = ?",
                    (cid, uid),
                )
                conn.commit()

            await self._run(_q, chat_id, user_id)

    # ASSISTANT METHODS
    async def set_assistant(self, chat_id: int) -> int:
        num = randint(1, len(userbot.clients))
        def _q(conn: sqlite3.Connection, cid: int, n: int):
            conn.execute(
                """
                INSERT INTO assistants (chat_id, num) VALUES (?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET num = excluded.num
                """,
                (cid, n),
            )
            conn.commit()

        await self._run(_q, chat_id, num)
        self.assistant[chat_id] = num
        return num

    async def get_assistant(self, chat_id: int):
        from violetmusic import anon

        if chat_id not in self.assistant:
            def _q(conn: sqlite3.Connection, cid: int):
                row = conn.execute(
                    "SELECT num FROM assistants WHERE chat_id = ?", (cid,)
                ).fetchone()
                return row["num"] if row else None

            num = await self._run(_q, chat_id)
            if num is None or num < 1 or num > len(anon.clients):
                num = await self.set_assistant(chat_id)
            self.assistant[chat_id] = num

        return anon.clients[self.assistant[chat_id] - 1]

    async def get_client(self, chat_id: int):
        if chat_id not in self.assistant:
            await self.get_assistant(chat_id)
        return {1: userbot.one, 2: userbot.two, 3: userbot.three}.get(
            self.assistant[chat_id]
        )

    # BLACKLIST METHODS
    async def add_blacklist(self, target_id: int) -> None:
        is_chat = 1 if str(target_id).startswith("-") else 0
        if is_chat and target_id not in self.blacklisted:
            self.blacklisted.append(target_id)

        def _q(conn: sqlite3.Connection, tid: int, chat_flag: int):
            conn.execute(
                """
                INSERT INTO blacklisted (target_id, is_chat) VALUES (?, ?)
                ON CONFLICT(target_id) DO UPDATE SET is_chat = excluded.is_chat
                """,
                (tid, chat_flag),
            )
            conn.commit()

        await self._run(_q, target_id, is_chat)

    async def del_blacklist(self, target_id: int) -> None:
        if str(target_id).startswith("-") and target_id in self.blacklisted:
            self.blacklisted.remove(target_id)

        def _q(conn: sqlite3.Connection, tid: int):
            conn.execute("DELETE FROM blacklisted WHERE target_id = ?", (tid,))
            conn.commit()

        await self._run(_q, target_id)

    async def get_blacklisted(self, chat: bool = False) -> list[int]:
        if chat:
            if not self.blacklisted:
                def _q(conn: sqlite3.Connection):
                    rows = conn.execute(
                        "SELECT target_id FROM blacklisted WHERE is_chat = 1"
                    ).fetchall()
                    return [row["target_id"] for row in rows]

                self.blacklisted.extend(await self._run(_q))
            return self.blacklisted

        def _q(conn: sqlite3.Connection):
            rows = conn.execute(
                "SELECT target_id FROM blacklisted WHERE is_chat = 0"
            ).fetchall()
            return [row["target_id"] for row in rows]

        return await self._run(_q)

    # CHAT METHODS
    async def is_chat(self, chat_id: int) -> bool:
        return chat_id in self.chats

    async def add_chat(self, chat_id: int) -> None:
        if not await self.is_chat(chat_id):
            self.chats.append(chat_id)
            def _q(conn: sqlite3.Connection, cid: int):
                conn.execute(
                    "INSERT OR IGNORE INTO chats (chat_id) VALUES (?)", (cid,)
                )
                conn.commit()

            await self._run(_q, chat_id)

    async def rm_chat(self, chat_id: int) -> None:
        if await self.is_chat(chat_id):
            self.chats.remove(chat_id)
            def _q(conn: sqlite3.Connection, cid: int):
                conn.execute("DELETE FROM chats WHERE chat_id = ?", (cid,))
                conn.commit()

            await self._run(_q, chat_id)

    async def get_chats(self) -> list:
        if not self.chats:
            def _q(conn: sqlite3.Connection):
                rows = conn.execute("SELECT chat_id FROM chats").fetchall()
                return [row["chat_id"] for row in rows]

            self.chats.extend(await self._run(_q))
        return self.chats

    # COMMAND DELETE
    async def get_cmd_delete(self, chat_id: int) -> bool:
        if chat_id not in self.cmd_delete:
            def _q(conn: sqlite3.Connection, cid: int):
                row = conn.execute(
                    "SELECT cmd_delete FROM chats WHERE chat_id = ?", (cid,)
                ).fetchone()
                return bool(row and row["cmd_delete"])

            if await self._run(_q, chat_id):
                self.cmd_delete.append(chat_id)
        return chat_id in self.cmd_delete

    async def set_cmd_delete(self, chat_id: int, delete: bool = False) -> None:
        if delete and chat_id not in self.cmd_delete:
            self.cmd_delete.append(chat_id)
        elif not delete and chat_id in self.cmd_delete:
            self.cmd_delete.remove(chat_id)

        def _q(conn: sqlite3.Connection, cid: int, flag: int):
            conn.execute(
                """
                INSERT INTO chats (chat_id, cmd_delete) VALUES (?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET cmd_delete = excluded.cmd_delete
                """,
                (cid, flag),
            )
            conn.commit()

        await self._run(_q, chat_id, int(delete))

    # LANGUAGE METHODS
    async def set_lang(self, chat_id: int, lang_code: str):
        def _q(conn: sqlite3.Connection, cid: int, code: str):
            conn.execute(
                """
                INSERT INTO chats (chat_id, lang) VALUES (?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET lang = excluded.lang
                """,
                (cid, code),
            )
            conn.commit()

        await self._run(_q, chat_id, lang_code)
        self.lang[chat_id] = lang_code

    # AUTOPLAY METHODS
    async def get_autoplay(self, chat_id: int) -> bool:
        if chat_id not in self.autoplay:
            def _q(conn: sqlite3.Connection, cid: int):
                row = conn.execute(
                    "SELECT autoplay FROM chats WHERE chat_id = ?", (cid,)
                ).fetchone()
                if row and row["autoplay"] is not None:
                    return bool(row["autoplay"])
                return getattr(config, "AUTOPLAY_DEFAULT", True)

            self.autoplay[chat_id] = await self._run(_q, chat_id)
        return self.autoplay[chat_id]

    async def set_autoplay(self, chat_id: int, enabled: bool) -> None:
        self.autoplay[chat_id] = enabled
        def _q(conn: sqlite3.Connection, cid: int, flag: int):
            conn.execute(
                """
                INSERT INTO chats (chat_id, autoplay) VALUES (?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET autoplay = excluded.autoplay
                """,
                (cid, flag),
            )
            conn.commit()

        await self._run(_q, chat_id, int(enabled))

    async def get_lang(self, chat_id: int) -> str:
        if chat_id not in self.lang:
            def _q(conn: sqlite3.Connection, cid: int):
                row = conn.execute(
                    "SELECT lang FROM chats WHERE chat_id = ?", (cid,)
                ).fetchone()
                return row["lang"] if row and row["lang"] else getattr(config, "LANG_CODE", "en")

            self.lang[chat_id] = await self._run(_q, chat_id)
        return self.lang[chat_id]

    # LOGGER METHODS
    async def is_logger(self) -> bool:
        return self.logger

    async def get_logger(self) -> bool:
        def _q(conn: sqlite3.Connection):
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", ("logger",)
            ).fetchone()
            return row["value"] == "1" if row else False

        self.logger = await self._run(_q)
        return self.logger

    async def set_logger(self, status: bool) -> None:
        self.logger = status
        def _q(conn: sqlite3.Connection, val: str):
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                ("logger", val),
            )
            conn.commit()

        await self._run(_q, "1" if status else "0")

    # PLAY MODE METHODS
    async def get_play_mode(self, chat_id: int) -> bool:
        if chat_id not in self.admin_play:
            def _q(conn: sqlite3.Connection, cid: int):
                row = conn.execute(
                    "SELECT admin_play FROM chats WHERE chat_id = ?", (cid,)
                ).fetchone()
                return bool(row and row["admin_play"])

            if await self._run(_q, chat_id):
                self.admin_play.append(chat_id)
        return chat_id in self.admin_play

    async def set_play_mode(self, chat_id: int, remove: bool = False) -> None:
        if remove and chat_id in self.admin_play:
            self.admin_play.remove(chat_id)
        elif not remove and chat_id not in self.admin_play:
            self.admin_play.append(chat_id)

        def _q(conn: sqlite3.Connection, cid: int, flag: int):
            conn.execute(
                """
                INSERT INTO chats (chat_id, admin_play) VALUES (?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET admin_play = excluded.admin_play
                """,
                (cid, flag),
            )
            conn.commit()

        await self._run(_q, chat_id, int(not remove))

    # SUDO METHODS
    async def add_sudo(self, user_id: int) -> None:
        if self.sudoers_cache is not None and user_id not in self.sudoers_cache:
            self.sudoers_cache.append(user_id)

        def _q(conn: sqlite3.Connection, uid: int):
            conn.execute(
                "INSERT OR IGNORE INTO sudoers (user_id) VALUES (?)", (uid,)
            )
            conn.commit()

        await self._run(_q, user_id)

    async def del_sudo(self, user_id: int) -> None:
        if self.sudoers_cache is not None and user_id in self.sudoers_cache:
            self.sudoers_cache.remove(user_id)

        def _q(conn: sqlite3.Connection, uid: int):
            conn.execute("DELETE FROM sudoers WHERE user_id = ?", (uid,))
            conn.commit()

        await self._run(_q, user_id)

    async def get_sudoers(self) -> list[int]:
        if self.sudoers_cache is None:
            def _q(conn: sqlite3.Connection):
                rows = conn.execute("SELECT user_id FROM sudoers").fetchall()
                return [row["user_id"] for row in rows]

            self.sudoers_cache = await self._run(_q)
        return list(self.sudoers_cache)

    async def add_sudoer(self, user_id: int) -> None:
        await self.add_sudo(user_id)

    async def remove_sudoer(self, user_id: int) -> None:
        await self.del_sudo(user_id)

    async def get_served_chats(self) -> list[int]:
        return await self.get_chats()

    async def get_served_users(self) -> list[int]:
        return await self.get_users()

    async def get_maintenance_mode(self) -> bool:
        if self.maintenance_mode is None:
            def _q(conn: sqlite3.Connection) -> bool:
                row = conn.execute(
                    "SELECT value FROM bot_settings WHERE key = ?",
                    ("maintenance_mode",),
                ).fetchone()
                return row["value"] == "1" if row else False

            self.maintenance_mode = await self._run(_q)
        return self.maintenance_mode

    async def set_maintenance_mode(self, enabled: bool) -> None:
        self.maintenance_mode = enabled
        def _q(conn: sqlite3.Connection, val: str):
            conn.execute(
                """
                INSERT INTO bot_settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                ("maintenance_mode", val),
            )
            conn.commit()

        await self._run(_q, "1" if enabled else "0")

    async def wal_checkpoint(self) -> None:
        def _q(conn: sqlite3.Connection):
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")

        await self._run(_q)

    # USER METHODS
    async def is_user(self, user_id: int) -> bool:
        return user_id in self.users

    async def add_user(self, user_id: int) -> None:
        if not await self.is_user(user_id):
            self.users.append(user_id)
            def _q(conn: sqlite3.Connection, uid: int):
                conn.execute(
                    "INSERT OR IGNORE INTO users (user_id) VALUES (?)", (uid,)
                )
                conn.commit()

            await self._run(_q, user_id)

    async def rm_user(self, user_id: int) -> None:
        if await self.is_user(user_id):
            self.users.remove(user_id)
            def _q(conn: sqlite3.Connection, uid: int):
                conn.execute("DELETE FROM users WHERE user_id = ?", (uid,))
                conn.commit()

            await self._run(_q, user_id)

    async def get_users(self) -> list:
        if not self.users:
            def _q(conn: sqlite3.Connection):
                rows = conn.execute("SELECT user_id FROM users").fetchall()
                return [row["user_id"] for row in rows]

            self.users.extend(await self._run(_q))
        return self.users

    # MEDIA CACHE METHODS (7-DAY TTL STORE + TG CLOUD FILE_ID)
    async def get_media_cache(self, cache_key: str) -> dict | None:
        def _q(conn: sqlite3.Connection, key: str):
            row = conn.execute(
                """
                SELECT cache_key, video_id, file_path, file_size,
                       created_at, expires_at, last_accessed_at, hit_count,
                       tg_file_id, tg_chat_id, tg_message_id, tg_cached_at,
                       title, duration
                FROM media_cache
                WHERE cache_key = ?
                """,
                (key,),
            ).fetchone()
            return dict(row) if row else None

        return await self._run(_q, cache_key)

    async def touch_media_cache(self, cache_key: str, last_accessed_at: float) -> None:
        def _q(conn: sqlite3.Connection, key: str, ts: float):
            conn.execute(
                """
                UPDATE media_cache
                SET last_accessed_at = ?, hit_count = hit_count + 1
                WHERE cache_key = ?
                """,
                (ts, key),
            )
            conn.commit()

        try:
            await self._run(_q, cache_key, last_accessed_at)
        except Exception as ex:
            logger.debug("touch_media_cache failed for %s: %s", cache_key, ex)

    async def touch_tg_cached_audio(self, video_id: str) -> None:
        def _q(conn: sqlite3.Connection, vid: str, ts: float):
            conn.execute(
                """
                UPDATE media_cache
                SET last_accessed_at = ?, hit_count = hit_count + 1
                WHERE video_id = ? OR cache_key = ?
                """,
                (ts, vid, f"{vid}:audio"),
            )
            conn.commit()

        try:
            await self._run(_q, video_id, time())
        except Exception as ex:
            logger.debug("touch_tg_cached_audio failed for %s: %s", video_id, ex)

    async def upsert_media_cache(
        self,
        cache_key: str,
        video_id: str,
        file_path: str,
        file_size: int,
        created_at: float,
        expires_at: float,
        last_accessed_at: float,
    ) -> None:
        def _q(
            conn: sqlite3.Connection,
            key: str,
            vid: str,
            fpath: str,
            fsize: int,
            c_at: float,
            e_at: float,
            la_at: float,
        ):
            conn.execute(
                """
                INSERT INTO media_cache (
                    cache_key, video_id, file_path, file_size,
                    created_at, expires_at, last_accessed_at, hit_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                ON CONFLICT(cache_key) DO UPDATE SET
                    video_id = excluded.video_id,
                    file_path = excluded.file_path,
                    file_size = excluded.file_size,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at,
                    last_accessed_at = excluded.last_accessed_at,
                    hit_count = 0
                """,
                (key, vid, fpath, fsize, c_at, e_at, la_at),
            )
            conn.commit()

        await self._run(
            _q,
            cache_key,
            video_id,
            file_path,
            file_size,
            created_at,
            expires_at,
            last_accessed_at,
        )

    async def delete_media_cache(self, cache_key: str) -> None:
        def _q(conn: sqlite3.Connection, key: str):
            conn.execute("DELETE FROM media_cache WHERE cache_key = ?", (key,))
            conn.commit()

        await self._run(_q, cache_key)

    async def list_media_cache(self) -> list[dict]:
        def _q(conn: sqlite3.Connection):
            rows = conn.execute(
                """
                SELECT cache_key, video_id, file_path, file_size,
                       created_at, expires_at, last_accessed_at, hit_count,
                       tg_file_id, tg_chat_id, tg_message_id, tg_cached_at,
                       title, duration
                FROM media_cache
                """
            ).fetchall()
            return [dict(row) for row in rows]

        return await self._run(_q)

    async def get_tg_cached_audio(self, video_id: str) -> dict | None:
        def _q(conn: sqlite3.Connection, vid: str):
            row = conn.execute(
                """
                SELECT cache_key, video_id, file_path, file_size,
                       created_at, expires_at, last_accessed_at, hit_count,
                       tg_file_id, tg_chat_id, tg_message_id, tg_cached_at,
                       title, duration, media_type
                FROM media_cache
                WHERE (video_id = ? OR cache_key = ?)
                  AND tg_file_id IS NOT NULL
                  AND tg_file_id != ''
                LIMIT 1
                """,
                (vid, f"{vid}:audio"),
            ).fetchone()
            return dict(row) if row else None

        try:
            return await self._run(_q, video_id)
        except Exception as ex:
            logger.debug("get_tg_cached_audio failed for %s: %s", video_id, ex)
            return None

    async def save_tg_cached_audio(
        self,
        video_id: str,
        tg_file_id: str,
        tg_chat_id: int,
        tg_message_id: int,
        title: str = "",
        duration: int = 0,
        media_type: str = "audio/opus",
    ) -> None:
        def _q(
            conn: sqlite3.Connection,
            vid: str,
            fid: str,
            cid: int,
            mid: int,
            t: str,
            dur: int,
            mtype: str,
        ):
            now = time()
            cache_key = f"{vid}:audio"
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT INTO media_cache (
                        cache_key, video_id, file_path, file_size,
                        created_at, expires_at, last_accessed_at, hit_count,
                        tg_file_id, tg_chat_id, tg_message_id, tg_cached_at,
                        title, duration, media_type
                    ) VALUES (?, ?, '', 0, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(cache_key) DO UPDATE SET
                        video_id = excluded.video_id,
                        tg_file_id = excluded.tg_file_id,
                        tg_chat_id = excluded.tg_chat_id,
                        tg_message_id = excluded.tg_message_id,
                        tg_cached_at = excluded.tg_cached_at,
                        media_type = excluded.media_type,
                        title = CASE WHEN excluded.title != '' THEN excluded.title ELSE media_cache.title END,
                        duration = CASE WHEN excluded.duration > 0 THEN excluded.duration ELSE media_cache.duration END,
                        expires_at = MAX(media_cache.expires_at, excluded.expires_at),
                        last_accessed_at = excluded.last_accessed_at
                    """,
                    (
                        cache_key,
                        vid,
                        now,
                        now + (365 * 86400),
                        now,
                        fid,
                        cid,
                        mid,
                        now,
                        t,
                        int(dur or 0),
                        mtype or "audio/opus",
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        try:
            await self._run(
                _q,
                video_id,
                tg_file_id,
                tg_chat_id,
                tg_message_id,
                title,
                duration,
                media_type,
            )
        except Exception as ex:
            logger.warning("save_tg_cached_audio failed for %s: %s", video_id, ex)

    async def invalidate_tg_cached_audio(self, video_id: str) -> None:
        def _q(conn: sqlite3.Connection, vid: str):
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    UPDATE media_cache
                    SET tg_file_id = NULL,
                        tg_chat_id = NULL,
                        tg_message_id = NULL,
                        tg_cached_at = NULL
                    WHERE video_id = ? OR cache_key = ?
                    """,
                    (vid, f"{vid}:audio"),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise

        try:
            await self._run(_q, video_id)
        except Exception as ex:
            logger.debug("invalidate_tg_cached_audio failed for %s: %s", video_id, ex)

    async def get_tg_cache_count(self) -> int:
        def _q(conn: sqlite3.Connection) -> int:
            row = conn.execute(
                """
                SELECT COUNT(*) AS cnt
                FROM media_cache
                WHERE tg_file_id IS NOT NULL AND tg_file_id != ''
                """
            ).fetchone()
            return int(row["cnt"]) if row else 0

        try:
            return await self._run(_q)
        except Exception as ex:
            logger.debug("get_tg_cache_count failed: %s", ex)
            return 0

    # USER FAVORITES METHODS
    async def is_favorite(self, user_id: int, video_id: str) -> bool:
        def _q(conn: sqlite3.Connection, uid: int, vid: str) -> bool:
            row = conn.execute(
                "SELECT 1 FROM user_favorites WHERE user_id = ? AND video_id = ?",
                (uid, vid),
            ).fetchone()
            return row is not None

        return await self._run(_q, user_id, video_id)

    async def add_favorite(self, user_id: int, track: dict) -> None:
        now = time()
        def _q(conn: sqlite3.Connection, uid: int, t: dict, ts: float):
            conn.execute(
                """
                INSERT INTO user_favorites (
                    user_id, video_id, title, duration, duration_sec,
                    channel_name, url, thumbnail, video, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, video_id) DO UPDATE SET
                    title = excluded.title,
                    duration = excluded.duration,
                    duration_sec = excluded.duration_sec,
                    channel_name = excluded.channel_name,
                    url = excluded.url,
                    thumbnail = excluded.thumbnail,
                    video = excluded.video
                """,
                (
                    uid,
                    t["video_id"],
                    t.get("title") or "Unknown",
                    t.get("duration") or "00:00",
                    int(t.get("duration_sec") or 0),
                    t.get("channel_name") or "",
                    t.get("url") or "",
                    t.get("thumbnail") or "",
                    int(bool(t.get("video"))),
                    ts,
                ),
            )
            conn.commit()

        await self._run(_q, user_id, track, now)

    async def remove_favorite(self, user_id: int, video_id: str) -> bool:
        def _q(conn: sqlite3.Connection, uid: int, vid: str) -> bool:
            cur = conn.execute(
                "DELETE FROM user_favorites WHERE user_id = ? AND video_id = ?",
                (uid, vid),
            )
            conn.commit()
            return cur.rowcount > 0

        return await self._run(_q, user_id, video_id)

    async def toggle_favorite(self, user_id: int, track: dict) -> bool:
        if await self.is_favorite(user_id, track["video_id"]):
            await self.remove_favorite(user_id, track["video_id"])
            return False
        await self.add_favorite(user_id, track)
        return True

    async def get_favorites(self, user_id: int, limit: int = 25) -> list[dict]:
        def _q(conn: sqlite3.Connection, uid: int, lim: int) -> list[dict]:
            rows = conn.execute(
                """
                SELECT video_id, title, duration, duration_sec, channel_name,
                       url, thumbnail, video, created_at
                FROM user_favorites
                WHERE user_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (uid, lim),
            ).fetchall()
            return [dict(row) for row in rows]

        return await self._run(_q, user_id, limit)

    # USER LISTENS & STREAK METHODS
    async def record_listen(
        self,
        user_id: int,
        chat_id: int,
        video_id: str,
        title: str,
        channel_name: str,
        mood: str,
        language: str,
    ) -> dict:
        if not user_id or not video_id:
            return {
                "event": "ignored",
                "current_streak": 0,
                "best_streak": 0,
                "total_listens": 0,
                "next_milestone": 3,
                "should_announce": False,
            }
        now = time()
        today_ist = datetime.now(_IST).date()
        today_str = today_ist.isoformat()
        yesterday_str = (today_ist - timedelta(days=1)).isoformat()

        def _q(
            conn: sqlite3.Connection,
            uid: int,
            cid: int,
            vid: str,
            ttl: str,
            ch: str,
            md: str,
            lg: str,
            d_str: str,
            y_str: str,
            ts: float,
        ) -> dict:
            conn.execute(
                """
                INSERT INTO user_listens (
                    user_id, chat_id, video_id, title, channel_name,
                    mood, language, played_date, played_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (uid, cid, vid, ttl, ch, md, lg, d_str, ts),
            )

            row = conn.execute(
                """
                SELECT current_streak, best_streak, total_listens,
                       last_listen_date, last_announced_date
                FROM user_streaks
                WHERE user_id = ?
                """,
                (uid,),
            ).fetchone()

            if not row or int(row["total_listens"] or 0) == 0:
                curr = 1
                best = 1
                total = 1
                last_ann = row["last_announced_date"] if row else ""
                event = "new_user"
            else:
                curr = int(row["current_streak"] or 0)
                best = int(row["best_streak"] or 0)
                total = int(row["total_listens"] or 0)
                last_date = row["last_listen_date"] or ""
                last_ann = row["last_announced_date"] or ""

                if last_date == d_str:
                    total += 1
                    event = "same_day"
                elif last_date == y_str:
                    curr += 1
                    best = max(best, curr)
                    total += 1
                    event = "milestone" if curr in _STREAK_MILESTONES else "extended"
                else:
                    curr = 1
                    best = max(best, 1)
                    total += 1
                    event = "comeback"

            should_announce = (
                event in ("new_user", "extended", "milestone", "comeback")
                and last_ann != d_str
            )
            new_ann = d_str if should_announce else last_ann

            conn.execute(
                """
                INSERT INTO user_streaks (
                    user_id, current_streak, best_streak, total_listens,
                    last_listen_date, last_announced_date
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    current_streak = excluded.current_streak,
                    best_streak = excluded.best_streak,
                    total_listens = excluded.total_listens,
                    last_listen_date = excluded.last_listen_date,
                    last_announced_date = excluded.last_announced_date
                """,
                (uid, curr, best, total, d_str, new_ann),
            )
            conn.commit()
            return {
                "event": event,
                "current_streak": curr,
                "best_streak": best,
                "total_listens": total,
                "next_milestone": _next_streak_milestone(curr),
                "should_announce": should_announce,
            }

        return await self._run(
            _q,
            user_id,
            chat_id,
            video_id,
            title or "Unknown",
            channel_name or "",
            mood or "neutral",
            language or "english_other",
            today_str,
            yesterday_str,
            now,
        )

    async def get_user_stats(self, user_id: int) -> dict:
        today_ist = datetime.now(_IST).date()
        today_str = today_ist.isoformat()
        yesterday_str = (today_ist - timedelta(days=1)).isoformat()

        def _q(conn: sqlite3.Connection, uid: int, d_str: str, y_str: str) -> dict:
            streak_row = conn.execute(
                """
                SELECT current_streak, best_streak, total_listens, last_listen_date
                FROM user_streaks
                WHERE user_id = ?
                """,
                (uid,),
            ).fetchone()

            total_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM user_listens WHERE user_id = ?",
                (uid,),
            ).fetchone()
            listens_count = int(total_row["cnt"]) if total_row else 0

            if streak_row:
                raw_curr = int(streak_row["current_streak"] or 0)
                best_streak = int(streak_row["best_streak"] or 0)
                total_plays = max(int(streak_row["total_listens"] or 0), listens_count)
                last_date = streak_row["last_listen_date"] or ""
                current_streak = raw_curr if last_date in (d_str, y_str) else 0
            else:
                total_plays = listens_count
                date_rows = conn.execute(
                    """
                    SELECT DISTINCT played_date
                    FROM user_listens
                    WHERE user_id = ?
                    ORDER BY played_date DESC
                    """,
                    (uid,),
                ).fetchall()
                played_dates = {row["played_date"] for row in date_rows}
                current_streak = 0
                cursor = today_ist if d_str in played_dates else (today_ist - timedelta(days=1))
                while cursor.isoformat() in played_dates:
                    current_streak += 1
                    cursor -= timedelta(days=1)
                best_streak = current_streak

            mood_row = conn.execute(
                """
                SELECT mood, COUNT(*) AS cnt
                FROM user_listens
                WHERE user_id = ?
                GROUP BY mood
                ORDER BY cnt DESC
                LIMIT 1
                """,
                (uid,),
            ).fetchone()
            top_mood = mood_row["mood"] if mood_row else "neutral"

            lang_row = conn.execute(
                """
                SELECT language, COUNT(*) AS cnt
                FROM user_listens
                WHERE user_id = ?
                GROUP BY language
                ORDER BY cnt DESC
                LIMIT 1
                """,
                (uid,),
            ).fetchone()
            top_language = lang_row["language"] if lang_row else "english_other"

            artist_row = conn.execute(
                """
                SELECT channel_name, COUNT(*) AS cnt
                FROM user_listens
                WHERE user_id = ? AND channel_name != ''
                GROUP BY channel_name
                ORDER BY cnt DESC
                LIMIT 1
                """,
                (uid,),
            ).fetchone()
            top_artist = artist_row["channel_name"] if artist_row else "N/A"

            recent_rows = conn.execute(
                """
                SELECT video_id, title, channel_name, mood, language
                FROM user_listens
                WHERE user_id = ?
                ORDER BY played_at DESC
                LIMIT 20
                """,
                (uid,),
            ).fetchall()
            recent = [dict(r) for r in recent_rows]

            return {
                "total_plays": total_plays,
                "streak": current_streak,
                "current_streak": current_streak,
                "best_streak": best_streak,
                "next_milestone": _next_streak_milestone(current_streak),
                "top_mood": top_mood,
                "top_language": top_language,
                "top_artist": top_artist,
                "recent": recent,
            }

        return await self._run(_q, user_id, today_str, yesterday_str)

    async def record_dedication(self, sender_id: int, receiver_id: int) -> None:
        if not sender_id or not receiver_id:
            return

        def _q(conn: sqlite3.Connection, sid: int, rid: int):
            conn.execute(
                """
                INSERT INTO user_dedications (user_id, dedications_sent, dedications_received)
                VALUES (?, 1, 0)
                ON CONFLICT(user_id) DO UPDATE SET
                    dedications_sent = dedications_sent + 1
                """,
                (sid,),
            )
            conn.execute(
                """
                INSERT INTO user_dedications (user_id, dedications_sent, dedications_received)
                VALUES (?, 0, 1)
                ON CONFLICT(user_id) DO UPDATE SET
                    dedications_received = dedications_received + 1
                """,
                (rid,),
            )
            conn.commit()

        await self._run(_q, sender_id, receiver_id)

    async def get_group_wrapped(self, chat_id: int, limit: int = 5) -> dict:
        def _q(conn: sqlite3.Connection, cid: int, lim: int) -> dict:
            total_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM user_listens WHERE chat_id = ?",
                (cid,),
            ).fetchone()
            total_group_plays = int(total_row["cnt"]) if total_row else 0

            listener_rows = conn.execute(
                """
                SELECT ul.user_id, COUNT(*) AS plays,
                       COALESCE(us.current_streak, 0) AS current_streak,
                       COALESCE(us.best_streak, 0) AS best_streak
                FROM user_listens ul
                LEFT JOIN user_streaks us ON us.user_id = ul.user_id
                WHERE ul.chat_id = ?
                GROUP BY ul.user_id
                ORDER BY plays DESC
                LIMIT ?
                """,
                (cid, lim),
            ).fetchall()

            track_rows = conn.execute(
                """
                SELECT title, COUNT(*) AS plays
                FROM user_listens
                WHERE chat_id = ? AND title != ''
                GROUP BY title
                ORDER BY plays DESC
                LIMIT 3
                """,
                (cid,),
            ).fetchall()

            top_tracks = [dict(r) for r in track_rows]
            return {
                "total_group_plays": total_group_plays,
                "top_listeners": [dict(r) for r in listener_rows],
                "top_track": top_tracks[0] if top_tracks else None,
                "top_tracks": top_tracks,
            }

        return await self._run(_q, chat_id, limit)

    async def get_user_dna(self, user_id: int) -> dict:
        today_ist = datetime.now(_IST).date()
        today_str = today_ist.isoformat()
        yesterday_str = (today_ist - timedelta(days=1)).isoformat()

        def _q(conn: sqlite3.Connection, uid: int, d_str: str, y_str: str) -> dict:
            total_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM user_listens WHERE user_id = ?",
                (uid,),
            ).fetchone()
            listens_count = int(total_row["cnt"]) if total_row else 0

            streak_row = conn.execute(
                """
                SELECT current_streak, best_streak, total_listens, last_listen_date
                FROM user_streaks
                WHERE user_id = ?
                """,
                (uid,),
            ).fetchone()

            if streak_row:
                raw_curr = int(streak_row["current_streak"] or 0)
                best_streak = int(streak_row["best_streak"] or 0)
                total_plays = max(int(streak_row["total_listens"] or 0), listens_count)
                last_date = streak_row["last_listen_date"] or ""
                current_streak = raw_curr if last_date in (d_str, y_str) else 0
            else:
                total_plays = listens_count
                current_streak = 0
                best_streak = 0

            ded_row = conn.execute(
                "SELECT dedications_sent FROM user_dedications WHERE user_id = ?",
                (uid,),
            ).fetchone()
            dedications_sent = int(ded_row["dedications_sent"] or 0) if ded_row else 0

            top_track_row = conn.execute(
                """
                SELECT title, video_id, COUNT(*) AS plays
                FROM user_listens
                WHERE user_id = ? AND title != ''
                GROUP BY title
                ORDER BY plays DESC
                LIMIT 1
                """,
                (uid,),
            ).fetchone()
            top_track = dict(top_track_row) if top_track_row else None

            title_rows = conn.execute(
                """
                SELECT title, COUNT(*) AS plays
                FROM user_listens
                WHERE user_id = ? AND title != ''
                GROUP BY title
                ORDER BY plays DESC
                LIMIT 25
                """,
                (uid,),
            ).fetchall()

            ts_rows = conn.execute(
                """
                SELECT played_at
                FROM user_listens
                WHERE user_id = ? AND played_at IS NOT NULL AND played_at != '' AND played_at != 0
                ORDER BY played_at DESC
                LIMIT 200
                """,
                (uid,),
            ).fetchall()

            buckets = {"night": 0, "early": 0, "day": 0, "evening": 0}
            for r in ts_rows:
                raw_ts = r["played_at"]
                dt_ist = None
                try:
                    if isinstance(raw_ts, (int, float)) and raw_ts > 0:
                        dt_ist = datetime.fromtimestamp(float(raw_ts), tz=_IST)
                    elif isinstance(raw_ts, str):
                        s = raw_ts.strip()
                        if s.replace(".", "", 1).isdigit() and float(s) > 0:
                            dt_ist = datetime.fromtimestamp(float(s), tz=_IST)
                        elif s:
                            parsed = datetime.fromisoformat(s.replace("Z", "+00:00"))
                            if parsed.tzinfo is None:
                                parsed = parsed.replace(tzinfo=timezone.utc)
                            dt_ist = parsed.astimezone(_IST)
                except Exception:
                    dt_ist = None

                if dt_ist is None:
                    continue
                hr = dt_ist.hour
                if hr >= 23 or hr < 5:
                    buckets["night"] += 1
                elif 5 <= hr < 11:
                    buckets["early"] += 1
                elif 11 <= hr < 17:
                    buckets["day"] += 1
                else:
                    buckets["evening"] += 1

            dominant_bucket = max(buckets, key=lambda k: buckets[k]) if any(buckets.values()) else "none"
            time_profiles = {
                "night": "🦉 𝖭𝗂𝗀𝗁𝗍 𝖮𝗐𝗅 (𝟣𝟣 𝖯𝖬 – 𝟦 𝖠𝖬)",
                "early": "🌅 𝖤𝖺𝗋𝗅𝗒 𝖱𝗂𝗌𝖾𝗋 (𝟧 𝖠𝖬 – 𝟣𝟢 𝖠𝖬)",
                "day": "☀️ 𝖣𝖺𝗒𝗍𝗂𝗆𝖾 𝖵𝗂𝖻𝖾𝗋 (𝟣𝟣 𝖠𝖬 – 𝟦 𝖯𝖬)",
                "evening": "🌆 𝖤𝗏𝖾𝗇𝗂𝗇𝗀 𝖢𝗋𝗎𝗂𝗌𝖾𝗋 (𝟧 𝖯𝖬 – 𝟣𝟢 𝖯𝖬)",
                "none": "🎧 𝖠𝗇𝗒𝗍𝗂𝗆𝖾 𝖫𝗂𝗌𝗍𝖾𝗇𝖾𝗋",
            }
            time_profile = time_profiles[dominant_bucket]

            mood_keywords = {
                "punjabi": (
                    "sidhu", "karan aujla", "diljit", "ap dhillon", "shubh",
                    "punjabi", "jatt", "brown munde", "295", "excuses",
                ),
                "sad": (
                    "sad", "bewafa", "judai", "tanhai", "dard", "agar tum",
                    "channa mereya", "hamari adhuri", "kabira", "khairiyat", "broken",
                ),
                "lofi": (
                    "lofi", "lo-fi", "slowed", "reverb", "chill", "unplugged", "acoustic",
                ),
                "retro": (
                    "90s", "kishore", "kumar sanu", "udit narayan", "alka yagnik",
                    "rafi", "lata", "old", "retro", "evergreen",
                ),
            }
            mood_scores = {"punjabi": 0, "sad": 0, "lofi": 0, "retro": 0}
            for row in title_rows:
                tl = (row["title"] or "").lower()
                weight = int(row["plays"] or 1)
                for mkey, kws in mood_keywords.items():
                    if any(kw in tl for kw in kws):
                        mood_scores[mkey] += weight

            best_m = max(mood_scores, key=lambda k: mood_scores[k])
            if mood_scores[best_m] == 0:
                top_mood = "💖 𝖨𝗌𝗁𝗊 & 𝖱𝗈𝗆𝖺𝗇𝗍𝗂𝖼"
                persona = (
                    "🌙 𝖫𝖺𝗍𝖾-𝖭𝗂𝗀𝗁𝗍 𝖨𝗌𝗁𝗊 𝖫𝗂𝗌𝗍𝖾𝗇𝖾𝗋"
                    if dominant_bucket == "night"
                    else "💖 𝖱𝗈𝗆𝖺𝗇𝗍𝗂𝖼 𝖬𝖾𝗅𝗈𝖽𝗒 𝖫𝗈𝗏𝖾𝗋"
                )
            elif best_m == "punjabi":
                top_mood = "🔥 𝖯𝗎𝗇𝗃𝖺𝖻𝗂 𝖡𝖾𝖺𝗍𝗌"
                persona = "🔥 𝖯𝗎𝗇𝗃𝖺𝖻𝗂 𝖡𝖾𝖺𝗍𝗌 𝖠𝖽𝖽𝗂𝖼𝗍"
            elif best_m == "sad":
                top_mood = "🥀 𝖣𝗂𝗅 𝖲𝖾 / 𝖲𝗈𝗎𝗅𝖿𝗎𝗅"
                persona = "🥀 𝖣𝗂𝗅 𝖲𝖾 𝖲𝗈𝗎𝗅𝖿𝗎𝗅 𝖲𝖾𝖾𝗄𝖾𝗋"
            elif best_m == "lofi":
                top_mood = "🌊 𝖣𝖾𝗌𝗂 𝖫𝗈-𝖥𝗂"
                persona = "🌊 𝖬𝗂𝖽𝗇𝗂𝗀𝗁𝗍 𝖫𝗈-𝖥𝗂 𝖣𝗋𝗂𝖿𝗍𝖾𝗋"
            else:
                top_mood = "📻 𝖤𝗏𝖾𝗋𝗀𝗋𝖾𝖾𝗇 𝟫𝟢𝗌"
                persona = "📻 𝖤𝗏𝖾𝗋𝗀𝗋𝖾𝖾𝗇 𝖱𝖾𝗍𝗋𝗈 𝖢𝗈𝗇𝗇𝗈𝗂𝗌𝗌𝖾𝗎𝗋"

            return {
                "total_plays": total_plays,
                "current_streak": current_streak,
                "best_streak": best_streak,
                "dedications_sent": dedications_sent,
                "top_track": top_track,
                "time_profile": time_profile,
                "top_mood": top_mood,
                "persona": persona,
            }

        return await self._run(_q, user_id, today_str, yesterday_str)

    # FORCE SUBSCRIBE (DM-ONLY) SETTINGS
    async def get_fsub_config(self) -> tuple[bool, str]:
        if self.fsub_config is None:
            def _q(conn: sqlite3.Connection) -> tuple[bool, str]:
                row = conn.execute(
                    "SELECT fsub_enabled, fsub_channel FROM fsub_settings WHERE id = 1"
                ).fetchone()
                if not row:
                    return True, "heysticky"
                return bool(row["fsub_enabled"]), (row["fsub_channel"] or "heysticky")

            self.fsub_config = await self._run(_q)
        return self.fsub_config

    async def set_fsub_enabled(self, enabled: bool) -> None:
        _, ch = await self.get_fsub_config()
        self.fsub_config = (enabled, ch)

        def _q(conn: sqlite3.Connection, flag: int):
            conn.execute(
                """
                INSERT INTO fsub_settings (id, fsub_enabled, fsub_channel)
                VALUES (1, ?, 'heysticky')
                ON CONFLICT(id) DO UPDATE SET fsub_enabled = excluded.fsub_enabled
                """,
                (flag,),
            )
            conn.commit()

        await self._run(_q, int(enabled))

    async def set_fsub_channel(self, channel: str) -> None:
        self.fsub_config = (True, channel)

        def _q(conn: sqlite3.Connection, ch: str):
            conn.execute(
                """
                INSERT INTO fsub_settings (id, fsub_enabled, fsub_channel)
                VALUES (1, 1, ?)
                ON CONFLICT(id) DO UPDATE SET fsub_channel = excluded.fsub_channel, fsub_enabled = 1
                """,
                (ch,),
            )
            conn.commit()

        await self._run(_q, channel)

    async def load_cache(self) -> None:
        await self.get_chats()
        await self.get_users()
        await self.get_blacklisted(True)
        await self.get_logger()
        await self.get_fsub_config()
        await self.get_maintenance_mode()
        await self.get_sudoers()
        logger.info("Database cache loaded.")


MongoDB = Database
