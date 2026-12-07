import os
import time
from pathlib import Path

from violetmusic import db, logger

CACHE_AUDIO_DIR = Path("downloads/cache_audio")


def _safe_remove(file_path: str | Path) -> None:
    try:
        target = Path(file_path).resolve()
        downloads_dir = Path("downloads").resolve()
        if downloads_dir in target.parents and target.is_file():
            os.remove(target)
    except OSError:
        pass


async def get_valid_cached_audio(cache_key: str) -> str | None:
    try:
        doc = await db.media_cache.find_one({"cache_key": cache_key})
    except Exception as ex:
        logger.debug("media_cache lookup failed for %s: %s", cache_key, ex)
        return None

    if not doc:
        return None

    now = time.time()
    file_path = doc.get("file_path")
    if (
        doc.get("expires_at", 0) <= now
        or not file_path
        or not os.path.isfile(file_path)
        or os.path.getsize(file_path) <= 0
    ):
        return None

    try:
        await db.media_cache.update_one(
            {"cache_key": cache_key},
            {"$set": {"last_used_at": now}},
        )
    except Exception:
        pass
    return file_path


async def put_cached_audio(
    cache_key: str,
    video_id: str,
    file_path: str,
    ttl_days: int = 7,
) -> None:
    now = time.time()
    expires_at = now + (ttl_days * 86400)
    try:
        await db.media_cache.update_one(
            {"cache_key": cache_key},
            {
                "$set": {
                    "cache_key": cache_key,
                    "video_id": video_id,
                    "file_path": file_path,
                    "last_used_at": now,
                    "expires_at": expires_at,
                },
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )
    except Exception as ex:
        logger.warning("media_cache upsert failed for %s: %s", cache_key, ex)


async def purge_expired_media_cache() -> int:
    now = time.time()
    removed = 0
    active_paths: set[str] = set()

    try:
        async for doc in db.media_cache.find({}):
            file_path = doc.get("file_path")
            expired = doc.get("expires_at", 0) <= now
            missing = (
                not file_path
                or not os.path.isfile(file_path)
                or os.path.getsize(file_path) <= 0
            )
            if expired or missing:
                if file_path:
                    _safe_remove(file_path)
                await db.media_cache.delete_one({"_id": doc["_id"]})
                removed += 1
            else:
                try:
                    active_paths.add(str(Path(file_path).resolve()))
                except OSError:
                    pass
    except Exception as ex:
        logger.warning("media_cache purge failed: %s", ex)

    if CACHE_AUDIO_DIR.is_dir():
        for entry in CACHE_AUDIO_DIR.iterdir():
            if entry.name == ".gitkeep":
                continue
            try:
                resolved = str(entry.resolve())
                if entry.is_file() and resolved not in active_paths:
                    _safe_remove(entry)
                    removed += 1
            except OSError:
                pass

    if removed:
        logger.info("Purged %d expired/orphan media cache entry(s).", removed)
    return removed
