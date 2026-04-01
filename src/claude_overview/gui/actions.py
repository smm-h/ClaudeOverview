"""Pure action functions for session management (pause, resume, focus, delete, adopt, launch).

These functions encapsulate the business logic ported from tui.py but are
framework-agnostic: they run synchronously in the calling thread (expected
to be a background thread) and report results via an ``on_done`` callback.

The caller is responsible for thread safety (e.g., using GLib.idle_add to
relay results to the GTK main thread).
"""

from __future__ import annotations

import logging
import os
import signal
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from claude_overview.compositor.gnome import GnomeCompositor
from claude_overview.process.tree import (
    find_terminal_ancestor,
    is_claude_process,
    is_pid_alive,
)
from claude_overview.state.discovery import discover_managed_sessions
from claude_overview.state.schema import (
    ClaudeInfo,
    EffectiveStatus,
    LauncherInfo,
    ProjectInfo,
    SessionState,
    StoredStatus,
    WindowGeometry,
)
from claude_overview.state.store import delete_state, ensure_sessions_dir, write_state

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Pause
# ---------------------------------------------------------------------------


def pause_sessions(session_ids: set[str], on_done: Callable[[str], None]) -> None:
    """Pause sessions. Runs in the calling thread (expected: background).

    Captures window geometry (when the compositor is available), writes a
    PAUSED state, then kills the process.  Calls *on_done(message)* when
    finished.
    """
    compositor = GnomeCompositor()
    has_compositor = compositor.is_available()

    paused = 0
    skipped = 0

    rows, _, _ = discover_managed_sessions()

    for sid in session_ids:
        row = next((r for r in rows if r["id"] == sid), None)
        if row is None or row["status"] != EffectiveStatus.RUNNING:
            skipped += 1
            continue

        state = row.get("state")
        if state is None:
            skipped += 1
            continue

        # Use the effective PID from the row dict -- it may differ from
        # state.pid when the stored PID was a dead terminal launcher.
        pid = row.get("pid")
        if pid is None:
            skipped += 1
            continue

        # Capture geometry and window ID if compositor is available.
        geometry = None
        geometry_scale = None
        comp_window_id = None  # compositor stable sequence ID

        if has_compositor:
            windows = compositor.list_windows()

            # Try stored window_id first, then PID-based tree walk.
            win = None
            if state.window_id is not None:
                win = next((w for w in windows if w["id"] == state.window_id), None)
            if win is None:
                window_pids = {w["pid"] for w in windows}
                ancestor_pid = find_terminal_ancestor(pid, window_pids)
                if ancestor_pid is not None:
                    win = next((w for w in windows if w["pid"] == ancestor_pid), None)

            if win:
                comp_window_id = win["id"]
                monitor = compositor.infer_monitor(
                    win["x"], win["y"], win["width"], win["height"],
                )
                geometry = WindowGeometry(
                    x=win["x"],
                    y=win["y"],
                    width=win["width"],
                    height=win["height"],
                    monitor_connector=monitor["connector"] if monitor else "unknown",
                )
                geometry_scale = monitor["scale"] if monitor else 1.0

        # Two-phase state write: keep PID until kill succeeds so we
        # can retry if kill fails.
        now = datetime.now(timezone.utc).isoformat()
        state.status = StoredStatus.PAUSED
        state.pause_resume.paused_at = now
        state.pause_resume.terminal = "ptyxis"
        if geometry:
            state.pause_resume.geometry = geometry
            state.pause_resume.geometry_scale = geometry_scale
        # Phase 1: write PAUSED state but preserve PID.
        write_state(state)

        # Phase 2: close the window via compositor first, then fall back
        # to SIGTERM/SIGKILL if that doesn't kill the process.
        process_dead = False

        if has_compositor and comp_window_id is not None:
            try:
                compositor.close_window(comp_window_id)
                # Wait up to 3s for the process to die from the window close.
                for _ in range(30):  # 3 seconds in 100ms steps
                    time.sleep(0.1)
                    if not is_pid_alive(pid):
                        process_dead = True
                        break
            except Exception as exc:
                log.debug("Compositor close_window failed for %d: %s", comp_window_id, exc)

        # Fall back to SIGTERM/SIGKILL if compositor close didn't kill it.
        if not process_dead and is_pid_alive(pid):
            try:
                os.kill(pid, signal.SIGTERM)
                for _ in range(30):  # 3 seconds in 100ms steps
                    time.sleep(0.1)
                    if not is_pid_alive(pid):
                        break
                else:
                    # Guard: PID may have been reused after SIGTERM killed it.
                    if is_claude_process(pid):
                        os.kill(pid, signal.SIGKILL)
                    else:
                        log.warning(
                            "PID %d is no longer a claude process; skipping SIGKILL", pid,
                        )
            except ProcessLookupError:
                pass  # Already dead

        # Phase 3: PID is gone, clear it and window_id from state.
        state.pid = None
        state.window_id = None
        write_state(state)

        paused += 1

    msg_parts = [f"Paused {paused} session(s)."]
    if skipped:
        msg_parts.append(f"Skipped {skipped} (not running).")
    if not has_compositor and paused > 0:
        msg_parts.append("(geometry not saved -- claude-overview extension missing)")

    on_done(" ".join(msg_parts))


