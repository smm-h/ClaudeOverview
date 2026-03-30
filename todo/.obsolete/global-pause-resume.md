# Global Pause/Resume for Claude Code Instances

## Context

ClaudeTimeline extracts, indexes, and visualizes Claude Code conversation history. This feature adds the ability to globally pause all running Claude Code terminal instances -- saving their state including window positions, sizes, monitors, and session IDs -- and then globally resume them, reopening terminals exactly as they were, with the same geometry on the same monitors, resuming the same Claude Code sessions via `--resume`.

## The Problem

When multiple Claude Code instances are running across different terminal windows on different monitors, there is no way to:

1. Save their complete state (which sessions, which directories, which window positions/sizes/monitors)
2. Kill them all at once
3. Restore them all at once, exactly as they were

Use cases: freeing system resources, switching contexts, rebooting, suspending work overnight.

## Key Technical Findings

### Claude Code Session Discovery

- Claude Code writes `~/.claude-*/sessions/<pid>.json` for every running instance
- Each file contains: `{pid, sessionId, cwd, startedAt}`
- Profile directories: `~/.claude-personal/`, `~/.claude-work/`, `~/.claude/`, any `~/.claude-*`
- `claude --resume <session-id>` resumes a session by UUID or session name
- Sessions are scoped by working directory (encoded path under `projects/`)
- Multiple concurrent resumes of the same session are safe but interleave messages

### Window Management on GNOME Wayland

- Wayland forbids client-side window positioning by design
- `xdotool`/`wmctrl` do NOT work for native Wayland windows
- The `window-calls` GNOME Shell extension (supports GNOME 45-50) is the best practical solution:
  - DBus interface: `org.gnome.Shell.Extensions.Windows`
  - `List` method: returns all windows with `{pid, x, y, width, height, monitor, wm_class, workspace, ...}`
  - `MoveResize(window_id, x, y, w, h)`: positions and sizes a window
  - `Move(window_id, x, y)`, `Resize(window_id, w, h)` also available
- Monitor layout available natively via `org.gnome.Mutter.DisplayConfig.GetCurrentState` (no extension needed)
- `org.gnome.Shell.Eval` is blocked by default since GNOME 41 unless unsafe mode is enabled

### Ptyxis Terminal (Default Fedora Terminal)

- Can open windows with commands: `ptyxis -s --new-window -d /path -T "title" -x "command"`
- Standalone mode (`-s`) gives each window its own process (important for PID matching)
- Has DBus API via standard GApplication interfaces (`org.gnome.Ptyxis`)
- Can override app-id in standalone mode: `ptyxis -s --gapplication-app-id=custom.id`
- **No position/size CLI flags** (Wayland restriction)

### Other Compositors (Future Backends)

| Compositor | Window Listing | Window Positioning |
|------------|----------------|-------------------|
| Sway | `swaymsg` IPC, full window tree as JSON | `swaymsg '[app_id=X] move position 100 200'` |
| Hyprland | `hyprctl clients -j` | `hyprctl dispatch movewindowpixel exact X Y` |
| KDE/KWin | DBus scripting interface | `frameGeometry` is writable |
| X11 | `xdotool`/`wmctrl` work trivially | `xdotool`/`wmctrl` work trivially |

No compositor-agnostic solution exists.

### Existing Solutions (None Cover This Exact Use Case)

| Tool | What It Does | What It Misses |
|------|-------------|----------------|
| tmux-resurrect | Saves terminal multiplexer state | No window geometry |
| Zellij | Built-in session resurrection (auto-serialize to KDL) | No window geometry |
| AWSM (GNOME ext) | Saves window positions | No terminal session content |
| CRIU | Process-level checkpointing | Impractical for interactive terminals |

## Architecture

### Proposed Directory Structure

