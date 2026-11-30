"""TaskManager unit tests with real short-lived Popens."""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

from foxtray import process, tasks

# Use the real kill_tree so test processes are actually terminated. Fake
# kill_tree stubs would leak 2-10 second Python sleepers under watcher-mode
# pytest runs.
_REAL_KILL_TREE = process.ProcessManager().kill_tree


def _python_exit(code: int) -> list[str]:
    return [sys.executable, "-c", f"import sys; sys.exit({code})"]


def _python_sleep(seconds: float) -> list[str]:
    return [sys.executable, "-c", f"import time; time.sleep({seconds})"]


def _collect_completions(expected: int, timeout: float = 5.0):
    """Return (callback, done_event, completions_list). done_event fires when
    `expected` completions have been recorded."""
    done = threading.Event()
    completions: list[tuple[str, int]] = []

    def _cb(key: str, exit_code: int, stopped_by_user: bool = False) -> None:
        completions.append((key, exit_code))
        if len(completions) >= expected:
            done.set()

    return _cb, done, completions


def test_run_spawns_and_registers(tmp_appdata: Path, tmp_path: Path) -> None:
    kills: list[int] = []
    cb, done, completions = _collect_completions(1)
    tm = tasks.TaskManager(kill_tree=kills.append, on_complete=cb)
    tm.run("task:A:Test", _python_exit(0), tmp_path)
    assert done.wait(5.0), "completion callback did not fire"
    assert completions == [("task:A:Test", 0)]
    assert not tm.is_running("task:A:Test")


def test_run_second_time_same_key_raises(
    tmp_appdata: Path, tmp_path: Path
) -> None:
    cb, _done, _completions = _collect_completions(1)
    tm = tasks.TaskManager(kill_tree=_REAL_KILL_TREE, on_complete=cb)
    tm.run("task:A:Sleep", _python_sleep(2), tmp_path)
    with pytest.raises(tasks.TaskAlreadyRunning):
        tm.run("task:A:Sleep", _python_sleep(2), tmp_path)
    tm.kill_all()  # cleanup — real kill_tree terminates the sleeper


def test_is_running_and_running_keys(tmp_appdata: Path, tmp_path: Path) -> None:
    cb, _done, _completions = _collect_completions(1)
    tm = tasks.TaskManager(kill_tree=_REAL_KILL_TREE, on_complete=cb)
    tm.run("task:A:Sleep", _python_sleep(2), tmp_path)
    assert tm.is_running("task:A:Sleep")
    assert tm.running_keys() == {"task:A:Sleep"}
    tm.kill_all()


def test_on_complete_gets_nonzero_exit(tmp_appdata: Path, tmp_path: Path) -> None:
    cb, done, completions = _collect_completions(1)
    tm = tasks.TaskManager(kill_tree=_REAL_KILL_TREE, on_complete=cb)
    tm.run("task:A:Fail", _python_exit(1), tmp_path)
    assert done.wait(5.0)
    assert completions == [("task:A:Fail", 1)]


def test_kill_all_kills_tracked_popens_and_returns_count(
    tmp_appdata: Path, tmp_path: Path
) -> None:
    # Record each PID the callback sees, while still delegating to the real
    # kill_tree so the sleeper processes are actually terminated.
    killed_pids: list[int] = []
    def _kill_and_record(pid: int) -> None:
        killed_pids.append(pid)
        _REAL_KILL_TREE(pid)
    cb, _done, _completions = _collect_completions(2)
    tm = tasks.TaskManager(kill_tree=_kill_and_record, on_complete=cb)
    tm.run("task:A:One", _python_sleep(10), tmp_path)
    tm.run("task:A:Two", _python_sleep(10), tmp_path)
    killed = tm.kill_all()
    assert killed == 2
    assert len(killed_pids) == 2
    # After kill_all, running_keys should be empty immediately (dict cleared
    # before kill_tree calls).
    assert tm.running_keys() == set()


def test_on_complete_exception_does_not_crash_watcher(
    tmp_appdata: Path, tmp_path: Path
) -> None:
    def _bad_cb(key: str, exit_code: int, stopped_by_user: bool) -> None:
        raise RuntimeError("boom")

    tm = tasks.TaskManager(kill_tree=_REAL_KILL_TREE, on_complete=_bad_cb)
    tm.run("task:A:Test", _python_exit(0), tmp_path)
    # Give the watcher time to complete and hit the except
    deadline = time.monotonic() + 3.0
    while tm.is_running("task:A:Test") and time.monotonic() < deadline:
        time.sleep(0.05)
    # The watcher should have removed the key even though the callback raised
    assert not tm.is_running("task:A:Test")


def _collect_full(expected: int):
    """Like _collect_completions but records (key, exit_code, stopped_by_user)."""
    done = threading.Event()
    calls: list[tuple[str, int, bool]] = []

    def _cb(key: str, exit_code: int, stopped_by_user: bool) -> None:
        calls.append((key, exit_code, stopped_by_user))
        if len(calls) >= expected:
            done.set()

    return _cb, done, calls


