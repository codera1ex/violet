# Licensed under the MIT License.
# Violet Music


import os
import shutil
import sqlite3
from pathlib import Path
from urllib.parse import urlparse

import psutil
from pyrogram import filters, types

from violetmusic import app, config, db, lang, yt
from violetmusic.helpers._media_cache import CACHE_AUDIO_DIR


def _mask_proxy(proxy_url: str | None) -> str:
    if not proxy_url:
        return "Not configured"
    parsed = urlparse(proxy_url)
    host = parsed.hostname or "?"
    port = f":{parsed.port}" if parsed.port else ""
    auth = "***@" if (parsed.username or parsed.password) else ""
    return f"{parsed.scheme}://{auth}{host}{port}"


def _read_ram_info() -> tuple[float, float]:
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            values: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8").splitlines():
                parts = line.split(":")
                if len(parts) == 2:
                    num = parts[1].strip().split()[0]
                    if num.isdigit():
                        values[parts[0]] = int(num)
            total_kb = values.get("MemTotal", 0)
            avail_kb = values.get("MemAvailable", values.get("MemFree", 0))
            if total_kb > 0:
                used_gb = (total_kb - avail_kb) / (1024 ** 2)
                total_gb = total_kb / (1024 ** 2)
                return used_gb, total_gb
        except OSError:
            pass
    vm = psutil.virtual_memory()
    return (vm.total - vm.available) / (1024 ** 3), vm.total / (1024 ** 3)


def _collect_cacheinfo_sync() -> dict:
    opus_count = 0
    cache_bytes = 0
    if CACHE_AUDIO_DIR.is_dir():
        for entry in CACHE_AUDIO_DIR.iterdir():
            if entry.is_file() and entry.suffix in (".m4a", ".opus"):
                opus_count += 1
                try:
                    cache_bytes += entry.stat().st_size
                except OSError:
                    pass

    db_path = Path(config.SQLITE_PATH)
    db_bytes = 0
    for suffix in ("", "-wal", "-shm"):
        p = Path(f"{db_path}{suffix}")
        if p.is_file():
            try:
                db_bytes += p.stat().st_size
            except OSError:
                pass

    journal_mode = "unknown"
    if db_path.is_file():
        try:
            conn = sqlite3.connect(str(db_path))
            row = conn.execute("PRAGMA journal_mode;").fetchone()
            if row:
                journal_mode = str(row[0]).upper()
            conn.close()
        except sqlite3.Error:
            pass

    disk = shutil.disk_usage(".")
    ram_used_gb, ram_total_gb = _read_ram_info()

    cookies_dir = Path("violetmusic/cookies")
    cookie_files = (
        [f.name for f in cookies_dir.iterdir() if f.is_file() and f.suffix == ".txt"]
        if cookies_dir.is_dir()
        else []
    )

    return {
        "opus_count": opus_count,
        "cache_mb": cache_bytes / (1024 ** 2),
        "db_mb": db_bytes / (1024 ** 2),
        "journal_mode": journal_mode,
        "disk_free_gb": disk.free / (1024 ** 3),
        "disk_total_gb": disk.total / (1024 ** 3),
        "ram_used_gb": ram_used_gb,
        "ram_total_gb": ram_total_gb,
        "cookies_present": len(cookie_files) > 0,
        "cookie_count": len(cookie_files),
    }


@app.on_message(filters.command(["cacheinfo"]) & app.sudoers)
@lang.language()
async def _cacheinfo(_, m: types.Message):
    import asyncio

    info = await asyncio.to_thread(_collect_cacheinfo_sync)
    proxy_str = _mask_proxy(config.YTDLP_PROXY_URL)
    cookies_str = (
        f"Yes ({info['cookie_count']} file{'s' if info['cookie_count'] != 1 else ''})"
        if info["cookies_present"]
        else "No"
    )

    text = (
        "🛠 <b>Violet Music — Cache &amp; System Health</b>\n\n"
        "<blockquote>"
        f"☁️ <b>Cloud Cache:</b> Permanent Telegram Storage\n"
        f"🎧 <b>Local Disk Cache:</b> {info['opus_count']} tracks ({info['cache_mb']:.2f} MB)\n"
        f"🗄 <b>SQLite DB:</b> {info['db_mb']:.2f} MB (<code>{info['journal_mode']}</code>)\n"
        f"💾 <b>Disk Free:</b> {info['disk_free_gb']:.2f} / {info['disk_total_gb']:.2f} GB\n"
        f"🧠 <b>RAM Used:</b> {info['ram_used_gb']:.2f} / {info['ram_total_gb']:.2f} GB\n"
        f"📞 <b>Active VCs:</b> {len(db.active_calls)}\n"
        f"🌐 <b>YTDLP Proxy:</b> <code>{proxy_str}</code>\n"
        f"🍪 <b>Cookies:</b> {cookies_str}"
        "</blockquote>"
    )
    await m.reply_text(text)