# ---------------------------------------------------------------------------
# Resume
# ---------------------------------------------------------------------------


def resume_sessions(session_ids: set[str], on_done: Callable[[str], None]) -> None:
    """Resume sessions. Runs in the calling thread (expected: background).

    Re-opens terminal windows at saved positions and marks sessions ACTIVE.
    Calls *on_done(message)* when finished.
    """
    from claude_overview.terminal.ptyxis import PtyxisAdapter

    compositor = GnomeCompositor()
    has_compositor = compositor.is_available()
    terminal = PtyxisAdapter()

    resumed = 0
    skipped = 0

    rows, _, _ = discover_managed_sessions()

    for sid in session_ids:
        row = next((r for r in rows if r["id"] == sid), None)
        if row is None:
            skipped += 1
            continue

        # Skip running sessions -- nothing to resume.
        if row["status"] == EffectiveStatus.RUNNING:
            skipped += 1
            continue

        state = row.get("state")
        if state is None:
            skipped += 1
            continue

        # Validate cwd exists on disk.
        cwd = Path(state.project.cwd)
        if not cwd.is_dir():
            log.warning("Skipped %s: directory does not exist: %s", sid[:8], state.project.cwd)
            skipped += 1
            continue

        # Build claude command: --resume instead of --session-id.
        claude_cmd = ["claude", "--dangerously-skip-permissions", "--resume", state.id]
        if state.claude.cli_flags:
            claude_cmd.extend(state.claude.cli_flags)
        if state.claude.system_prompt_file:
            spf = Path(state.claude.system_prompt_file)
            if spf.is_file():
                claude_cmd.extend(["--append-system-prompt-file", str(spf)])

        # Inject CLAUDE_CONFIG_DIR and GH_TOKEN when resuming with a
        # non-default profile (mirrors launch.py's launch_session logic).
        env: dict[str, str] | None = None
        default_config_dir = str(Path.home() / ".claude")
        if state.claude.profile and state.claude.profile != default_config_dir:
            env = dict(os.environ)
            env["CLAUDE_CONFIG_DIR"] = state.claude.profile
            # Resolve GH_TOKEN from the profile's gh_user setting.
            from claude_overview.state.profile import find_profile_by_config_dir, resolve_gh_token
            profile = find_profile_by_config_dir(state.claude.profile)
            if profile:
                token = resolve_gh_token(profile)
                if token:
                    env["GH_TOKEN"] = token

        # Generate a fresh process ID for this resumed invocation.
        # Each process run gets its own ID (distinct from the session ID).
        process_id = str(uuid.uuid4())
        if env is None:
            env = dict(os.environ)
        env["CLAUDE_PROCESS_ID"] = process_id
        state.tags["process_id"] = process_id

        # Launch terminal.
        name = state.claude.name or sid[:8]
        pid = terminal.launch(
            session_id=state.id,
            name=name,
            cwd=cwd,
            claude_command=claude_cmd,
            env=env,
        )

        # Update state file with new PID and active status.
        state.status = StoredStatus.ACTIVE
        state.pid = pid
        state.pause_resume.paused_at = None
        write_state(state)

        # Restore geometry if saved and compositor available.
        if has_compositor and state.pause_resume.geometry:
            _restore_geometry(compositor, state, pid, sid)

        resumed += 1

    msg_parts = [f"Resumed {resumed} session(s)."]
    if skipped:
        msg_parts.append(f"Skipped {skipped}.")

    on_done(" ".join(msg_parts))


