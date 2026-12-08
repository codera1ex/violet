import asyncio
import os
import time
from pathlib import Path

from violetmusic import config, db, logger

CACHE_AUDIO_DIR = Path("downloads/cache_audio")


def _protected_db_names() -> set[str]:
    db_name = Path(config.SQLITE_PATH).name
    return {
        ".gitkeep",
        db_name,
        f"{db_name}-wal",
        f"{db_name}-shm",
        f"{db_name}-journal",
    }


def _is_safe_cache_file(file_path: str | Path) -> bool:
    try:
        cache_dir = CACHE_AUDIO_DIR.resolve()
        target = Path(file_path).resolve()
        if cache_dir not in target.parents:
            return False
        if target.name in _protected_db_names():
            return False
        return True
    except OSError:
        return False


def _safe_remove_sync(file_path: str | Path) -> bool:
    try:
        if not _is_safe_cache_file(file_path):
            return False
        target = Path(file_path).resolve()
        if target.is_file():
            os.remove(target)
            return True
    except OSError:
        pass
    return False


def cleanup_partial_media_file(target_path: str | Path) -> None:
    p = Path(target_path)
    _safe_remove_sync(p)
    _safe_remove_sync(Path(f"{p}.temp"))


def _file_valid_sync(file_path: str) -> tuple[bool, int]:
    if not _is_safe_cache_file(file_path):
        return False, 0
    try:
        if os.path.isfile(file_path):
            size = os.path.getsize(file_path)
            return size > 0, size
    except OSError:
        pass
    return False, 0


def find_cached_audio_on_disk(video_id: str, min_bytes: int = 10240) -> str | None:
    if not video_id:
        return None
    for ext in (".m4a", ".opus"):
        candidate = CACHE_AUDIO_DIR / f"{video_id}{ext}"
        try:
            if candidate.is_file() and candidate.stat().st_size > min_bytes:
                return str(candidate)
        except OSError:
            pass
    return None


async def get_valid_cached_audio(cache_key: str) -> str | None:
    try:
        row = await db.get_media_cache(cache_key)
    except Exception as ex:
        logger.debug("media_cache lookup failed for %s: %s", cache_key, ex)
        row = None

    if not row:
        if cache_key.endswith(":audio"):
            video_id = cache_key.split(":", 1)[0]
            return find_cached_audio_on_disk(video_id)
        return None

    now = time.time()
    file_path = row.get("file_path") or ""
    expired = now >= row.get("expires_at", 0)
    valid_file, _ = await asyncio.to_thread(_file_valid_sync, file_path)

    if expired or not valid_file:
        if not expired and not valid_file and row.get("tg_file_id"):
            return None
        if file_path:
            await asyncio.to_thread(_safe_remove_sync, file_path)
        try:
            await db.delete_media_cache(cache_key)
        except Exception:
            pass
        return None

    try:
        await db.touch_media_cache(cache_key, now)
    except Exception:
        pass
    return file_path


async def put_cached_audio(
    cache_key: str,
    video_id: str,
    file_path: str,
    ttl_days: int | None = None,
) -> None:
    if not _is_safe_cache_file(file_path):
        logger.warning("Refusing to cache file outside cache_audio dir: %s", file_path)
        return

    valid_file, file_size = await asyncio.to_thread(_file_valid_sync, file_path)
    if not valid_file:
        return

    days = ttl_days if ttl_days is not None else config.CACHE_TTL_DAYS
    now = time.time()
    expires_at = now + (days * 86400)
    try:
        await db.upsert_media_cache(
            cache_key=cache_key,
            video_id=video_id,
            file_path=file_path,
            file_size=file_size,
            created_at=now,
            expires_at=expires_at,
            last_accessed_at=now,
        )
    except Exception as ex:
        logger.warning("media_cache upsert failed for %s: %s", cache_key, ex)


async def get_tg_cached_audio(video_id: str) -> dict | None:
    return await db.get_tg_cached_audio(video_id)


async def save_tg_cached_audio(
    video_id: str,
    tg_file_id: str,
    tg_chat_id: int,
    tg_message_id: int,
    title: str = "",
    duration: int = 0,
    media_type: str = "audio/mp4",
) -> None:
    await db.save_tg_cached_audio(
        video_id,
        tg_file_id,
        tg_chat_id,
        tg_message_id,
        title=title,
        duration=duration,
        media_type=media_type,
    )


