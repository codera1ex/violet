# Licensed under the MIT License.
# Violet Music


import shutil
from pathlib import Path

from violetmusic import logger


def ensure_dirs():
    """
    Ensure that the necessary directories exist.
    """
    if not shutil.which("deno") or not shutil.which("ffmpeg"):
        raise RuntimeError("Deno and FFmpeg must be installed and accessible in the system PATH.")

    for dir in ["cache", "downloads", "downloads/cache_audio"]:
        Path(dir).mkdir(parents=True, exist_ok=True)
    logger.info("Cache directories updated.")


def cleanup_stale_downloads() -> int:
    """Remove leftover files inside downloads/ on startup, preserving .gitkeep and cache_audio."""
    downloads_dir = Path("downloads")
    if not downloads_dir.is_dir():
        return 0
    removed = 0
    for entry in downloads_dir.iterdir():
        if entry.name in (".gitkeep", "cache_audio"):
            continue
        try:
            if entry.is_file() or entry.is_symlink():
                entry.unlink()
                removed += 1
            elif entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
        except OSError:
            pass
    if removed:
        logger.info("Cleaned up %d stale file(s) in downloads/.", removed)
    return removed
