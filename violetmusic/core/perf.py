# Licensed under the MIT License.
# Violet Music


import asyncio
import heapq
import logging
import time
from collections import deque
from contextlib import asynccontextmanager
from typing import Coroutine

logger = logging.getLogger(__name__)

PRIORITY_HIGH = 0       # Direct /play and /dedicate
PRIORITY_MEDIUM = 1     # Cache recovery from Telegram storage
PRIORITY_LOW = 2        # Autoplay background preparation
PRIORITY_LOWEST = 3     # Background maintenance / reaper

INTERACTIVE_RESOLVE_SEM = asyncio.Semaphore(2)
PREFETCH_RESOLVE_SEM = asyncio.Semaphore(1)
FFMPEG_TRANS_SEM = asyncio.Semaphore(2)

_active_play_transitions: int = 0
_playback_idle_state: tuple[asyncio.AbstractEventLoop, asyncio.Event] | None = None
_tg_upload_sem_state: tuple[asyncio.AbstractEventLoop, asyncio.Semaphore] | None = None


def _get_playback_idle_event() -> asyncio.Event:
    global _playback_idle_state
    loop = asyncio.get_running_loop()
    if _playback_idle_state is None or _playback_idle_state[0] is not loop:
        ev = asyncio.Event()
        if _active_play_transitions == 0:
            ev.set()
        _playback_idle_state = (loop, ev)
    return _playback_idle_state[1]


def get_tg_upload_sem() -> asyncio.Semaphore:
    global _tg_upload_sem_state
    loop = asyncio.get_running_loop()
    if _tg_upload_sem_state is None or _tg_upload_sem_state[0] is not loop:
        _tg_upload_sem_state = (loop, asyncio.Semaphore(1))
    return _tg_upload_sem_state[1]


def is_playback_transition_active() -> bool:
    return _active_play_transitions > 0


@asynccontextmanager
async def playback_transition():
    global _active_play_transitions
    ev = _get_playback_idle_event()
    _active_play_transitions += 1
    ev.clear()
    try:
        yield
    finally:
        if _active_play_transitions > 0:
            _active_play_transitions -= 1
        if _active_play_transitions == 0:
            ev.set()


async def wait_for_playback_idle(timeout: float = 4.0) -> bool:
    if _active_play_transitions == 0:
        return True
    ev = _get_playback_idle_event()
    try:
        await asyncio.wait_for(ev.wait(), timeout=timeout)
        return True
    except asyncio.TimeoutError:
        return False


class PriorityMediaScheduler:
    """Starvation-safe bounded priority scheduler for 2-vCPU media preparation."""

    def __init__(
        self,
        max_slots: int = 2,
        max_pending: int = 32,
        max_consecutive_high: int = 4,
        aging_seconds: float = 12.0,
    ) -> None:
        self._max_slots = max(1, max_slots)
        self._max_pending = max(4, max_pending)
        self._max_consecutive_high = max(1, max_consecutive_high)
        self._aging_seconds = max(1.0, aging_seconds)
        self._active = 0
        self._seq = 0
        self._consecutive_high = 0
        self._waiters: list[tuple[int, float, int, asyncio.Future]] = []

    def _wake_next(self) -> None:
        now = time.monotonic()
        while self._waiters and self._active < self._max_slots:
            # Anti-starvation: if high-priority ran too many times in a row or a waiter aged out,
            # promote the oldest low-priority waiter once.
            promoted_idx: int | None = None
            if self._consecutive_high >= self._max_consecutive_high:
                for idx, (prio, enq_ts, _, fut) in enumerate(self._waiters):
                    if not fut.done() and prio >= PRIORITY_LOW:
                        promoted_idx = idx
                        break
            if promoted_idx is None:
                for idx, (prio, enq_ts, _, fut) in enumerate(self._waiters):
                    if not fut.done() and prio >= PRIORITY_LOW and (now - enq_ts) >= self._aging_seconds:
                        promoted_idx = idx
                        break

            if promoted_idx is not None:
                prio, _, _, fut = self._waiters.pop(promoted_idx)
                heapq.heapify(self._waiters)
                self._consecutive_high = 0
            else:
                prio, _, _, fut = heapq.heappop(self._waiters)
                if prio <= PRIORITY_MEDIUM:
                    self._consecutive_high += 1
                else:
                    self._consecutive_high = 0

            if fut.done():
                continue
            self._active += 1
            fut.set_result(None)

    async def acquire(self, priority: int = PRIORITY_HIGH) -> None:
        if self._active < self._max_slots and not self._waiters:
            self._active += 1
            if priority <= PRIORITY_MEDIUM:
                self._consecutive_high += 1
            else:
                self._consecutive_high = 0
            return

        if len(self._waiters) >= self._max_pending:
            # Drop/fail-fast only lowest priority if queue is saturated
            if priority >= PRIORITY_LOW:
                raise asyncio.TimeoutError("Media scheduler queue saturated")

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._seq += 1
        heapq.heappush(self._waiters, (int(priority), time.monotonic(), self._seq, fut))
        try:
            await fut
        except BaseException:
            if not fut.done():
                fut.cancel()
            elif not fut.cancelled():
                # Slot was granted just as cancellation arrived; release it
                self.release()
            raise

    def release(self) -> None:
        if self._active > 0:
            self._active -= 1
        self._wake_next()

    @asynccontextmanager
    async def slot(self, priority: int = PRIORITY_HIGH):
        await self.acquire(priority=priority)
        try:
            yield
        finally:
            self.release()

    @property
    def active_count(self) -> int:
        return self._active

    @property
    def pending_count(self) -> int:
        return sum(1 for _, _, _, f in self._waiters if not f.done())