async def invalidate_tg_cached_audio(video_id: str) -> None:
    await db.invalidate_tg_cached_audio(video_id)


async def get_tg_cache_count() -> int:
    return await db.get_tg_cache_count()


async def get_cache_disk_mb() -> float:
    def _calc() -> float:
        if not CACHE_AUDIO_DIR.is_dir():
            return 0.0
        protected = _protected_db_names()
        total = 0
        for entry in CACHE_AUDIO_DIR.iterdir():
            if entry.name in protected:
                continue
            try:
                if entry.is_file():
                    total += entry.stat().st_size
            except OSError:
                pass
        return total / (1024.0 * 1024.0)

    return await asyncio.to_thread(_calc)


async def purge_expired_media_cache() -> int:
    from violetmusic import anon, yt

    now = time.time()
    removed = 0
    active_paths: set[str] = set()

    try:
        rows = await db.list_media_cache()
        for row in rows:
            cache_key = row["cache_key"]
            file_path = row.get("file_path") or ""
            expired = now >= row.get("expires_at", 0)
            valid_file, _ = await asyncio.to_thread(_file_valid_sync, file_path)

            if expired or (not valid_file and not row.get("tg_file_id")):
                if file_path and (anon.is_file_in_use(file_path) or yt.is_path_upload_active(file_path)):
                    try:
                        active_paths.add(str(Path(file_path).resolve()))
                    except OSError:
                        pass
                    continue
                if file_path:
                    await asyncio.to_thread(_safe_remove_sync, file_path)
                await db.delete_media_cache(cache_key)
                removed += 1
            elif valid_file:
                try:
                    active_paths.add(str(Path(file_path).resolve()))
                except OSError:
                    pass
    except Exception as ex:
        logger.warning("media_cache purge failed: %s", ex)

    def _purge_orphans_sync() -> int:
        orphan_count = 0
        if not CACHE_AUDIO_DIR.is_dir():
            return 0
        protected = _protected_db_names()
        now_ts = time.time()
        for entry in CACHE_AUDIO_DIR.iterdir():
            if entry.name in protected:
                continue
            try:
                resolved = str(entry.resolve())
                if entry.is_file() and resolved not in active_paths:
                    if (now_ts - entry.stat().st_mtime) < 1800:
                        continue
                    if anon.is_file_in_use(entry) or yt.is_path_upload_active(entry):
                        continue
                    if _safe_remove_sync(entry):
                        orphan_count += 1
            except OSError:
                pass
        return orphan_count

    removed += await asyncio.to_thread(_purge_orphans_sync)

    if removed:
        logger.info("Purged %d expired/orphan media cache entry(s).", removed)
    return removed


async def purge_hot_disk_cache(
    hot_ttl_seconds: int = 900,
    orphan_ttl_seconds: int = 1800,
) -> int:
    if not CACHE_AUDIO_DIR.is_dir():
        return 0
    from violetmusic import anon, yt

    now = time.time()
    protected = _protected_db_names()
    removed = 0

    def _list_candidates() -> list[tuple[Path, float]]:
        items: list[tuple[Path, float]] = []
        for entry in CACHE_AUDIO_DIR.iterdir():
            if entry.name in protected:
                continue
            try:
                if entry.is_file():
                    items.append((entry, now - entry.stat().st_mtime))
            except OSError:
                continue
        return items

    for entry, age_sec in await asyncio.to_thread(_list_candidates):
        if age_sec < hot_ttl_seconds:
            continue
        if anon.is_file_in_use(entry) or yt.is_path_upload_active(entry):
            continue
        video_id = entry.name.split(".", 1)[0]
        tg_row = await get_tg_cached_audio(video_id)
        if (tg_row and tg_row.get("tg_file_id")) or age_sec >= orphan_ttl_seconds:
            if await asyncio.to_thread(_safe_remove_sync, entry):
                yt.mark_disk_expired(video_id)
                removed += 1

    if removed:
        logger.info("Hot disk reaper removed %d cached audio file(s).", removed)
    return removed


async def run_periodic_media_cleanup() -> None:
    await purge_hot_disk_cache()
    await purge_expired_media_cache()
    await db.wal_checkpoint()


async def media_cache_cleanup_loop(interval: int = 300) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await run_periodic_media_cleanup()
        except asyncio.CancelledError:
            raise
        except Exception as ex:
            logger.debug("Periodic media_cache cleanup error: %s", ex)
