"""Command execution independent of project lifecycle (tasks + scripts).

A TaskManager owns the running processes keyed by a string, spawns each via
process.spawn_with_log + logs.rotate_task/open_task_writer, and fires a
completion callback from a watcher thread when each process exits.

Besides one-shot tasks it also backs script *services*: ``stop`` kills a
running key's tree and flags it as user-stopped (so the completion callback can
tell a manual Stop from a crash), ``adopt`` re-attaches to a process spawned
by a previous FoxTray run, and ``snapshot`` exposes ``(pid, create_time)`` for
persistence.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import psutil

from foxtray import logs, process

log = logging.getLogger(__name__)

# How long ``stop`` waits for the watcher to observe the exit (and run the
# completion callback) after kill_tree returns. kill_tree itself already waits
# for the tree to die, so this is only a safety bound.
_STOP_WAIT_S = 10.0


class TaskAlreadyRunning(RuntimeError):
    """Raised when .run() is called for a key that is already running."""


@dataclass(frozen=True)
class RunningInfo:
    pid: int
    create_time: float


@dataclass
class _Entry:
    pid: int
    create_time: float
    stopped_by_user: bool = False
    # Set by the watcher once the exit is processed (deregistered + callback).
    done: threading.Event = field(default_factory=threading.Event)


def _create_time(pid: int) -> float:
    try:
        return psutil.Process(pid).create_time()
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        # Exited (or unreadable) before we could look: 0.0 never matches a real
        # ctime, so a persisted record with it is dropped on the next adoption.
        return 0.0


class TaskManager:
    def __init__(
        self,
        kill_tree: Callable[[int], None],
        on_complete: Callable[[str, int, bool], None],
    ) -> None:
        """``on_complete(key, exit_code, stopped_by_user)`` fires on the
        watcher thread when a process exits, unless the exit was caused by
        ``kill_all`` (shutdown)."""
        self._kill_tree = kill_tree
        self._on_complete = on_complete
        self._running: dict[str, _Entry] = {}
        self._lock = threading.Lock()
        self._closing = False

    def is_running(self, key: str) -> bool:
        with self._lock:
            return key in self._running

    def running_keys(self) -> set[str]:
        with self._lock:
            return set(self._running)

    def snapshot(self) -> dict[str, RunningInfo]:
        """``key -> (pid, create_time)`` of every running process."""
        with self._lock:
            return {
                key: RunningInfo(entry.pid, entry.create_time)
                for key, entry in self._running.items()
            }

    def run(self, key: str, command: list[str], cwd: Path) -> None:
        with self._lock:
            if key in self._running:
                raise TaskAlreadyRunning(key)
        logs.rotate_task(key)
        log_file = logs.open_task_writer(key)
        popen = process.spawn_with_log(command, cwd, log_file)
        entry = _Entry(pid=popen.pid, create_time=_create_time(popen.pid))
        self._register(key, entry, popen.wait)

    def adopt(self, key: str, pid: int, create_time: float) -> bool:
        """Track an already-running process (spawned by a previous FoxTray).

        Returns False — and touches nothing — unless ``pid`` is alive with the
        exact ``create_time`` (Windows PID-reuse guard). Never kills anything.
        """
        with self._lock:
            if key in self._running:
                raise TaskAlreadyRunning(key)
        try:
            proc = psutil.Process(pid)
            if proc.create_time() != create_time:
                return False
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return False
        self._register(key, _Entry(pid=pid, create_time=create_time), proc.wait)
        return True

    def _register(self, key: str, entry: _Entry, wait: Callable[[], int | None]) -> None:
        with self._lock:
            self._running[key] = entry
        threading.Thread(
            target=self._watch,
            args=(key, entry, wait),
            name=f"task-{key}",
            daemon=True,
        ).start()

    def _watch(self, key: str, entry: _Entry, wait: Callable[[], int | None]) -> None:
        try:
            exit_code = wait()
        except Exception:
            log.warning("task %s: waiting for exit failed", key, exc_info=True)
            exit_code = None
        if exit_code is None:  # psutil may not know an adopted process's code
            exit_code = -1
        with self._lock:
            # Identity check: after a stop + relaunch the key may already map
            # to a new entry, which must not be deregistered by the old watcher.
            if self._running.get(key) is entry:
                del self._running[key]
            closing = self._closing
        try:
            if not closing:
                self._on_complete(key, exit_code, entry.stopped_by_user)
        except Exception:
            log.warning("task %s on_complete callback failed", key, exc_info=True)
        finally:
            entry.done.set()

    def stop(self, key: str) -> bool:
        """Kill ``key``'s process tree and flag the exit as user-initiated.

        Returns False if ``key`` is not running. Blocks until the watcher has
        processed the exit (bounded by ``_STOP_WAIT_S``), so a caller can
        relaunch the same key right after — that is what Restart does.
        """
        with self._lock:
            entry = self._running.get(key)
            if entry is None:
                return False
            entry.stopped_by_user = True
        try:
            self._kill_tree(entry.pid)
        except Exception:
            log.warning("stop: failed to kill %s", key, exc_info=True)
        if not entry.done.wait(_STOP_WAIT_S):
            log.warning("stop: %s did not exit within %.0fs", key, _STOP_WAIT_S)
        return True

    def kill_all(self) -> int:
        """Shutdown path: kill everything. Completion callbacks are suppressed
        from here on, so exiting FoxTray never triggers balloons or a service
        auto-restart."""
        with self._lock:
            self._closing = True
            victims = list(self._running.items())
            self._running.clear()
        for key, entry in victims:
            entry.stopped_by_user = True
            try:
                self._kill_tree(entry.pid)
            except Exception:
                log.warning("kill_all: failed to kill %s", key, exc_info=True)
        return len(victims)
