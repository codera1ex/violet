# Licensed under the MIT License.
# Violet Music


import asyncio
import logging
import time
from collections import deque
from typing import Coroutine

logger = logging.getLogger(__name__)

INTERACTIVE_RESOLVE_SEM = asyncio.Semaphore(2)
PREFETCH_RESOLVE_SEM = asyncio.Semaphore(1)
FFMPEG_TRANS_SEM = asyncio.Semaphore(2)

_tracked_tasks: set[asyncio.Task] = set()
_loop_monitor_task: asyncio.Task | None = None

_metrics: dict[str, deque[float]] = {
    "search_ms": deque(maxlen=200),
    "resolve_ms": deque(maxlen=200),
    "cold_extract_ms": deque(maxlen=200),
    "vc_join_ms": deque(maxlen=200),
    "play_media_ms": deque(maxlen=200),
    "cmd_to_audio_ms": deque(maxlen=200),
    "transition_ms": deque(maxlen=200),
}

_loop_stats: dict[str, float | int] = {
    "current_lag_ms": 0.0,
    "max_lag_ms": 0.0,
    "lag_spikes_over_100ms": 0,
}

_counters: dict[str, int] = {
    "active_ffmpeg": 0,
    "cache_hits": 0,
    "cache_misses": 0,
    "tg_cache_hits": 0,
    "tg_cache_misses": 0,
    "upload_success": 0,
    "upload_failure": 0,
    "pending_uploads": 0,
    "cache_invalidations": 0,
}


def spawn_tracked_task(coro: Coroutine, name: str | None = None) -> asyncio.Task:
    task = asyncio.create_task(coro, name=name)
    _tracked_tasks.add(task)

    def _on_done(done_task: asyncio.Task) -> None:
        _tracked_tasks.discard(done_task)
        if done_task.cancelled():
            return
        exc = done_task.exception()
        if exc is not None:
            logger.warning(
                "Background task %s failed: %s: %s",
                done_task.get_name(),
                type(exc).__name__,
                exc,
            )

    task.add_done_callback(_on_done)
    return task


async def cancel_all_tracked_tasks() -> None:
    tasks_copy = list(_tracked_tasks)
    for task in tasks_copy:
        if not task.done():
            task.cancel()
    if tasks_copy:
        await asyncio.gather(*tasks_copy, return_exceptions=True)
    _tracked_tasks.clear()


async def _loop_monitor_worker() -> None:
    expected_interval = 1.0
    while True:
        t0 = time.perf_counter()
        await asyncio.sleep(expected_interval)
        lag_ms = max(0.0, (time.perf_counter() - t0 - expected_interval) * 1000.0)
        _loop_stats["current_lag_ms"] = lag_ms
        if lag_ms > float(_loop_stats["max_lag_ms"]):
            _loop_stats["max_lag_ms"] = lag_ms
        if lag_ms > 100.0:
            _loop_stats["lag_spikes_over_100ms"] = int(_loop_stats["lag_spikes_over_100ms"]) + 1
        if lag_ms > 150.0:
            logger.warning("Event-loop lag spike detected: %.1fms", lag_ms)


def start_loop_monitor() -> None:
    global _loop_monitor_task
    if _loop_monitor_task is None or _loop_monitor_task.done():
        _loop_monitor_task = asyncio.create_task(
            _loop_monitor_worker(), name="event_loop_monitor"
        )


async def stop_loop_monitor() -> None:
    global _loop_monitor_task
    if _loop_monitor_task is not None and not _loop_monitor_task.done():
        _loop_monitor_task.cancel()
        try:
            await _loop_monitor_task
        except asyncio.CancelledError:
            pass
    _loop_monitor_task = None


def record_metric(name: str, ms: float) -> None:
    buf = _metrics.get(name)
    if buf is not None and ms >= 0:
        buf.append(float(ms))


def inc_ffmpeg() -> None:
    _counters["active_ffmpeg"] += 1


def dec_ffmpeg() -> None:
    _counters["active_ffmpeg"] = max(0, _counters["active_ffmpeg"] - 1)


def record_cache_hit() -> None:
    _counters["cache_hits"] += 1


def record_cache_miss() -> None:
    _counters["cache_misses"] += 1


def record_tg_cache_hit() -> None:
    _counters["tg_cache_hits"] += 1


def record_tg_cache_miss() -> None:
    _counters["tg_cache_misses"] += 1


def record_upload_success() -> None:
    _counters["upload_success"] += 1


def record_upload_failure() -> None:
    _counters["upload_failure"] += 1


def set_pending_uploads(count: int) -> None:
    _counters["pending_uploads"] = max(0, int(count))


def record_cache_invalidation() -> None:
    _counters["cache_invalidations"] += 1


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


def get_perf_summary() -> dict:
    summary: dict = {}
    for key, buf in _metrics.items():
        vals = list(buf)
        summary[key] = {
            "count": len(vals),
            "p50": round(_percentile(vals, 50), 1),
            "p95": round(_percentile(vals, 95), 1),
        }
    hits = _counters["cache_hits"]
    misses = _counters["cache_misses"]
    total_lookups = hits + misses
    tg_hits = _counters["tg_cache_hits"]
    tg_misses = _counters["tg_cache_misses"]
    tg_total = tg_hits + tg_misses
    summary["loop"] = {
        "current_lag_ms": round(float(_loop_stats["current_lag_ms"]), 1),
        "max_lag_ms": round(float(_loop_stats["max_lag_ms"]), 1),
        "lag_spikes_over_100ms": int(_loop_stats["lag_spikes_over_100ms"]),
    }
    summary["active_ffmpeg"] = _counters["active_ffmpeg"]
    summary["tracked_tasks"] = len(_tracked_tasks)
    summary["cache_hits"] = hits
    summary["cache_misses"] = misses
    summary["cache_hit_rate"] = round((hits * 100.0 / total_lookups), 1) if total_lookups else 0.0
    summary["tg_cache_hits"] = tg_hits
    summary["tg_cache_misses"] = tg_misses
    summary["tg_cache_hit_rate"] = round((tg_hits * 100.0 / tg_total), 1) if tg_total else 0.0
    summary["upload_success"] = _counters["upload_success"]
    summary["upload_failure"] = _counters["upload_failure"]
    summary["pending_uploads"] = _counters["pending_uploads"]
    summary["cache_invalidations"] = _counters["cache_invalidations"]
    return summary
