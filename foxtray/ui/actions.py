"""Menu action handlers. Each catches its own exceptions and notifies via icon."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from foxtray import __version__, config, tasks
from foxtray.project import Orchestrator
from foxtray.ui import icons

log = logging.getLogger(__name__)


class Notifier(Protocol):
    def notify(self, message: str, title: str = "") -> None: ...


class Closable(Protocol):
    def stop(self) -> None: ...


class NotifierClosable(Notifier, Closable, Protocol):
    """Combined Protocol for icons that must both notify and shut down."""


class ReloadableConfig(Protocol):
    def __call__(self) -> None: ...


def _open_url(url: str) -> None:
    webbrowser.open(url)


def _open_folder_native(path: Path) -> None:
    os.startfile(str(path))


def _notify_error(icon: Notifier, exc: Exception) -> None:
    log.warning("tray handler failed", exc_info=True)
    icon.notify(str(exc), title="FoxTray error")


ShowToastCallable = Callable[[str, str, str], None]


def notify_project_up(
    project: config.Project,
    icon: Notifier,
    show_toast: ShowToastCallable | None = None,
) -> None:
    """Display a clickable "X is up" toast. Falls back to icon.notify if the
    toast callable is None or raises — the notification must always fire.
    ``show_toast`` is ``ToastManager.show`` in production; tests can pass a
    fake or leave it ``None`` to exercise the balloon fallback path."""
    message = f"{project.name} is up"
    if show_toast is not None:
        try:
            show_toast("FoxTray", message, project.url)
            return
        except Exception:
            log.warning("clickable project toast failed", exc_info=True)
    icon.notify(f"{message}\n{project.url}", title="FoxTray")


def on_start(orchestrator: Orchestrator, project: config.Project, icon: Notifier) -> None:
    orchestrator.pending_starts.add(project.name)
    try:
        orchestrator.start(project)
    except Exception as exc:
        orchestrator.pending_starts.discard(project.name)
        _notify_error(icon, exc)


def on_stop(
    orchestrator: Orchestrator,
    project: config.Project,
    icon: Notifier,
    user_initiated: set[str],
) -> None:
    user_initiated.add(project.name)
    try:
        orchestrator.stop(project.name)
    except Exception as exc:
        _notify_error(icon, exc)


def on_open_browser(project: config.Project, icon: Notifier) -> None:
    try:
        _open_url(project.url)
    except Exception as exc:
        _notify_error(icon, exc)


def on_open_folder(path: Path, icon: Notifier) -> None:
    try:
        _open_folder_native(path)
    except Exception as exc:
        _notify_error(icon, exc)


def on_stop_all(
    orchestrator: Orchestrator,
    icon: Notifier,
    user_initiated: set[str],
    active_names: Sequence[str],
) -> None:
    for name in active_names:
        user_initiated.add(name)
    try:
        orchestrator.stop_all()
    except Exception as exc:
        _notify_error(icon, exc)


class _TaskRunnerProtocol(Protocol):
    def run(self, key: str, command: list[str], cwd: Path) -> None: ...
    def is_running(self, key: str) -> bool: ...
    def stop(self, key: str) -> bool: ...
    def kill_all(self) -> int: ...


def _kill_all_and_forget(
    icon: object,
    task_manager: _TaskRunnerProtocol,
    clear_services: Callable[[], None] | None,
) -> None:
    killed = task_manager.kill_all()
    # Everything (services included) is dead now: drop the persisted services
    # so the next tray start doesn't look for them.
    if clear_services is not None:
        try:
            clear_services()
        except Exception:
            log.warning("clearing persisted services failed", exc_info=True)
    if killed > 0:
        try:
            icon.notify(f"{killed} task(s) killed", title="FoxTray")  # type: ignore[attr-defined]
        except Exception:
            pass


def on_exit(
    icon: Closable,
    task_manager: _TaskRunnerProtocol,
    clear_services: Callable[[], None] | None = None,
) -> None:
    _kill_all_and_forget(icon, task_manager, clear_services)
    icon.stop()


def on_stop_all_and_exit(
    orchestrator: Orchestrator,
    icon: NotifierClosable,
    user_initiated: set[str],
    active_names: Sequence[str],
    task_manager: _TaskRunnerProtocol,
    clear_services: Callable[[], None] | None = None,
) -> None:
    for name in active_names:
        user_initiated.add(name)
    try:
        orchestrator.stop_all()
    except Exception as exc:
        if hasattr(icon, "notify"):
            _notify_error(icon, exc)  # type: ignore[arg-type]
    _kill_all_and_forget(icon, task_manager, clear_services)
    icon.stop()


def on_run_task(
    task_manager: _TaskRunnerProtocol,
    project: config.Project,
    task: config.Task,
    icon: Notifier,
) -> None:
    key = f"task:{project.name}:{task.name}"
    try:
        task_manager.run(
            key, task.resolved_command(project), task.resolved_cwd(project)
        )
    except tasks.TaskAlreadyRunning:
        icon.notify(f"{task.name} is already running", title="FoxTray")
    except Exception as exc:
        _notify_error(icon, exc)


def on_run_script(
    task_manager: _TaskRunnerProtocol,
    script: config.Script,
    icon: Notifier,
) -> None:
    try:
        task_manager.run(script.key, script.resolved_command(), script.path)
    except tasks.TaskAlreadyRunning:
        icon.notify(f"{script.name} is already running", title="FoxTray")
    except Exception as exc:
        _notify_error(icon, exc)


def _run_hook(on_done: Callable[[], None] | None, what: str) -> None:
    if on_done is None:
        return
    try:
        on_done()
    except Exception:
        log.warning("%s on_done hook failed", what, exc_info=True)


def on_stop_script(
    task_manager: _TaskRunnerProtocol,
    script: config.Script,
    icon: Notifier,
    on_done: Callable[[], None] | None = None,
) -> None:
    """Kill a running script (service or oneshot) in a background thread —
    kill_tree can take seconds and the pystray menu thread must stay free.
    The "<name> stopped" balloon comes from the completion callback."""
    def _run() -> None:
        try:
            if not task_manager.stop(script.key):
                icon.notify(f"{script.name} is not running", title="FoxTray")
        except Exception as exc:
            _notify_error(icon, exc)
        finally:
            _run_hook(on_done, "on_stop_script")
    threading.Thread(target=_run, name=f"stop-{script.key}", daemon=True).start()


def on_restart_script(
    task_manager: _TaskRunnerProtocol,
    script: config.Script,
    icon: Notifier,
    restarting: set[str],
    on_done: Callable[[], None] | None = None,
) -> None:
    """Stop (waiting for the tree to die) then start again, in a background
    thread. ``restarting`` carries the key while it runs so the completion
    callback of the old process stays silent (no "stopped" balloon)."""
    def _run() -> None:
        restarting.add(script.key)
        try:
            task_manager.stop(script.key)
            task_manager.run(script.key, script.resolved_command(), script.path)
            icon.notify(f"↻ {script.name} restarted", title="FoxTray")
        except tasks.TaskAlreadyRunning:
            # stop() timed out: the old process is still there.
            icon.notify(f"⚠ {script.name} did not stop; restart aborted", title="FoxTray")
        except Exception as exc:
            _notify_error(icon, exc)
        finally:
            restarting.discard(script.key)
            _run_hook(on_done, "on_restart_script")
    threading.Thread(target=_run, name=f"restart-{script.key}", daemon=True).start()


_ABOUT_TITLE = "About FoxTray"
_ABOUT_BODY = (
    f"FoxTray v{__version__}\n"
    "Windows tray launcher for Django + Angular project pairs.\n\n"
    "Author: Foxugly\n"
    "Website: https://foxugly.com\n"
    "Repository: https://github.com/Foxugly/FoxTray"
)
_about_dialog_open = threading.Event()


def _about_icon_path() -> Path:
    return icons._assets_dir() / "foxtray.ico"


def _show_about_dialog(title: str, body: str) -> None:
    """Open a small native-feeling About window with clickable links."""
    from PIL import Image, ImageTk

    root = tk.Tk()
    root.title(title)
    root.resizable(False, False)
    root.configure(padx=16, pady=16)

    try:
        root.iconbitmap(str(_about_icon_path()))
    except Exception:
        pass

    root.attributes("-topmost", True)
    root.after(250, lambda: root.attributes("-topmost", False))

    icon_label = None
    image = None
    try:
        image = ImageTk.PhotoImage(Image.open(_about_icon_path()).resize((32, 32)))
        icon_label = tk.Label(root, image=image)
        icon_label.image = image
        icon_label.grid(row=0, column=0, rowspan=2, padx=(0, 12), sticky="n")
    except Exception:
        pass

    lines = body.splitlines()
    headline = lines[0]
    description = lines[1] if len(lines) > 1 else ""

    tk.Label(
        root,
        text=headline,
        font=("Segoe UI", 11, "bold"),
        anchor="w",
        justify="left",
    ).grid(row=0, column=1, sticky="w")
    tk.Label(
        root,
        text=description,
        anchor="w",
        justify="left",
        wraplength=360,
    ).grid(row=1, column=1, sticky="w", pady=(0, 10))

    details = tk.Frame(root)
    details.grid(row=2, column=0, columnspan=2, sticky="w")

    tk.Label(details, text="Author: Foxugly", anchor="w", justify="left").grid(
        row=0, column=0, sticky="w", pady=(0, 4)
    )

    def _add_link(row: int, label: str, url: str) -> None:
        tk.Label(details, text=f"{label}:", anchor="w", justify="left").grid(
            row=row, column=0, sticky="w"
        )
        link = tk.Label(
            details,
            text=url,
            fg="#0a66cc",
            cursor="hand2",
            anchor="w",
            justify="left",
        )
        link.grid(row=row, column=1, sticky="w", padx=(6, 0))
        link.bind("<Button-1>", lambda _event, target=url: _open_url(target))

    _add_link(1, "Website", "https://foxugly.com")
    _add_link(2, "Repository", "https://github.com/Foxugly/FoxTray")

    buttons = tk.Frame(root)
    buttons.grid(row=3, column=0, columnspan=2, sticky="e", pady=(14, 0))
    tk.Button(buttons, text="OK", width=10, command=root.destroy).pack()

    root.protocol("WM_DELETE_WINDOW", root.destroy)
    root.mainloop()


def on_about(icon: Notifier) -> None:
    if _about_dialog_open.is_set():
        return

    def _run() -> None:
        _about_dialog_open.set()
        try:
            _show_about_dialog(_ABOUT_TITLE, _ABOUT_BODY)
        except Exception as exc:
            _notify_error(icon, exc)
        finally:
            _about_dialog_open.clear()

    threading.Thread(target=_run, name="foxtray-about", daemon=True).start()


def on_restart(
    orchestrator: Orchestrator,
    project: config.Project,
    icon: Notifier,
    user_initiated: set[str],
    on_done: Callable[[], None] | None = None,
) -> None:
    """Stop then start in a background thread. The menu-callback thread
    returns immediately so pystray stays responsive during the kill/wait.
    ``on_done`` (if given) fires in the worker thread after the restart
    settles — success or failure — so the caller can refresh the tray
    without waiting out the poll interval."""
    def _run() -> None:
        user_initiated.add(project.name)
        try:
            orchestrator.stop(project.name)
            orchestrator.start(project)
        except Exception as exc:
            _notify_error(icon, exc)
        finally:
            if on_done is not None:
                try:
                    on_done()
                except Exception:
                    log.warning("on_restart on_done hook failed", exc_info=True)
    threading.Thread(target=_run, name=f"restart-{project.name}", daemon=True).start()


def on_open_logs_folder(icon: Notifier) -> None:
    from foxtray import paths
    try:
        _open_folder_native(paths.logs_dir())
    except Exception as exc:
        _notify_error(icon, exc)


def _copy_to_clipboard_windows(text: str) -> None:
    """Copy text to Windows clipboard via built-in clip.exe."""
    subprocess.run(
        ["clip"], input=text, text=True, check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def on_copy_url(url: str, icon: Notifier) -> None:
    try:
        _copy_to_clipboard_windows(url)
        icon.notify(f"URL copied: {url}", title="FoxTray")
    except Exception as exc:
        _notify_error(icon, exc)


def on_open_log(log_path: Path, icon: Notifier) -> None:
    try:
        if not log_path.exists():
            icon.notify(f"No log yet: {log_path.name}", title="FoxTray")
            return
        _open_folder_native(log_path)
    except Exception as exc:
        _notify_error(icon, exc)


def on_open_config(config_path: Path | None, icon: Notifier) -> None:
    try:
        if config_path is None:
            raise RuntimeError("No config path available")
        _open_folder_native(config_path)
    except Exception as exc:
        _notify_error(icon, exc)


def on_reload_config(reload_config: ReloadableConfig, icon: Notifier) -> None:
    try:
        reload_config()
        icon.notify("Config reloaded", title="FoxTray")
    except Exception as exc:
        _notify_error(icon, exc)


def on_validate_config(config_path: Path | None, icon: Notifier) -> None:
    """Parse config.yaml and report the result without applying it — lets the
    user check an edit before reloading. Reports the specific ConfigError
    (which already carries the offending project/task context) on failure."""
    try:
        if config_path is None:
            raise RuntimeError("No config path available")
        cfg = config.load(config_path)
        icon.notify(
            f"Config OK — {len(cfg.projects)} project(s), {len(cfg.scripts)} script(s)",
            title="FoxTray",
        )
    except config.ConfigError as exc:
        icon.notify(f"Config invalid: {exc}", title="FoxTray error")
    except Exception as exc:
        _notify_error(icon, exc)


def on_toggle_autostart(icon: Notifier) -> None:
    from foxtray import autostart
    if not getattr(sys, "frozen", False):
        icon.notify(
            "Autostart only works for the packaged .exe (dev mode skipped)",
            title="FoxTray",
        )
        return
    try:
        if autostart.is_enabled():
            autostart.disable()
            icon.notify("Autostart disabled", title="FoxTray")
        else:
            autostart.enable(Path(sys.executable))
            icon.notify("Autostart enabled", title="FoxTray")
    except Exception as exc:
        _notify_error(icon, exc)