MEDIA_SCHEDULER = PriorityMediaScheduler(max_slots=2)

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


_active_ffmpeg_proc: dict[str, int | float | None] = {
    "pid": None,
    "started_at": 0.0,
}


def set_active_ffmpeg_pid(pid: int | None) -> None:
    if pid is None:
        _active_ffmpeg_proc["pid"] = None
        _active_ffmpeg_proc["started_at"] = 0.0
    else:
        _active_ffmpeg_proc["pid"] = int(pid)
        _active_ffmpeg_proc["started_at"] = time.monotonic()


def get_ffmpeg_diagnostics() -> dict[str, object]:
    pid = _active_ffmpeg_proc.get("pid")
    started = float(_active_ffmpeg_proc.get("started_at") or 0.0)
    bg_cpu_pct: float | None = None
    live_pids: list[int] = []
    live_cpu_sum = 0.0
    cpu_per_core: list[float] | None = None
    try:
        import os
        import psutil

        bg_pid = pid if isinstance(pid, int) and pid > 0 else None
        if bg_pid is not None:
            try:
                proc = psutil.Process(bg_pid)
                if proc.is_running():
                    bg_cpu_pct = round(proc.cpu_percent(interval=None), 1)
            except Exception:
                bg_cpu_pct = None
        try:
            me = psutil.Process(os.getpid())
            for child in me.children(recursive=True):
                try:
                    name = (child.name() or "").lower()
                    if "ffmpeg" in name and child.pid != bg_pid and child.is_running():
                        live_pids.append(int(child.pid))
                        live_cpu_sum += float(child.cpu_percent(interval=None) or 0.0)
                except Exception:
                    continue
        except Exception:
            pass
        try:
            cpu_per_core = [round(float(c), 1) for c in psutil.cpu_percent(interval=None, percpu=True)]
        except Exception:
            cpu_per_core = None
    except Exception:
        pass
    elapsed_s = round(max(0.0, time.monotonic() - started), 2) if pid and started else 0.0
    return {
        "active_ffmpeg": int(_counters.get("active_ffmpeg", 0)),
        "pid": pid if isinstance(pid, int) else None,
        "cpu_pct": bg_cpu_pct,
        "elapsed_s": elapsed_s,
        "live_ffmpeg": len(live_pids),
        "live_pids": live_pids[:8],
        "live_cpu_pct": round(live_cpu_sum, 1),
        "loop_lag_ms": round(float(_loop_stats.get("current_lag_ms", 0.0)), 1),
        "cpu_per_core": cpu_per_core,
    }


def inc_ffmpeg() -> None:
    _counters["active_ffmpeg"] += 1


def dec_ffmpeg() -> None:
    _counters["active_ffmpeg"] = max(0, _counters["active_ffmpeg"] - 1)
    if _counters["active_ffmpeg"] == 0:
        set_active_ffmpeg_pid(None)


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
