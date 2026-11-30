import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from foxtray import config
from foxtray.ui import actions


@dataclass
class _FakeTaskManager:
    runs: list[tuple[str, list[str], Path]] = field(default_factory=list)
    raises: Exception | None = None
    killed_count: int = 0
    stops: list[str] = field(default_factory=list)
    stop_result: bool = True
    stop_raises: Exception | None = None
    events: list[str] = field(default_factory=list)

    def run(self, key: str, command: list[str], cwd: Path) -> None:
        if self.raises:
            raise self.raises
        self.runs.append((key, command, cwd))
        self.events.append(f"run:{key}")

    def is_running(self, key: str) -> bool:
        return False

    def stop(self, key: str) -> bool:
        if self.stop_raises:
            raise self.stop_raises
        self.stops.append(key)
        self.events.append(f"stop:{key}")
        return self.stop_result

    def kill_all(self) -> int:
        return self.killed_count


def _project(name: str = "Demo") -> config.Project:
    return config.Project(
        name=name,
        url="http://localhost:4200",
        backend=config.Backend(
            path=Path("D:\\proj\\back"),
            venv=".venv",
            command="python manage.py runserver 8000",
            port=8000,
        ),
        frontend=config.Frontend(
            path=Path("D:\\proj\\front"),
            command="ng serve --port 4200",
            port=4200,
        ),
    )


@dataclass
class _FakeIcon:
    notifications: list[tuple[str, str]] = field(default_factory=list)

    def notify(self, message: str, title: str = "") -> None:
        self.notifications.append((title, message))


@dataclass
class _FakeOrchestrator:
    started: list[str] = field(default_factory=list)
    stopped: list[str] = field(default_factory=list)
    stop_all_called: int = 0
    raises: Exception | None = None
    pending_starts: set[str] = field(default_factory=set)

    def start(self, project: Any) -> None:
        if self.raises:
            raise self.raises
        self.started.append(project.name)

    def stop(self, name: str) -> None:
        if self.raises:
            raise self.raises
        self.stopped.append(name)

    def stop_all(self) -> None:
        if self.raises:
            raise self.raises
        self.stop_all_called += 1


def test_on_start_calls_orchestrator() -> None:
    orch = _FakeOrchestrator()
    icon = _FakeIcon()
    actions.on_start(orch, _project(), icon)
    assert orch.started == ["Demo"]
    assert icon.notifications == []


def test_notify_project_up_uses_show_toast_when_provided() -> None:
    recorded: list[tuple[str, str, str]] = []

    def _show_toast(title: str, message: str, url: str) -> None:
        recorded.append((title, message, url))

    icon = _FakeIcon()
    actions.notify_project_up(_project(), icon, show_toast=_show_toast)
    assert recorded == [("FoxTray", "Demo is up", "http://localhost:4200")]
    assert icon.notifications == []


def test_notify_project_up_falls_back_to_icon_notify_on_toast_error() -> None:
    def _boom(title: str, message: str, url: str) -> None:
        raise RuntimeError("toast failed")

    icon = _FakeIcon()
    actions.notify_project_up(_project(), icon, show_toast=_boom)
    assert icon.notifications == [("FoxTray", "Demo is up\nhttp://localhost:4200")]


def test_notify_project_up_falls_back_when_show_toast_is_none() -> None:
    """Without a ToastManager, the fallback balloon still informs the user."""
    icon = _FakeIcon()
    actions.notify_project_up(_project(), icon, show_toast=None)
    assert icon.notifications == [("FoxTray", "Demo is up\nhttp://localhost:4200")]


def test_on_start_notifies_on_exception() -> None:
    orch = _FakeOrchestrator(raises=RuntimeError("boom"))
    icon = _FakeIcon()
    actions.on_start(orch, _project(), icon)
    assert icon.notifications == [("FoxTray error", "boom")]


def test_on_stop_adds_to_user_initiated_and_calls_orchestrator() -> None:
    orch = _FakeOrchestrator()
    icon = _FakeIcon()
    user_initiated: set[str] = set()
    actions.on_stop(orch, _project(), icon, user_initiated)
    assert orch.stopped == ["Demo"]
    assert user_initiated == {"Demo"}


