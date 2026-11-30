"""Persistence of the currently-active project and its subprocess PIDs.

``ActiveProject`` also carries the ``psutil.Process(pid).create_time()`` of
each child captured at spawn. Windows recycles PIDs aggressively, so a
bare ``psutil.pid_exists(pid)`` check can match an unrelated process that
inherited the number — and the orchestrator would then kill that innocent
process. ``pid_alive`` below compares both the PID *and* the create_time
so the identity of the process is verified before any destructive action.

``services`` records the running script *services* (``mode: service``) the
same way — name → (pid, create_time) — so a restarted tray can re-adopt them.
Several writers share state.json (the orchestrator for ``active``, the tray
for ``services``), so each one goes through a read-modify-write helper
(``set_active`` / ``set_services``) that preserves the other field.
"""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict, dataclass, field
from typing import Any

import psutil

from foxtray import paths

log = logging.getLogger(__name__)

# Serialises in-process read-modify-write cycles on state.json (orchestrator
# thread vs. task watcher threads). Re-entrant so clear_if_orphaned can hold it
# across its load + set_active.
_lock = threading.RLock()


@dataclass(frozen=True)
class ActiveProject:
    name: str
    backend_pid: int
    frontend_pid: int | None
    # Default 0.0 / None only exists so tests can construct the dataclass
    # without threading a real psutil create_time through every fixture.
    # Production code (Orchestrator.start) always captures and passes the
    # real ctimes — that's what the PID-reuse guard relies on.
    backend_create_time: float = 0.0
    frontend_create_time: float | None = None


@dataclass(frozen=True)
class ServiceRecord:
    """A running script service: its root PID and that PID's create_time."""
    pid: int
    create_time: float


@dataclass(frozen=True)
class State:
    active: ActiveProject | None
    # Script name -> record. Absent from state.json written by older builds.
    services: dict[str, ServiceRecord] = field(default_factory=dict)


def _parse_services(raw: Any) -> dict[str, ServiceRecord]:
    """Parse the ``services`` mapping, dropping (with a warning) any malformed
    entry instead of discarding the whole file."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        log.warning("state.json: 'services' is not a mapping; ignoring it")
        return {}
    services: dict[str, ServiceRecord] = {}
    for name, entry in raw.items():
        pid = entry.get("pid") if isinstance(entry, dict) else None
        ctime = entry.get("create_time") if isinstance(entry, dict) else None
        if (
            not isinstance(name, str)
            or not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0
            or not isinstance(ctime, int | float) or isinstance(ctime, bool)
        ):
            log.warning("state.json: dropping malformed service entry %r: %r", name, entry)
            continue
        services[name] = ServiceRecord(pid=pid, create_time=float(ctime))
    return services


def load() -> State:
    path = paths.state_file()
    if not path.exists():
        return State(active=None)
    try:
        raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise TypeError("state.json root is not an object")
    except (OSError, json.JSONDecodeError, TypeError):
        log.warning("state.json is unreadable or malformed; treating as empty", exc_info=True)
        return State(active=None)
    services = _parse_services(raw.get("services"))
    active_raw = raw.get("active")
    if not active_raw:
        return State(active=None, services=services)
    try:
        return State(active=ActiveProject(**active_raw), services=services)
    except (TypeError, KeyError):
        # Unknown / missing ActiveProject fields (schema drift between FoxTray
        # builds): we can't trust those PIDs, so drop the entry. The services
        # section is parsed independently and survives.
        log.warning("state.json 'active' entry is malformed; dropping it", exc_info=True)
        return State(active=None, services=services)


def save(state: State) -> None:
    paths.ensure_dirs()
    path = paths.state_file()
    payload = {
        "active": asdict(state.active) if state.active else None,
        "services": {name: asdict(rec) for name, rec in state.services.items()},
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def set_active(active: ActiveProject | None) -> None:
    """Replace ``active`` and keep the persisted services untouched."""
    with _lock:
        save(State(active=active, services=load().services))


def set_services(services: dict[str, ServiceRecord]) -> None:
    """Replace ``services`` and keep the active project untouched."""
    with _lock:
        save(State(active=load().active, services=dict(services)))


def clear() -> None:
    """Forget the active project (persisted services are kept)."""
    set_active(None)


def clear_services() -> None:
    set_services({})


def pid_alive(pid: int, create_time: float) -> bool:
    """True iff ``pid`` is running AND its ``create_time()`` matches ``create_time``.

    The ctime match guards against Windows PID reuse: after our backend dies,
    the same PID can be reassigned to any process, and a plain ``pid_exists``
    check would wrongly conclude "still running" — and a subsequent
    ``kill_tree`` would target a stranger.
    """
    try:
        proc = psutil.Process(pid)
        return proc.create_time() == create_time
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return False


def clear_if_orphaned() -> bool:
    """Clear state.json.active if both recorded children are dead (PID-reuse-safe).

    Returns True if a clear was performed, False otherwise.
    """
    with _lock:
        s = load()
        if s.active is None:
            return False
        backend_alive = pid_alive(s.active.backend_pid, s.active.backend_create_time)
        frontend_alive = (
            s.active.frontend_pid is not None
            and s.active.frontend_create_time is not None
            and pid_alive(s.active.frontend_pid, s.active.frontend_create_time)
        )
        if backend_alive or frontend_alive:
            return False
        set_active(None)
        return True
