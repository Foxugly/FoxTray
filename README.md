# FoxTray

Windows tray utility that starts and stops Django + Angular project pairs, one project at a
time (they share ports 8000 / 4200). Two clicks to switch project instead of hunting for
terminals.

- **Tray icon** with state colours:
  - green: running and healthy;
  - blue: starting;
  - orange: one component went down;
  - grey: nothing running.
- **Per-project menu:**
  - Start / Stop / Restart;
  - open the URL or copy it;
  - open the project root or the backend / frontend logs;
  - per-project tasks (e.g. `migrate`, `npm install`).
- **Scripts menu:** one-shot commands that are not tied to a project.
- **Reliability:**
  - process-tree kill, so no orphan `node` keeps port 4200;
  - waits on the health check before reporting a project as running;
  - optional auto-restart, capped at 3 restarts per 120 s;
  - single-instance lock.
- **Start at login** toggle (the packaged `FoxTray.exe` only).

## Install (development)

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

Dependencies are pinned to exact versions, so a rebuild of the exe is reproducible.
Dependabot proposes updates weekly.

## Usage

```powershell
.venv\Scripts\python.exe main.py tray          # tray icon (the normal way to use it)
.venv\Scripts\python.exe main.py validate      # check config.yaml: paths, venvs, script targets
.venv\Scripts\python.exe main.py list
.venv\Scripts\python.exe main.py start QuizOnline   # stops the active project first
.venv\Scripts\python.exe main.py status QuizOnline
.venv\Scripts\python.exe main.py stop QuizOnline
.venv\Scripts\python.exe main.py stop-all
```

`--config <path>` points to another config file. Logs go to `%APPDATA%\foxtray\logs\`.

## Configuration

`config.yaml` lives at the repo root, or next to `FoxTray.exe`. It is git-ignored and is
personal to each machine. Start from `config.example.yaml`.

| Key | Where | Meaning |
|---|---|---|
| `name`, `url` | project | menu label, and the URL opened or copied |
| `backend.path` / `venv` / `command` / `port` | project | Django side; `command` must start with `python` (run with the venv's interpreter) |
| `frontend.path` / `command` / `port` | project | Angular side (optional: backend-only projects are fine) |
| `tasks` | project | named commands run in the `backend` or `frontend` folder |
| `start_timeout` | project | seconds to wait for health (default 30) |
| `health_url` | project | URL polled for health (default: `url`) |
| `auto_restart` | project | relaunch after a crash that follows a healthy start |
| `path_root` | project | folder opened by « Open project root » (absolute) |
| `scripts` | top level | one-shot commands (`name`, `path`, `command`, optional `venv`) |
| `auto_start` | top level | project started when the tray launches |
| `log_retention` | top level | rotated logs kept per component (default 2) |

`%VAR%` / `${VAR}` environment variables are expanded in paths (`path`, `path_root`).

## Build `FoxTray.exe`

```powershell
.venv\Scripts\python.exe scripts/gen_icons.py
.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm foxtray.spec
```

The exe lands in `dist/`, which is git-ignored: it is never committed. Copy it with a
`config.yaml` next to it. Details: `docs/packaging.md`.

## Development

```powershell
.venv\Scripts\python.exe -m ruff check .
.venv\Scripts\python.exe -m pytest --cov=foxtray     # coverage gate: 80 %
```

CI (`.github/workflows/test.yml`) runs the same on `windows-latest` with Python 3.14.
The remaining manual checks (tray UI, balloons, real processes) are listed in
`docs/manual-tests/`. `NEXT.md` holds the backlog.