def _restore_geometry(
    compositor: GnomeCompositor,
    state: SessionState,
    pid: int,
    sid: str,
) -> None:
    """Poll for the new terminal window and restore saved geometry.

    Separated out to keep resume_sessions readable.
    """
    geo = state.pause_resume.geometry
    if geo is None:
        return
    saved_scale = state.pause_resume.geometry_scale or 1.0

    # Poll for the new window (it takes a moment to appear).
    window_id = None
    for _ in range(25):  # 5 seconds in 200ms steps
        time.sleep(0.2)
        windows = compositor.list_windows()
        for w in windows:
            if w["pid"] == pid:
                window_id = w["id"]
                break
        if window_id is not None:
            break

    if window_id is None:
        return

    target_x, target_y = geo.x, geo.y
    target_w, target_h = geo.width, geo.height

    monitors = compositor.get_monitors()
    # Find monitor by saved connector.
    target_monitor = None
    for m in monitors:
        if m["connector"] == geo.monitor_connector:
            target_monitor = m
            break
    if target_monitor is None and monitors:
        # Connector gone; use primary or first as fallback.
        target_monitor = next(
            (m for m in monitors if m.get("primary")), monitors[0],
        )

    if target_monitor:
        current_scale = target_monitor["scale"]
        if abs(saved_scale - current_scale) > 0.01:
            # Scale changed -- convert coordinates.
            ratio = saved_scale / current_scale
            target_x = int(target_x * ratio)
            target_y = int(target_y * ratio)
            target_w = int(target_w * ratio)
            target_h = int(target_h * ratio)

        # Clamp to monitor bounds.
        mon_x = int(target_monitor["x"])
        mon_y = int(target_monitor["y"])
        mon_w = int(target_monitor["width"])
        mon_h = int(target_monitor["height"])
        target_w = min(target_w, mon_w)
        target_h = min(target_h, mon_h)
        target_x = max(mon_x, min(target_x, mon_x + mon_w - target_w))
        target_y = max(mon_y, min(target_y, mon_y + mon_h - target_h))

    try:
        compositor.move_resize(window_id, target_x, target_y, target_w, target_h)
    except Exception as exc:
        log.warning("Failed to restore geometry for %s: %s", sid[:8], exc)


# ---------------------------------------------------------------------------
# Focus
# ---------------------------------------------------------------------------


def focus_session(session_id: str, pid: int, on_done: Callable[[str], None]) -> None:
    """Focus the terminal window for a session.

    Walks the process tree to find the terminal ancestor window, then
    activates it via the compositor.  Calls *on_done(message)* when finished.
    """
    compositor = GnomeCompositor()
    if not compositor.is_available():
        on_done("Focus: compositor not available.")
        return

    windows = compositor.list_windows()
    window_pids = {w["pid"] for w in windows}
    ancestor = find_terminal_ancestor(pid, window_pids)
    if ancestor is None:
        on_done(f"Focus: window not found for {session_id[:8]}.")
        return

    win = next((w for w in windows if w["pid"] == ancestor), None)
    if win:
        try:
            compositor.activate(win["id"])
        except Exception as exc:
            log.warning("Failed to activate window for %s: %s", session_id[:8], exc)
            on_done(f"Focus: failed to activate window for {session_id[:8]}.")
            return
        on_done(f"Focused {session_id[:8]}.")
    else:
        on_done(f"Focus: window not found for {session_id[:8]}.")


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


def delete_sessions(session_ids: set[str], on_done: Callable[[str], None]) -> None:
    """Delete sessions (kill if running, remove state files).

    Calls *on_done(message)* when finished.
    """
    rows, _, _ = discover_managed_sessions()
    deleted = 0

    for sid in session_ids:
        row = next((r for r in rows if r["id"] == sid), None)

        # Kill the process if it's running.
        pid = row.get("pid") if row else None
        if pid is not None and is_pid_alive(pid):
            try:
                os.kill(pid, signal.SIGTERM)
                for _ in range(30):  # 3 seconds in 100ms steps
                    time.sleep(0.1)
                    if not is_pid_alive(pid):
                        break
                else:
                    # Guard: PID may have been reused after SIGTERM killed it.
                    if is_claude_process(pid):
                        os.kill(pid, signal.SIGKILL)
                    else:
                        log.warning(
                            "PID %d is no longer a claude process; skipping SIGKILL",
                            pid,
                        )
            except ProcessLookupError:
                pass

        # Remove state file.
        delete_state(sid)
        deleted += 1

    on_done(f"Deleted {deleted} session(s).")