```
src/
  pause_resume/
    __init__.py
    registry.py       # Read/write pause state snapshots
    discovery.py      # Find running Claude instances via sessions/*.json
    state.py          # Data classes for pause state

    compositor/
      __init__.py
      base.py         # Abstract CompositorAdapter (get/set geometry, list monitors)
      gnome.py        # GNOME Wayland via window-calls extension + Mutter DisplayConfig
      # Future: x11.py, sway.py, hyprland.py

    terminal/
      __init__.py
      base.py         # Abstract TerminalAdapter (open window with command)
      ptyxis.py       # Ptyxis: ptyxis -s --new-window -d ... -x ...
      # Future: kitty.py, wezterm.py, gnome_terminal.py, alacritty.py

scripts/
  claude-launch       # Optional launcher wrapper (alias target)
  claude-pause        # Snapshot all instances + kill
  claude-resume       # Restore all instances from snapshot
```

### Layer 1: Discovery (Terminal-Agnostic, Compositor-Agnostic)

- Scan all `~/.claude-*/sessions/*.json` files
- Filter to PIDs that are still alive (check `/proc/<pid>/`)
- Extract: sessionId, cwd, account (which profile dir), startedAt
- Walk process tree upward from Claude PID to find parent terminal PID

### Layer 2: Compositor Adapter (Compositor-Specific)

Abstract interface:

- `list_windows() -> list[WindowInfo]` -- all windows with PID, geometry, monitor
- `get_window_geometry(window_id) -> Geometry` -- position, size, monitor for one window
- `set_window_geometry(window_id, geometry) -> None` -- move/resize a window
- `get_monitors() -> list[MonitorInfo]` -- monitor layout (positions, resolutions, scales)
- `find_window_by_pid(pid) -> WindowInfo | None` -- match PID to window

GNOME Wayland implementation:

- Uses `gdbus call` to invoke `org.gnome.Shell.Extensions.Windows.List` for window listing
- Uses `MoveResize` to position windows
- Uses `org.gnome.Mutter.DisplayConfig.GetCurrentState` for monitor layout
- Requires `window-calls` GNOME Shell extension

### Layer 3: Terminal Adapter (Terminal-Specific)

Abstract interface:

- `open_window(command, cwd, title) -> int` -- open terminal window, return PID
- `close_window(pid) -> None` -- close terminal window

Ptyxis implementation:

- `ptyxis -s --new-window -d <cwd> -T <title> -x "<command>"` to open
- Returns the forked process PID
- Close by sending SIGTERM

### Layer 4: State Persistence

Snapshot saved to `data/pause-state.json`. Format:

```json
{
  "paused_at": "2026-03-27T11:45:00+01:00",
  "monitor_layout": [
    {
      "index": 0,
      "x": 0,
      "y": 0,
      "width": 1920,
      "height": 1200,
      "scale": 1.0,
      "primary": true,
      "connector": "eDP-1"
    }
  ],
  "instances": [
    {
      "session_id": "5c6c2fdc-b4db-4df5-8d16-c08227f2ccb0",
      "cwd": "/home/m/Projects/ClaudeTimeline",
      "account": "~/.claude-personal",
      "terminal": "ptyxis",
      "geometry": {
        "x": 100,
        "y": 50,
        "width": 1200,
        "height": 800,
        "monitor": 0
      },
      "started_at": 1774606185374
    }
  ]
}
```

### Layer 5: Orchestration

**Pause flow:**

1. Discover all running Claude instances from `sessions/*.json`
2. For each instance, walk process tree to find terminal window PID
3. Query compositor for window geometry of each terminal
4. Save complete state to `data/pause-state.json`
5. SIGTERM Claude processes, let terminals close naturally
6. Verify all processes are dead

**Resume flow:**

1. Read `data/pause-state.json`
2. Optionally compare current monitor layout to saved layout (warn if different)
3. For each saved instance, use terminal adapter to open window:
   `ptyxis -s --new-window -d <cwd> -T <session-name> -x "claude --resume <sessionId>"`
4. Poll compositor's window list until new window appears (match by PID)
5. Use compositor adapter to `MoveResize` to saved geometry
6. Delete or archive the pause state file

**Launch wrapper (optional):**

- Passes all args through to `claude`
- Tags the terminal window for easier identification (e.g., via custom app-id in Ptyxis standalone mode)
- Could record additional metadata not available from `sessions/*.json`

## Solutions / Approaches

### Approach A: Full Implementation (Recommended)

All three scripts, full abstraction layers, GNOME `window-calls` extension dependency.

