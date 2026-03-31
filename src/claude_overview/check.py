"""Health diagnostics for ``claude-overview check``.

Runs a series of environment checks and prints results to stdout.
Each check prints [OK], [WARN], or [FAIL] with a description.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def _check_sessions_dir() -> tuple[str, str]:
    """Check whether ~/.betterclaude/sessions/ exists."""
    sessions_dir = Path.home() / ".betterclaude" / "sessions"
    if sessions_dir.is_dir():
        count = len(list(sessions_dir.glob("*.json")))
        return "OK", f"~/.betterclaude/sessions/ exists ({count} files)"
    return "WARN", "~/.betterclaude/sessions/ does not exist (run 'claude-overview' to create)"


def _check_binary(name: str) -> tuple[str, str]:
    """Check whether a binary is in PATH."""
    path = shutil.which(name)
    if path:
        return "OK", f"{name}: {path}"
    return "WARN", f"{name} not found in PATH"


def _check_window_calls_extension() -> tuple[str, str]:
    """Check whether the window-calls GNOME Shell extension is enabled."""
    try:
        result = subprocess.run(
            ["gnome-extensions", "list", "--enabled"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if "window-calls@domandoman.xyz" in result.stdout:
            return "OK", "window-calls extension enabled"
        return "WARN", "window-calls extension not found (focus/geometry features disabled)"
    except FileNotFoundError:
        return "WARN", "gnome-extensions not in PATH (cannot check window-calls)"
    except Exception as exc:
        return "WARN", f"window-calls check failed: {exc}"


def _check_mutter_display_config() -> tuple[str, str]:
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
        return "OK", f"Mutter DisplayConfig: {monitor_count} monitor(s)"
    except Exception as exc:
        return "WARN", f"Mutter DisplayConfig not reachable: {exc}"


def _check_stale_sessions() -> tuple[str, str]:
    """Count sessions with stored status ACTIVE but dead PIDs.

    Uses the same fallback logic as discovery: if the stored PID is a
    dead terminal launcher, check Claude's own PID files by session ID.
    """
    from claude_overview.state.store import read_all_states
    from claude_overview.state.schema import StoredStatus
    from claude_overview.state.discovery import _scan_claude_pid_files
    from claude_overview.process.tree import is_pid_alive, is_claude_process

    # Build session-id -> claude PID lookup from Claude's PID files.
    claude_pid_by_session: dict[str, int] = {
        e["session_id"]: e["pid"]
        for e in _scan_claude_pid_files()
        if e["session_id"]
    }

    states = read_all_states()
    stale = 0
    for state in states:
        if state.status == StoredStatus.ACTIVE:
            pid = state.pid
            if pid is not None and is_pid_alive(pid) and is_claude_process(pid):
                continue
            # Fallback: check Claude's PID files for the real PID.
            real_pid = claude_pid_by_session.get(state.id)
            if real_pid is not None:
                continue
            stale += 1

    if stale:
        return "WARN", f"{stale} stale session(s)"
    return "OK", "0 stale session(s)"


def _check_orphaned_pid_files() -> tuple[str, str]:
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
        return "WARN", f"{orphaned} orphaned Claude PID file(s)"
    return "OK", "0 orphaned Claude PID file(s)"


def run_check() -> None:
    """Run all health checks and print diagnostics."""
    print("\nclaude-overview health check\n")

    checks = [
        _check_sessions_dir(),
        _check_binary("claude"),
        _check_binary("ptyxis"),
        _check_window_calls_extension(),
        _check_mutter_display_config(),
        _check_stale_sessions(),
        _check_orphaned_pid_files(),
    ]

    for level, message in checks:
        tag = f"[{level}]"
        # Pad tag to 6 chars for alignment: [OK]   [WARN] [FAIL]
        print(f"{tag:<6} {message}")

    print()