# ---------------------------------------------------------------------------
# Adopt
# ---------------------------------------------------------------------------


def adopt_session(row_dict: dict, on_done: Callable[[str], None]) -> None:
    """Adopt an unmanaged session by creating a state file.

    Detects git info and transcript path, then writes a new SessionState
    to disk.  Calls *on_done(message)* when finished.
    """
    from claude_overview.launch import _detect_git_branch, _detect_git_repo
    from claude_overview.transcript.reader import resolve_transcript_path

    session_id = row_dict["id"]
    cwd = Path(row_dict.get("directory", ""))
    branch = _detect_git_branch(cwd) if cwd.is_dir() else None
    repo = _detect_git_repo(cwd) if cwd.is_dir() else None

    # Find transcript for this session.
    transcript_path = resolve_transcript_path(session_id)

    # Try to find the compositor window for this session so we can store
    # its stable sequence ID for reliable future matching.
    window_id = None
    pid = row_dict.get("pid")
    if pid is not None:
        try:
            compositor = GnomeCompositor()
            if compositor.is_available():
                windows = compositor.list_windows()
                window_pids = {w["pid"] for w in windows}
                # Direct PID match first, then walk up the process tree.
                if pid in window_pids:
                    ancestor_pid = pid
                else:
                    ancestor_pid = find_terminal_ancestor(pid, window_pids)
                if ancestor_pid is not None:
                    win = next((w for w in windows if w["pid"] == ancestor_pid), None)
                    if win:
                        window_id = win["id"]
        except Exception as exc:
            log.debug("Could not determine window_id during adoption: %s", exc)

    ensure_sessions_dir()
    state = SessionState(
        id=session_id,
        status=StoredStatus.ACTIVE,
        pid=pid,
        window_id=window_id,
        created_at=row_dict.get("created_at", ""),
        launcher=LauncherInfo(tool="unknown"),
        project=ProjectInfo(
            cwd=str(cwd),
            git_branch=branch,
            git_repo=repo,
        ),
        claude=ClaudeInfo(
            name=f"{repo}/{branch}" if repo and branch else session_id[:8],
            transcript_path=str(transcript_path) if transcript_path else None,
            # Preserve the Claude profile directory so resume sets CLAUDE_CONFIG_DIR.
            profile=row_dict.get("profile"),
        ),
    )
    write_state(state)

    on_done(f"Adopted session {session_id[:8]}.")


# ---------------------------------------------------------------------------
# Launch
# ---------------------------------------------------------------------------


def launch_new_session(
    cwd: str,
    profile: str | None,
    flags: str | None,
    on_done: Callable[[str], None],
) -> None:
    """Launch a new Claude session. Runs in the calling thread (expected: background).

    Delegates to ``claude_overview.launch.launch_session`` and reports the
    result via *on_done*.

    The *profile* parameter is a claude_config_dir path from the GUI dropdown.
    We resolve it to a Profile object before passing to launch_session.
    """
    from claude_overview.launch import launch_session
    from claude_overview.state.profile import (
        Profile,
        find_profile_by_config_dir,
    )

    # Resolve the config dir path to a Profile object
    resolved_profile = None
    if profile:
        resolved_profile = find_profile_by_config_dir(profile)
        if resolved_profile is None:
            # Fallback: create an ad-hoc Profile from the path (e.g. when
            # the dropdown was populated via filesystem scan, not the store)
            dir_name = Path(profile).name.lstrip(".")
            resolved_profile = Profile(
                name=dir_name, claude_config_dir=profile,
            )

    try:
        sid = launch_session(cwd=Path(cwd), profile=resolved_profile, flags=flags)
        on_done(f"Launched session {sid[:8]}")
    except Exception as exc:
        on_done(f"Launch failed: {exc}")