def test_on_stop_notifies_on_exception_but_still_flags_user_initiated() -> None:
    orch = _FakeOrchestrator(raises=RuntimeError("boom"))
    icon = _FakeIcon()
    user_initiated: set[str] = set()
    actions.on_stop(orch, _project(), icon, user_initiated)
    # Even if stop fails, user intent was to stop, so flag it to avoid a
    # false-positive "crashed" notification on the next tick.
    assert user_initiated == {"Demo"}
    assert icon.notifications == [("FoxTray error", "boom")]


def test_on_open_browser_calls_webbrowser_open(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[str] = []
    monkeypatch.setattr(actions, "_open_url", lambda url: captured.append(url))
    actions.on_open_browser(_project(), _FakeIcon())
    assert captured == ["http://localhost:4200"]


def test_on_open_folder_calls_startfile(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[str] = []
    monkeypatch.setattr(actions, "_open_folder_native", lambda p: captured.append(str(p)))
    actions.on_open_folder(Path("D:\\proj\\back"), _FakeIcon())
    assert captured == ["D:\\proj\\back"]


def test_on_stop_all_populates_user_initiated_for_each_active_name() -> None:
    orch = _FakeOrchestrator()
    icon = _FakeIcon()
    user_initiated: set[str] = set()
    # In real use only one project is active, but the handler must cover whatever
    # the state says before stop_all clears it.
    actions.on_stop_all(orch, icon, user_initiated, active_names=["FoxRunner"])
    assert orch.stop_all_called == 1
    assert user_initiated == {"FoxRunner"}


def test_on_exit_calls_icon_stop() -> None:
    class _Icon:
        def __init__(self) -> None:
            self.stopped = False

        def stop(self) -> None:
            self.stopped = True

    icon = _Icon()
    actions.on_exit(icon, _FakeTaskManager())
    assert icon.stopped is True


def test_on_start_adds_to_pending_starts_before_calling_orchestrator() -> None:
    orch = _FakeOrchestrator()
    actions.on_start(orch, _project(), _FakeIcon())
    assert orch.pending_starts == {"Demo"}


def test_on_start_removes_from_pending_starts_on_exception() -> None:
    orch = _FakeOrchestrator(raises=RuntimeError("boom"))
    icon = _FakeIcon()
    actions.on_start(orch, _project(), icon)
    assert orch.pending_starts == set()
    assert icon.notifications == [("FoxTray error", "boom")]


def test_on_stop_all_and_exit_stops_then_exits() -> None:
    class _Icon:
        def __init__(self) -> None:
            self.stopped = False
            self.notifications: list[tuple[str, str]] = []

        def notify(self, message: str, title: str = "") -> None:
            self.notifications.append((title, message))

        def stop(self) -> None:
            self.stopped = True

    orch = _FakeOrchestrator()
    icon = _Icon()
    user_initiated: set[str] = set()
    actions.on_stop_all_and_exit(
        orch, icon, user_initiated, active_names=["FoxRunner"], task_manager=_FakeTaskManager()
    )
    assert orch.stop_all_called == 1
    assert user_initiated == {"FoxRunner"}
    assert icon.stopped is True


def _task() -> config.Task:
    return config.Task(
        name="Migrate", cwd="backend", command="python manage.py migrate"
    )


def _script() -> config.Script:
    return config.Script(
        name="Git pull", path=Path("D:\\proj"), command="git pull"
    )


def test_on_run_task_calls_task_manager_run_with_key_command_cwd() -> None:
    tm = _FakeTaskManager()
    actions.on_run_task(tm, _project(), _task(), _FakeIcon())
    assert len(tm.runs) == 1
    key, command, cwd = tm.runs[0]
    assert key == "task:Demo:Migrate"
    # command: python-swap gives the venv python path
    assert command[0].endswith("python.exe")
    assert command[1:] == ["manage.py", "migrate"]
    assert cwd == _project().backend.path


def test_on_run_task_already_running_notifies() -> None:
    import foxtray.tasks as tasks_mod
    tm = _FakeTaskManager(raises=tasks_mod.TaskAlreadyRunning("task:Demo:Migrate"))
    icon = _FakeIcon()
    actions.on_run_task(tm, _project(), _task(), icon)
    # Balloon content: "Migrate is already running" with title "FoxTray"
    assert any("already running" in message for _title, message in icon.notifications)


def test_on_run_task_unexpected_exception_notifies_error() -> None:
    tm = _FakeTaskManager(raises=RuntimeError("boom"))
    icon = _FakeIcon()
    actions.on_run_task(tm, _project(), _task(), icon)
    assert icon.notifications == [("FoxTray error", "boom")]


def test_on_run_script_calls_task_manager_with_key_and_script_path() -> None:
    tm = _FakeTaskManager()
    actions.on_run_script(tm, _script(), _FakeIcon())
    assert len(tm.runs) == 1
    key, command, cwd = tm.runs[0]
    assert key == "script:Git pull"
    assert command == ["git", "pull"]
    assert cwd == Path("D:\\proj")


def test_on_run_script_already_running_notifies() -> None:
    import foxtray.tasks as tasks_mod
    tm = _FakeTaskManager(raises=tasks_mod.TaskAlreadyRunning("script:Git pull"))
    icon = _FakeIcon()
    actions.on_run_script(tm, _script(), icon)
    assert any("already running" in message for _title, message in icon.notifications)


def test_on_exit_calls_kill_all_and_notifies_if_nonzero() -> None:
    tm = _FakeTaskManager(killed_count=3)

    class _Icon:
        def __init__(self) -> None:
            self.stopped = False
            self.notifications: list[tuple[str, str]] = []
        def notify(self, message: str, title: str = "") -> None:
            self.notifications.append((title, message))
        def stop(self) -> None:
            self.stopped = True

    icon = _Icon()
    actions.on_exit(icon, tm)
    assert icon.stopped is True
    assert any("3" in message and "killed" in message for _t, message in icon.notifications)


def test_on_exit_silent_if_zero_tasks_killed() -> None:
    tm = _FakeTaskManager(killed_count=0)

    class _Icon:
        def __init__(self) -> None:
            self.stopped = False
            self.notifications: list[tuple[str, str]] = []
        def notify(self, message: str, title: str = "") -> None:
            self.notifications.append((title, message))
        def stop(self) -> None:
            self.stopped = True

    icon = _Icon()
    actions.on_exit(icon, tm)
    assert icon.stopped is True
    assert icon.notifications == []


def test_on_stop_all_and_exit_calls_kill_all_and_stop_all() -> None:
    tm = _FakeTaskManager(killed_count=0)
    orch = _FakeOrchestrator()
    user_initiated: set[str] = set()

    class _Icon:
        def __init__(self) -> None:
            self.stopped = False
            self.notifications: list[tuple[str, str]] = []
        def notify(self, message: str, title: str = "") -> None:
            self.notifications.append((title, message))
        def stop(self) -> None:
            self.stopped = True

    icon = _Icon()
    actions.on_stop_all_and_exit(
        orch, icon, user_initiated, active_names=["FoxRunner"], task_manager=tm,
    )
    assert orch.stop_all_called == 1
    assert icon.stopped is True
    # kill_all was invoked (0 in this case — silent)


def test_on_about_calls_show_dialog_with_title_and_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[tuple[str, str]] = []
    done = __import__("threading").Event()
    monkeypatch.setattr(
        actions, "_show_about_dialog",
        lambda title, body: (recorded.append((title, body)), done.set()),
    )
    actions.on_about(_FakeIcon())
    assert done.wait(1.0)
    assert len(recorded) == 1
    title, body = recorded[0]
    assert "About" in title
    assert "Foxugly" in body
    assert "foxugly.com" in body
    assert "Foxugly/FoxTray" in body


def test_on_about_notifies_on_dialog_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done = __import__("threading").Event()
    def _boom(title: str, body: str) -> None:
        done.set()
        raise RuntimeError("boom")
    monkeypatch.setattr(actions, "_show_about_dialog", _boom)
    icon = _FakeIcon()
    actions.on_about(icon)
    assert done.wait(1.0)
    import time
    deadline = time.monotonic() + 1.0
    while not icon.notifications and time.monotonic() < deadline:
        time.sleep(0.01)
    assert icon.notifications == [("FoxTray error", "boom")]


def test_on_about_ignores_second_click_while_dialog_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = __import__("threading").Event()
    release = __import__("threading").Event()
    calls: list[tuple[str, str]] = []

    def _block(title: str, body: str) -> None:
        calls.append((title, body))
        entered.set()
        assert release.wait(1.0)

    monkeypatch.setattr(actions, "_show_about_dialog", _block)
    icon = _FakeIcon()
    actions.on_about(icon)
    assert entered.wait(1.0)
    actions.on_about(icon)
    release.set()
    import time
    deadline = time.monotonic() + 1.0
    while actions._about_dialog_open.is_set() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(calls) == 1


def test_on_restart_calls_stop_then_start_in_background_thread() -> None:
    orch = _FakeOrchestrator()
    icon = _FakeIcon()
    user_initiated: set[str] = set()
    actions.on_restart(orch, _project(), icon, user_initiated)
    # Wait for the background thread to finish (up to 1s)
    import time
    deadline = time.monotonic() + 1.0
    while (orch.started == [] or orch.stopped == []) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert orch.stopped == ["Demo"]
    assert orch.started == ["Demo"]
    assert user_initiated == {"Demo"}


_VALID_YAML = """
projects:
  - name: Demo
    url: http://localhost:4200
    backend:
      path: D:\\\\proj\\\\back
      venv: .venv
      command: python manage.py runserver 8000
      port: 8000
"""


def test_on_validate_config_reports_ok(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(_VALID_YAML, encoding="utf-8")
    icon = _FakeIcon()
    actions.on_validate_config(cfg_path, icon)
    assert any("Config OK" in message and "1 project" in message
               for _title, message in icon.notifications)


def test_on_validate_config_reports_error_with_context(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.yaml"
    # Project with no backend → ConfigError carrying the project context.
    cfg_path.write_text(
        "projects:\n  - name: Demo\n    url: http://localhost:4200\n",
        encoding="utf-8",
    )
    icon = _FakeIcon()
    actions.on_validate_config(cfg_path, icon)
    assert any("Config invalid" in message for _title, message in icon.notifications)


def test_on_validate_config_handles_missing_path() -> None:
    icon = _FakeIcon()
    actions.on_validate_config(None, icon)
    assert icon.notifications  # notified, did not raise


def test_on_restart_invokes_on_done_after_completion() -> None:
    orch = _FakeOrchestrator()
    icon = _FakeIcon()
    done = threading.Event()
    actions.on_restart(orch, _project(), icon, set(), on_done=done.set)
    assert done.wait(1.0)
    assert orch.stopped == ["Demo"]
    assert orch.started == ["Demo"]


def test_on_restart_invokes_on_done_even_on_exception() -> None:
    orch = _FakeOrchestrator(raises=RuntimeError("boom"))
    icon = _FakeIcon()
    done = threading.Event()
    actions.on_restart(orch, _project(), icon, set(), on_done=done.set)
    assert done.wait(1.0)


def test_on_restart_notifies_on_exception_in_thread() -> None:
    orch = _FakeOrchestrator(raises=RuntimeError("boom"))
    icon = _FakeIcon()
    actions.on_restart(orch, _project(), icon, set())
    import time
    deadline = time.monotonic() + 1.0
    while not icon.notifications and time.monotonic() < deadline:
        time.sleep(0.01)
    assert any("boom" in message for _title, message in icon.notifications)


def test_on_open_logs_folder_calls_open_folder_native(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from foxtray import paths
    captured: list[Path] = []
    monkeypatch.setattr(actions, "_open_folder_native", captured.append)
    actions.on_open_logs_folder(_FakeIcon())
    assert captured == [paths.logs_dir()]


def test_on_copy_url_copies_and_fires_balloon(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[str] = []
    monkeypatch.setattr(actions, "_copy_to_clipboard_windows", recorded.append)
    icon = _FakeIcon()
    actions.on_copy_url("http://localhost:4200", icon)
    assert recorded == ["http://localhost:4200"]
    assert any("URL copied" in message and "4200" in message
               for _title, message in icon.notifications)


def test_on_copy_url_notifies_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(text: str) -> None:
        raise RuntimeError("clip died")
    monkeypatch.setattr(actions, "_copy_to_clipboard_windows", _boom)
    icon = _FakeIcon()
    actions.on_copy_url("http://x", icon)
    assert icon.notifications == [("FoxTray error", "clip died")]


def test_on_open_log_opens_existing_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_path = tmp_path / "some.log"
    log_path.write_text("content\n", encoding="utf-8")
    captured: list[Path] = []
    monkeypatch.setattr(actions, "_open_folder_native", captured.append)
    icon = _FakeIcon()
    actions.on_open_log(log_path, icon)
    assert captured == [log_path]
    assert icon.notifications == []


def test_on_open_log_notifies_when_file_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_path = tmp_path / "missing.log"
    monkeypatch.setattr(actions, "_open_folder_native", lambda p: None)
    icon = _FakeIcon()
    actions.on_open_log(log_path, icon)
    assert any("No log yet" in message for _title, message in icon.notifications)


def test_on_open_config_opens_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text("projects: []\n", encoding="utf-8")
    captured: list[Path] = []
    monkeypatch.setattr(actions, "_open_folder_native", captured.append)
    icon = _FakeIcon()
    actions.on_open_config(cfg_path, icon)
    assert captured == [cfg_path]
    assert icon.notifications == []


def test_on_reload_config_runs_callback_and_notifies() -> None:
    called: list[bool] = []
    icon = _FakeIcon()
    actions.on_reload_config(lambda: called.append(True), icon)
    assert called == [True]
    assert icon.notifications == [("FoxTray", "Config reloaded")]


def test_on_reload_config_notifies_on_failure() -> None:
    icon = _FakeIcon()
    actions.on_reload_config(lambda: (_ for _ in ()).throw(RuntimeError("boom")), icon)
    assert icon.notifications == [("FoxTray error", "boom")]


def test_about_body_includes_version() -> None:
    from foxtray import __version__
    assert __version__ in actions._ABOUT_BODY


def test_about_icon_path_points_to_foxtray_ico() -> None:
    assert actions._about_icon_path().name == "foxtray.ico"


def test_on_toggle_autostart_enables_when_currently_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from foxtray import autostart
    enabled_calls: list[Path] = []
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys.executable", r"C:\fake\FoxTray.exe", raising=False)
    monkeypatch.setattr(autostart, "is_enabled", lambda: False)
    monkeypatch.setattr(autostart, "enable", enabled_calls.append)
    monkeypatch.setattr(autostart, "disable", lambda: None)

    icon = _FakeIcon()
    actions.on_toggle_autostart(icon)
    assert enabled_calls == [Path(r"C:\fake\FoxTray.exe")]
    assert any("enabled" in message for _title, message in icon.notifications)


def test_on_toggle_autostart_disables_when_currently_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from foxtray import autostart
    disable_calls: list[bool] = []
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr(autostart, "is_enabled", lambda: True)
    monkeypatch.setattr(autostart, "enable", lambda p: None)
    monkeypatch.setattr(autostart, "disable", lambda: disable_calls.append(True))

    icon = _FakeIcon()
    actions.on_toggle_autostart(icon)
    assert disable_calls == [True]
    assert any("disabled" in message for _title, message in icon.notifications)


def test_on_toggle_autostart_noop_when_not_frozen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from foxtray import autostart
    called: list[bool] = []
    monkeypatch.delattr("sys.frozen", raising=False)
    monkeypatch.setattr(autostart, "is_enabled", lambda: False)
    monkeypatch.setattr(autostart, "enable", lambda p: called.append(True))
    monkeypatch.setattr(autostart, "disable", lambda: called.append(True))

    icon = _FakeIcon()
    actions.on_toggle_autostart(icon)
    assert called == []
    assert any("packaged" in message for _title, message in icon.notifications)


# --- Script stop / restart / exit-clears-services ----------------------------


def _wait_for(predicate: Any, timeout: float = 2.0) -> bool:
    import time
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    return bool(predicate())


def test_on_stop_script_calls_task_manager_stop_and_on_done() -> None:
    tm = _FakeTaskManager(stop_result=True)
    icon = _FakeIcon()
    done = threading.Event()
    actions.on_stop_script(tm, _script(), icon, on_done=done.set)
    assert done.wait(2.0)
    assert tm.stops == ["script:Git pull"]
    assert icon.notifications == []  # the "stopped" balloon comes from on_complete


def test_on_stop_script_not_running_notifies() -> None:
    tm = _FakeTaskManager(stop_result=False)
    icon = _FakeIcon()
    done = threading.Event()
    actions.on_stop_script(tm, _script(), icon, on_done=done.set)
    assert done.wait(2.0)
    assert icon.notifications == [("FoxTray", "Git pull is not running")]


def test_on_stop_script_notifies_on_exception() -> None:
    tm = _FakeTaskManager(stop_raises=RuntimeError("boom"))
    icon = _FakeIcon()
    done = threading.Event()
    actions.on_stop_script(tm, _script(), icon, on_done=done.set)
    assert done.wait(2.0)
    assert icon.notifications == [("FoxTray error", "boom")]


def test_on_restart_script_stops_then_runs_and_clears_restarting() -> None:
    tm = _FakeTaskManager(stop_result=True)
    icon = _FakeIcon()
    restarting: set[str] = set()
    seen_during_stop: list[bool] = []
    original_stop = tm.stop

    def _stop(key: str) -> bool:
        seen_during_stop.append(key in restarting)
        return original_stop(key)

    tm.stop = _stop  # type: ignore[method-assign]
    done = threading.Event()
    actions.on_restart_script(tm, _script(), icon, restarting, on_done=done.set)
    assert done.wait(2.0)
    assert tm.events == ["stop:script:Git pull", "run:script:Git pull"]
    assert seen_during_stop == [True]  # key flagged while the old process dies
    assert restarting == set()
    assert ("FoxTray", "↻ Git pull restarted") in icon.notifications


def test_on_restart_script_notifies_on_run_failure() -> None:
    tm = _FakeTaskManager(stop_result=True, raises=RuntimeError("spawn failed"))
    icon = _FakeIcon()
    restarting: set[str] = set()
    done = threading.Event()
    actions.on_restart_script(tm, _script(), icon, restarting, on_done=done.set)
    assert done.wait(2.0)
    assert icon.notifications == [("FoxTray error", "spawn failed")]
    assert restarting == set()


def test_on_stop_script_on_done_failure_is_swallowed() -> None:
    tm = _FakeTaskManager(stop_result=True)

    def _bad() -> None:
        raise RuntimeError("hook")

    actions.on_stop_script(tm, _script(), _FakeIcon(), on_done=_bad)
    assert _wait_for(lambda: tm.stops == ["script:Git pull"])


def test_on_exit_clears_services_after_kill_all() -> None:
    tm = _FakeTaskManager(killed_count=1)
    order: list[str] = []
    original_kill_all = tm.kill_all

    def _kill_all() -> int:
        order.append("kill_all")
        return original_kill_all()

    tm.kill_all = _kill_all  # type: ignore[method-assign]

    class _Icon:
        stopped = False
        def notify(self, message: str, title: str = "") -> None: ...
        def stop(self) -> None:
            self.stopped = True

    icon = _Icon()
    actions.on_exit(icon, tm, clear_services=lambda: order.append("clear"))
    assert order == ["kill_all", "clear"]
    assert icon.stopped is True


def test_on_exit_survives_clear_services_failure() -> None:
    tm = _FakeTaskManager(killed_count=0)

    class _Icon:
        stopped = False
        def notify(self, message: str, title: str = "") -> None: ...
        def stop(self) -> None:
            self.stopped = True

    def _boom() -> None:
        raise OSError("disk")

    icon = _Icon()
    actions.on_exit(icon, tm, clear_services=_boom)
    assert icon.stopped is True


def test_on_stop_all_and_exit_clears_services() -> None:
    tm = _FakeTaskManager(killed_count=0)
    cleared: list[bool] = []

    class _Icon:
        stopped = False
        def notify(self, message: str, title: str = "") -> None: ...
        def stop(self) -> None:
            self.stopped = True

    actions.on_stop_all_and_exit(
        _FakeOrchestrator(), _Icon(), set(), active_names=[], task_manager=tm,
        clear_services=lambda: cleared.append(True),
    )
    assert cleared == [True]


def test_on_restart_script_reports_old_process_still_running() -> None:
    import foxtray.tasks as tasks_mod
    tm = _FakeTaskManager(stop_result=True, raises=tasks_mod.TaskAlreadyRunning("script:Git pull"))
    icon = _FakeIcon()
    done = threading.Event()
    actions.on_restart_script(tm, _script(), icon, set(), on_done=done.set)
    assert done.wait(2.0)
    assert icon.notifications == [("FoxTray", "⚠ Git pull did not stop; restart aborted")]