def test_stop_kills_and_flags_user_stop(tmp_appdata: Path, tmp_path: Path) -> None:
    cb, done, calls = _collect_full(1)
    tm = tasks.TaskManager(kill_tree=_REAL_KILL_TREE, on_complete=cb)
    tm.run("script:Svc", _python_sleep(30), tmp_path)
    assert tm.stop("script:Svc") is True
    # stop() blocks until the watcher processed the exit.
    assert done.is_set()
    assert len(calls) == 1
    key, _code, stopped = calls[0]
    assert key == "script:Svc"
    assert stopped is True
    assert not tm.is_running("script:Svc")


def test_stop_not_running_returns_false(tmp_appdata: Path) -> None:
    kills: list[int] = []
    cb, _done, calls = _collect_full(1)
    tm = tasks.TaskManager(kill_tree=kills.append, on_complete=cb)
    assert tm.stop("script:Nope") is False
    assert kills == []
    assert calls == []


def test_natural_exit_is_not_flagged_user_stop(tmp_appdata: Path, tmp_path: Path) -> None:
    cb, done, calls = _collect_full(1)
    tm = tasks.TaskManager(kill_tree=_REAL_KILL_TREE, on_complete=cb)
    tm.run("script:Svc", _python_exit(3), tmp_path)
    assert done.wait(5.0)
    assert calls == [("script:Svc", 3, False)]


def test_stop_then_run_same_key_relaunches(tmp_appdata: Path, tmp_path: Path) -> None:
    cb, _done, calls = _collect_full(1)
    tm = tasks.TaskManager(kill_tree=_REAL_KILL_TREE, on_complete=cb)
    tm.run("script:Svc", _python_sleep(30), tmp_path)
    first_pid = tm.snapshot()["script:Svc"].pid
    tm.stop("script:Svc")
    tm.run("script:Svc", _python_sleep(30), tmp_path)
    assert tm.is_running("script:Svc")
    assert tm.snapshot()["script:Svc"].pid != first_pid
    # Only the old process reported, as a user stop; the new one is untouched.
    assert [(c[0], c[2]) for c in calls] == [("script:Svc", True)]
    tm.kill_all()


def test_snapshot_exposes_pid_and_create_time(tmp_appdata: Path, tmp_path: Path) -> None:
    import psutil

    cb, _done, _calls = _collect_full(1)
    tm = tasks.TaskManager(kill_tree=_REAL_KILL_TREE, on_complete=cb)
    tm.run("script:Svc", _python_sleep(30), tmp_path)
    info = tm.snapshot()["script:Svc"]
    assert info.create_time == psutil.Process(info.pid).create_time()
    tm.kill_all()


def test_kill_all_suppresses_completion_callbacks(tmp_appdata: Path, tmp_path: Path) -> None:
    cb, _done, calls = _collect_full(1)
    tm = tasks.TaskManager(kill_tree=_REAL_KILL_TREE, on_complete=cb)
    tm.run("script:Svc", _python_sleep(30), tmp_path)
    assert tm.kill_all() == 1
    time.sleep(0.5)  # give the watcher a chance to (not) fire
    assert calls == []


def test_adopt_tracks_existing_process_and_reports_exit(
    tmp_appdata: Path, tmp_path: Path
) -> None:
    import subprocess

    import psutil

    child = subprocess.Popen(_python_sleep(30))
    try:
        ctime = psutil.Process(child.pid).create_time()
        cb, done, calls = _collect_full(1)
        tm = tasks.TaskManager(kill_tree=_REAL_KILL_TREE, on_complete=cb)
        assert tm.adopt("script:Svc", child.pid, ctime) is True
        assert tm.is_running("script:Svc")
        assert tm.snapshot()["script:Svc"].pid == child.pid
        child.kill()  # dies on its own, from the manager's point of view
        assert done.wait(5.0)
        assert calls[0][0] == "script:Svc"
        assert calls[0][2] is False
        assert not tm.is_running("script:Svc")
    finally:
        child.kill()
        child.wait()


def test_adopt_rejects_create_time_mismatch(tmp_appdata: Path) -> None:
    import subprocess

    import psutil

    child = subprocess.Popen(_python_sleep(30))
    try:
        ctime = psutil.Process(child.pid).create_time()
        kills: list[int] = []
        cb, _done, _calls = _collect_full(1)
        tm = tasks.TaskManager(kill_tree=kills.append, on_complete=cb)
        assert tm.adopt("script:Svc", child.pid, ctime + 1.0) is False
        assert not tm.is_running("script:Svc")
        assert kills == []
        assert child.poll() is None  # never killed
    finally:
        child.kill()
        child.wait()


def test_adopt_rejects_dead_pid(tmp_appdata: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import psutil

    def _raise(pid: int) -> None:
        raise psutil.NoSuchProcess(pid)

    monkeypatch.setattr(tasks.psutil, "Process", _raise)
    cb, _done, _calls = _collect_full(1)
    tm = tasks.TaskManager(kill_tree=_REAL_KILL_TREE, on_complete=cb)
    assert tm.adopt("script:Svc", 4242, 1.0) is False


def test_adopt_running_key_raises(tmp_appdata: Path, tmp_path: Path) -> None:
    cb, _done, _calls = _collect_full(1)
    tm = tasks.TaskManager(kill_tree=_REAL_KILL_TREE, on_complete=cb)
    tm.run("script:Svc", _python_sleep(30), tmp_path)
    with pytest.raises(tasks.TaskAlreadyRunning):
        tm.adopt("script:Svc", 1, 1.0)
    tm.kill_all()
