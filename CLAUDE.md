# ClaudeOverview

Desktop session manager for Claude Code with dual GTK4/Textual interfaces.

## Architecture

| Module | Purpose |
|--------|---------|
| `state/` | Session schema (`schema.py`), atomic JSON CRUD (`store.py`), and two-phase discovery (`discovery.py`) |
| `gui/` | GTK4 + libadwaita application: main window (`app.py`), detail panel, transcript panel, dialogs, actions, common helpers |
| `widgets/` | Textual TUI widgets: `SessionTable`, `SearchBar`, `DetailOverlay`, `TranscriptOverlay`, `ConfirmModal`, `NewSessionPrompt`, `Welcome` |
| `compositor/` | Abstract `CompositorAdapter` base + GNOME implementation (`gnome.py`) using D-Bus window-calls extension |
| `terminal/` | Abstract `TerminalAdapter` base + Ptyxis implementation (`ptyxis.py`) for launching sessions in terminal emulators |
| `process/` | Linux `/proc`-based process inspection (`tree.py`): PID liveness, Claude process identification, process tree walking -- no psutil dependency |
| `transcript/` | JSONL transcript reader (`reader.py`) + formatter (`formatter.py`); parses Claude session transcripts from `~/.claude*/projects/` |

Top-level modules:
- `app.py` -- CLI entry point with lazy imports
- `tui.py` -- Textual `App` subclass composing TUI widgets
- `launch.py` -- Non-interactive session launcher
- `check.py` -- Health diagnostics

## Key patterns and conventions

### Dual UI sharing the same backend

GTK4 (default, `claude-overview gui`) and Textual TUI (`claude-overview tui`) both consume the same `state/` and `process/` modules. `app.py` uses lazy imports so non-interactive commands (`launch`, `check`) never pull in GTK or Textual.

### Session state model

**StoredStatus** (persisted in JSON):
- `ACTIVE` ("active") -- session was launched and has not been explicitly ended or paused
- `PAUSED` ("paused") -- user paused the session (geometry captured)
- `ENDED` ("ended") -- session terminated

**EffectiveStatus** (computed at read time, never stored):

| StoredStatus | PID check | EffectiveStatus |
|---|---|---|
| ACTIVE | PID alive and is a Claude process | `RUNNING` |
| ACTIVE | PID dead or not Claude (checked via Claude PID files fallback too) | `STALE` |
| PAUSED | (not checked) | `PAUSED` |
| ENDED | (not checked) | `ENDED` |
| (no state file) | PID alive from Claude PID files | `UNMANAGED` |

Derivation lives in `_derive_effective_status()` in `discovery.py`. The stored PID may be a short-lived terminal launcher (e.g., ptyxis), so there is a fallback that looks up the real Claude PID from Claude's own `~/.claude*/sessions/<pid>.json` files.

Unknown stored status values fall back to `ENDED` (safest terminal state) with a warning.

### Two-phase discovery

1. **Fast managed scan** (`discover_managed_sessions`): reads `~/.betterclaude/sessions/*.json`, derives effective status, returns rows + sets of known session IDs and PIDs. GUI refreshes every 5 seconds.
2. **Periodic unmanaged merge** (`discover_unmanaged_sessions`): re-scans Claude PID files, filters out already-managed entries by session ID and PID, returns unmanaged rows. GUI runs this every 30 seconds.

Rows are sorted by status priority (RUNNING > UNMANAGED > STALE > PAUSED > ENDED), then by `created_at` descending.

### Atomic state writes

All writes go through `store.py:_atomic_write()`: `tempfile.mkstemp()` in the same directory, `os.write` + `os.fsync`, then `os.rename`. Same-directory rename is atomic on POSIX.

### Pause/resume geometry capture

Uses the GNOME compositor adapter (D-Bus `window-calls` extension) to read/set window position and size. `PauseResumeInfo` stores geometry + monitor connector + scale for accurate restore.

### Serialization

Session JSON uses `orjson` for read/write. Transcript parsing uses `msgspec.Struct` for partial/fast JSONL line parsing.

## Tech constraints

- Python 3.12+
- `uv` for project management (not pip); build backend is `uv_build`
- Compositor adapter: GNOME only currently (`gnome.py` via D-Bus)
- Terminal adapter: Ptyxis only currently (`ptyxis.py`)
- Process inspection: Linux-only (reads `/proc` directly)
- Dependencies: `textual`, `orjson`, `msgspec`, `dasbus`, `pygobject`, `darkdetect`

## Entry points

Single CLI command `claude-overview` dispatched by `app.py:main()`:

| Subcommand | Handler | Description |
|---|---|---|
| (none) / `gui` | `gui.app.run_gui()` | Launch GTK4/libadwaita GUI (default) |
| `tui` | `tui.OverviewApp().run()` | Launch Textual TUI |
| `launch` | `launch.run_launch()` | Launch a new Claude session non-interactively |
| `check` | `check.run_check()` | Run health diagnostics |
| `help` | prints usage | Show help text |

## State locations

- **Managed session state**: `~/.betterclaude/sessions/<uuid>.json` -- one file per session, schema version 1
- **Claude PID files**: `~/.claude/sessions/*.json` and `~/.claude-*/sessions/*.json` -- written by Claude CLI, contain `{pid, sessionId, cwd, startedAt}`
- **Transcripts**: `~/.claude/projects/` and `~/.claude-*/projects/` -- JSONL files named by session ID
