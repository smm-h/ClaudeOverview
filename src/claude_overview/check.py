"""Health diagnostics for ``claude-overview check``.

Runs a series of environment checks and prints results to stdout.
Each check prints [OK], [WARN], or [FAIL] with a description.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def _check_sessions_dir() -> tuple[str, str, str]:
    """Check whether ~/.betterclaude/sessions/ exists."""
    sessions_dir = Path.home() / ".betterclaude" / "sessions"
    if sessions_dir.is_dir():
        count = len(list(sessions_dir.glob("*.json")))
        noun = "session" if count == 1 else "sessions"
        return "OK", "Session store", f"{count} saved {noun}"
    return "WARN", "Session store", "Directory missing -- will be created on first session"


def _check_binary(name: str, description: str) -> tuple[str, str, str]:
    """Check whether a binary is in PATH."""
    path = shutil.which(name)
    if path:
        return "OK", description, f"Found at {path}"
    return "WARN", description, "Not found in PATH"


def _check_compositor_extension() -> tuple[str, str, str]:
    """Check whether the claude-overview GNOME Shell extension is enabled."""
    try:
        result = subprocess.run(
            ["gnome-extensions", "list", "--enabled"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if "claude-overview@smmh.dev" in result.stdout:
            return "OK", "Window management", "claude-overview extension enabled"
        return (
            "WARN",
            "Window management",
            "claude-overview extension not enabled -- install from "
            "https://github.com/smm-h/claude-overview-gnome-extension",
        )
    except FileNotFoundError:
        return "WARN", "Window management", "Cannot verify -- gnome-extensions command not available"
    except Exception:
        return "WARN", "Window management", "Cannot verify -- check failed"


def _check_mutter_display_config() -> tuple[str, str, str]:
    """Check whether Mutter DisplayConfig is reachable via DBus."""
    try:
        from dasbus.connection import SessionMessageBus
        from dasbus.error import DBusError

        bus = SessionMessageBus()
        proxy = bus.get_proxy(
            "org.gnome.Mutter.DisplayConfig",
            "/org/gnome/Mutter/DisplayConfig",
        )
        result = proxy.GetCurrentState()
        # result[2] is logical_monitors array
        monitor_count = len(result[2]) if len(result) > 2 else 0
        noun = "monitor" if monitor_count == 1 else "monitors"
        return "OK", "Display layout", f"{monitor_count} {noun} detected"
    except Exception:
        return "WARN", "Display layout", "Could not query display configuration"


def _check_stale_sessions() -> tuple[str, str, str]:
    """Count sessions with stored status ACTIVE but dead PIDs.

    Uses the process-first model: scans /proc once for all Claude processes,
    then checks set membership. Falls back to targeted PID file lookups for
    terminal-launcher PID mismatches.
    """
    from claude_overview.state.store import read_all_states
    from claude_overview.state.schema import StoredStatus
    from claude_overview.state.discovery import _lookup_claude_pid_file
    from claude_overview.process.tree import find_claude_processes

    running_pids = {pid for pid, _cwd in find_claude_processes()}

    states = read_all_states()
    stale = 0
    for state in states:
        if state.status == StoredStatus.ACTIVE:
            pid = state.pid
            if pid is not None and pid in running_pids:
                continue
            # Fallback: stored PID may be a dead terminal launcher.
            # Check if any running Claude PID has a PID file matching
            # this session ID.
            found = False
            for rpid in running_pids:
                entry = _lookup_claude_pid_file(rpid)
                if entry and entry["session_id"] == state.id:
                    found = True
                    break
            if found:
                continue
            stale += 1

    if stale:
        noun = "session" if stale == 1 else "sessions"
        return "WARN", "Session health", f"{stale} {noun} marked active but no longer running"
    return "OK", "Session health", "All active sessions are running"


def _check_orphaned_pid_files() -> tuple[str, str, str]:
    """Count Claude PID files whose PIDs are no longer alive."""
    import orjson
    from claude_overview.process.tree import is_pid_alive

    home = Path.home()
    orphaned = 0

    candidate_dirs: list[Path] = []
    claude_base = home / ".claude"
    if claude_base.is_dir():
        candidate_dirs.append(claude_base)
    for d in home.glob(".claude-*"):
        if d.is_dir():
            candidate_dirs.append(d)

    for profile_dir in candidate_dirs:
        sessions_dir = profile_dir / "sessions"
        if not sessions_dir.is_dir():
            continue
        for pid_file in sessions_dir.glob("*.json"):
            try:
                raw = pid_file.read_bytes()
                data = orjson.loads(raw)
                pid = data.get("pid")
                if isinstance(pid, int) and not is_pid_alive(pid):
                    orphaned += 1
            except Exception:
                continue

    if orphaned:
        if orphaned == 1:
            return "WARN", "Claude PID files", "1 leftover file from a previous session"
        return "WARN", "Claude PID files", f"{orphaned} leftover files from previous sessions"
    return "OK", "Claude PID files", "No leftover files"


def run_check() -> None:
    """Run all health checks and print diagnostics."""
    print("\nclaude-overview health check\n")

    checks = [
        _check_sessions_dir(),
        _check_binary("claude", "Claude CLI"),
        _check_binary("ptyxis", "Terminal emulator"),
        _check_compositor_extension(),
        _check_mutter_display_config(),
        _check_stale_sessions(),
        _check_orphaned_pid_files(),
    ]

    for level, title, subtitle in checks:
        tag = f"[{level}]"
        # Pad tag to 6 chars for alignment: [OK]   [WARN] [FAIL]
        print(f"{tag:<6} {title}: {subtitle}")

    print()
