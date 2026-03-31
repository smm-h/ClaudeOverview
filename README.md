# Claude Overview

A desktop session manager for [Claude Code](https://docs.anthropic.com/en/docs/claude-code). Track, launch, pause, resume, and inspect Claude Code sessions from a unified interface.

## Features

- **Session discovery** -- automatically finds both managed sessions (launched through Claude Overview) and unmanaged sessions (started independently)
- **Real-time status** -- monitors session processes and updates status live
- **Pause and resume** -- pause sessions and restore them with their original window geometry
- **Transcript viewer** -- browse session transcripts with full-text search, expand/collapse messages, and role-based styling
- **Session launcher** -- start new sessions with git auto-detection, custom profiles, system prompts, and Linear/PR linking
- **Dual UI** -- choose between a GTK4/libadwaita GUI or a Textual-based TUI

## Requirements

- Python 3.12+
- GNOME desktop environment (Wayland)
- [Ptyxis](https://gitlab.gnome.org/chergert/ptyxis) terminal emulator
- [window-calls](https://extensions.gnome.org/extension/4724/window-calls/) GNOME Shell extension (for focus and geometry features)
- GTK4 and libadwaita (system packages)
- Claude Code CLI (`claude`) installed and in PATH

Run `claude-overview check` to verify your environment.

## Installation

```bash
git clone <repo-url>
cd ClaudeOverview
uv sync
```

Then run with either:

```bash
claude-overview        # uses the installed entry point
uv run claude-overview # runs directly via uv
```

## Usage

```
claude-overview              Interactive GUI (default)
claude-overview gui          Interactive GUI (explicit)
claude-overview tui          Interactive TUI
claude-overview launch       Launch a new session (non-interactive)
claude-overview check        Health diagnostics
claude-overview help         Show help
```

### `launch` subcommand

Launches a new Claude Code session in a Ptyxis terminal window and prints the session UUID.

| Flag | Description |
|------|-------------|
| `--cwd PATH` | Working directory for Claude (required) |
| `--branch NAME` | Git branch (auto-detected if omitted) |
| `--repo NAME` | Repo name (auto-detected if omitted) |
| `--name NAME` | Display name for the session |
| `--profile DIR` | Claude profile directory |
| `--flags FLAGS` | Additional Claude CLI flags (space-separated) |
| `--system-prompt-file PATH` | Path to a system-prompt file |
| `--linear ID` | Linear issue ID |
| `--linear-url URL` | Linear issue URL |
| `--pr-url URL` | PR URL |
| `--env KEY=VALUE` | Extra environment variables (repeatable) |
| `--session-id UUID` | Specific UUID (generated if omitted) |
| `--launcher NAME` | What launched this (default: `claude-overview`) |
| `--launcher-version VER` | Launcher version string |

### `check` subcommand

Runs health diagnostics and prints `[OK]`, `[WARN]`, or `[FAIL]` for each check:

- Sessions directory exists
- `claude` and `ptyxis` binaries in PATH
- window-calls GNOME Shell extension enabled
- Mutter DisplayConfig reachable via D-Bus
- Stale sessions (marked active but with dead PIDs)
- Orphaned Claude PID files

## Project structure

```
src/claude_overview/
    app.py              CLI entry point and subcommand routing
    check.py            Health diagnostics
    launch.py           Non-interactive session launcher
    tui.py              Textual-based terminal UI
    gui/                GTK4 + libadwaita graphical interface
    widgets/            Textual TUI widgets (session table, detail overlay, etc.)
    state/              Session state schema, persistence, and discovery
    process/            Process tree inspection and PID utilities
    compositor/         GNOME/Mutter compositor integration via D-Bus
    terminal/           Terminal emulator abstraction (Ptyxis adapter)
    transcript/         Claude transcript reading and formatting
```

## Dependencies

| Package | Version | Purpose |
|---------|---------|---------|
| [textual](https://github.com/Textualize/textual) | >= 0.89 | TUI framework |
| [orjson](https://github.com/ijl/orjson) | >= 3.9 | Fast JSON parsing for session state and transcripts |
| [msgspec](https://github.com/jcrist/msgspec) | >= 0.18 | Typed struct definitions for session schema |
| [dasbus](https://github.com/dasbus-project/dasbus) | >= 1.7 | D-Bus client for Mutter and GNOME Shell integration |
| [PyGObject](https://pygobject.gnome.org/) | >= 3.56.2 | GTK4 and libadwaita bindings |
| [darkdetect](https://github.com/albertosottile/darkdetect) | >= 0.8.0 | OS dark/light theme detection |