| Pros | Cons |
|------|------|
| Exact window position/size/monitor restoration | Requires `window-calls` GNOME Shell extension |
| Clean abstractions for future terminal/compositor backends | Window positioning has a race condition (~100-500ms delay waiting for window to appear) |
| Leverages Claude Code's existing session registry | Extension may break across GNOME major versions |
| | More code to maintain |

### Approach B: Minimal (No Window Geometry)

Only pause/resume scripts, no compositor layer. Opens terminals but does not position them.

| Pros | Cons |
|------|------|
| No GNOME extension dependency | User must manually rearrange windows after resume |
| Simpler, fewer moving parts | Loses the "exactly as they were" property |
| Still gets the core value: save sessions, kill all, resume all | |

### Approach C: tmux-Based

Run all Claude instances inside tmux sessions. Pause = detach all. Resume = reattach all.

| Pros | Cons |
|------|------|
| No compositor interaction needed | Requires changing the user's workflow to always use tmux |
| tmux handles session persistence natively | Still does not solve window geometry |
| Very reliable | Adds tmux as a dependency/requirement |
| | Nesting complexity if user already uses tmux |

### Approach D: Custom GNOME Shell Extension

Write a minimal GNOME Shell extension instead of depending on `window-calls`.

| Pros | Cons |
|------|------|
| No third-party extension dependency | Must be maintained across GNOME versions |
| Can expose exactly the methods needed | More development effort |
| Full control over the API | GNOME extension review process if distributed via extensions.gnome.org |
| | Reinvents what `window-calls` already does |

## Files/Directories That Would Change

| Path | Change |
|------|--------|
| `src/pause_resume/` | New package: discovery, registry, state, compositor adapters, terminal adapters |
| `scripts/claude-pause` | New script: orchestrates pause flow |
| `scripts/claude-resume` | New script: orchestrates resume flow |
| `scripts/claude-launch` | New script: optional launcher wrapper |
| `data/pause-state.json` | New data file: saved pause snapshot (gitignored) |
| `pyproject.toml` | May need new dependencies (e.g., `dbus-python` or just use `subprocess` + `gdbus`) |
| `.gitignore` | Add `data/pause-state.json` |
| `CLAUDE.md` | Document new scripts and usage |

## Relative Effort

| Component | Effort | Notes |
|-----------|--------|-------|
| Discovery (read sessions/*.json) | Low | Simple file reading + PID validation |
| State persistence (JSON read/write) | Low | Data classes + JSON serialization |
| Terminal adapter base + Ptyxis impl | Low-Medium | Subprocess calls to ptyxis CLI |
| Compositor adapter base + GNOME impl | Medium | DBus calls via gdbus subprocess, JSON parsing, PID-to-window matching |
| Pause orchestrator script | Medium | Combines discovery + compositor + state + process killing |
| Resume orchestrator script | Medium-High | Combines state + terminal + compositor, needs polling/retry for window appearance |
| Launch wrapper script | Low | Thin wrapper passing args through |
| Process tree walking (PID to terminal PID) | Low-Medium | Read `/proc/<pid>/stat` chain |
| Monitor layout comparison on resume | Low | Compare saved vs current monitor layout |
| Error handling + edge cases | Medium | Dead PIDs, missing extension, changed monitor layout, already-paused state |
| **Total** | **Medium** | Estimated 600-900 lines of Python across all modules |

## Edge Cases to Handle

- **Stale session files**: Claude process died but `sessions/<pid>.json` still exists -- filter by checking `/proc/<pid>/`
- **Monitor layout changed**: Between pause and resume -- warn user, attempt best-effort positioning or skip geometry
- **Extension not installed**: `window-calls` missing -- detect via DBus introspection, error with install instructions
- **Multiple Claude instances in one window**: Ptyxis does not support this with `-x`, should be one Claude per window
- **Pause state already exists**: When pausing again -- warn or overwrite
- **Partially resumed state**: Some sessions manually resumed before running resume script -- skip already-active session IDs
- **Terminal adapter mismatch**: Saved terminal type not available on current system -- error with message

## Prerequisites

- Install `window-calls` GNOME Shell extension: via `gnome-extensions install` or from https://extensions.gnome.org/extension/4724/window-calls/
- Ensure Ptyxis is available (default on Fedora 41+)
