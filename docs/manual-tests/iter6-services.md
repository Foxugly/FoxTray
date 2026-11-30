# FoxTray Iter 6 — Script services — Manual Test Log

Prerequisite: Iter 4a passed (scripts submenu).

## Environment

- Date: <fill>
- HEAD: <commit sha>
- Full test suite: `./.venv/Scripts/python.exe -m pytest -v` (must show all green)

## Setup — add a service and a crashing service to `config.yaml`

```yaml
scripts:
  - name: Ticker
    path: D:\PycharmProjects\FoxTray
    venv: .venv
    command: python -u -c "import time; [print(i, flush=True) or time.sleep(1) for i in range(10**6)]"
    mode: service
  - name: Crasher
    path: D:\PycharmProjects\FoxTray
    venv: .venv
    command: python -c "import time; time.sleep(5); raise SystemExit(3)"
    mode: service
    auto_restart: true
  - name: Slow sleep
    path: D:\PycharmProjects\FoxTray
    venv: .venv
    command: python -c "import time; time.sleep(30); print('done')"
```

- [ ] `python main.py validate` → `Config OK`.
- [ ] Set `mode: daemon` on Ticker → `validate` reports `mode must be one of ['oneshot', 'service']`. Revert.
- [ ] Add `auto_restart: true` to Slow sleep → `validate` reports `auto_restart requires mode: service`. Revert.

## Start / Stop / Restart

- [ ] `python main.py tray`. Scripts ▸ shows `○ Ticker` with **Start** and **Open log**.
- [ ] Ticker ▸ Open log before any run → balloon « No log yet: script_Ticker.log ».
- [ ] Ticker ▸ Start. Re-open the menu: `● Ticker` with **Stop**, **Restart**, **Open log**.
- [ ] Ticker ▸ Open log → the log opens and keeps growing (one number per second).
- [ ] `%APPDATA%\foxtray\state.json` has a `services` entry `Ticker` with `pid` + `create_time`.
- [ ] Ticker ▸ Restart → balloon « ↻ Ticker restarted » (no « stopped » balloon); Task Manager shows a new python PID, the old one is gone; the log restarted from 0.
- [ ] Ticker ▸ Stop → balloon « Ticker stopped » (no « failed » / « unexpectedly » wording); the menu shows `○ Ticker`; `services` in state.json no longer lists it.

## Crash + auto-restart

- [ ] Start Ticker, then kill its python.exe in Task Manager → balloon « ⚠ Ticker stopped unexpectedly — see …script_Ticker.log »; no relaunch (no `auto_restart`).
- [ ] Crasher ▸ Start. Every ~5 s: « ⚠ Crasher stopped unexpectedly » then « ↻ auto-restarting Crasher ».
- [ ] After 3 relaunches within 120 s: « ⚠ Crasher: auto-restart giving up (crash loop) »; the menu shows `○ Crasher`.

## Oneshot scripts

- [ ] Click Slow sleep → the entry becomes `Slow sleep (running…)` with **Stop** and **Open log**.
- [ ] Stop → balloon « Slow sleep stopped ». Run it again and let it finish → « Slow sleep done ».

## Re-adoption after a FoxTray crash

- [ ] Start Ticker. Kill the **FoxTray** python process (not Ticker) in Task Manager. Ticker keeps running (log still growing).
- [ ] Relaunch `python main.py tray` → the menu shows `● Ticker` straight away; no process was killed.
- [ ] Ticker ▸ Stop works on the adopted process (« Ticker stopped », PID gone).
- [ ] Start Ticker, kill FoxTray, then kill Ticker too; relaunch the tray → `○ Ticker`, and its `services` entry is gone from state.json.

## Exit

- [ ] Start Ticker + Slow sleep, then **Exit** → balloon « 2 task(s) killed »; both PIDs are gone; `services` in state.json is `{}`; relaunching the tray shows `○ Ticker`.

## Observed issues
_None yet._
