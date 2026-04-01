"""Session discovery -- process-first model with targeted PID file lookups.

Instead of scanning ALL Claude PID files on every refresh, this module:
1. Uses find_claude_processes() to get the set of running Claude PIDs (one /proc scan)
2. Checks set membership for liveness (O(1) instead of per-PID syscalls)
3. Only reads individual PID files (~/.claude*/sessions/<pid>.json) when needed
   for session-ID resolution of unknown PIDs
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

import orjson

from claude_overview.process.tree import find_claude_processes
from claude_overview.state.schema import EffectiveStatus, SessionState, StoredStatus
from claude_overview.state.store import read_all_states

log = logging.getLogger(__name__)

# Status display priority for sorting (lower = higher priority).
_STATUS_PRIORITY: dict[EffectiveStatus, int] = {
    EffectiveStatus.RUNNING: 0,
    EffectiveStatus.UNMANAGED: 1,
    EffectiveStatus.STALE: 2,
    EffectiveStatus.PAUSED: 3,
    EffectiveStatus.ENDED: 4,
}


# ---------------------------------------------------------------------------
# Targeted PID file lookup (replaces the old batch _scan_claude_pid_files)
# ---------------------------------------------------------------------------


def _lookup_claude_pid_file(pid: int) -> dict | None:
    """Read ~/.claude*/sessions/<pid>.json for a specific PID.

    Returns {"pid": pid, "session_id": str, "cwd": str, "started_at": int,
    "profile_dir": str} or None if no matching file exists or is unreadable.

    Only reads ONE file per candidate directory -- no directory scanning.
    """
    home = Path.home()

    # Check ~/.claude/ and ~/.claude-*/ profile directories.
    candidate_dirs: list[Path] = []
    claude_base = home / ".claude"
    if claude_base.is_dir():
        candidate_dirs.append(claude_base)
    for d in home.glob(".claude-*"):
        if d.is_dir():
            candidate_dirs.append(d)

    for profile_dir in candidate_dirs:
        pid_file = profile_dir / "sessions" / f"{pid}.json"
        try:
            raw = pid_file.read_bytes()
            data = orjson.loads(raw)
        except (FileNotFoundError, IsADirectoryError):
            continue
        except Exception:
            log.debug("Skipping unreadable PID file: %s", pid_file)
            continue

        return {
            "pid": data.get("pid", pid),
            "session_id": data.get("sessionId", ""),
            "cwd": data.get("cwd", ""),
            "started_at": data.get("startedAt", 0),
            "profile_dir": str(profile_dir),
        }

    return None


# ---------------------------------------------------------------------------
# Status derivation
# ---------------------------------------------------------------------------


def _derive_effective_status(
    state: SessionState,
    running_pids: set[int],
    claude_pid_by_session: dict[str, int] | None = None,
) -> tuple[EffectiveStatus, int | None]:
    """Compute the effective display status from a stored SessionState.

    Returns (effective_status, effective_pid) where effective_pid may differ
    from state.pid when the stored PID is a dead terminal launcher and the
    real Claude PID was found via Claude's own PID files.

    - ACTIVE + PID in running_pids  -> RUNNING
    - ACTIVE + PID not running      -> check fallback -> RUNNING or STALE
    - PAUSED                        -> PAUSED
    - ENDED                         -> ENDED

    The stored PID may be a short-lived terminal launcher (e.g. ptyxis)
    that exits immediately after spawning.  When the stored PID is not in
    running_pids, we fall back to *claude_pid_by_session* -- a mapping
    from session-id to the real Claude PID obtained from targeted lookups
    of Claude's own PID files (``~/.claude*/sessions/<pid>.json``).
    """
    if state.status == StoredStatus.ACTIVE:
        # Fast path: stored PID is a running Claude process.
        if state.pid is not None and state.pid in running_pids:
            return EffectiveStatus.RUNNING, state.pid

        # Fallback: the stored PID may be a dead terminal launcher.
        # Look up the real Claude PID from targeted PID file lookups.
        if claude_pid_by_session:
            real_pid = claude_pid_by_session.get(state.id)
            if real_pid is not None:
                return EffectiveStatus.RUNNING, real_pid

        return EffectiveStatus.STALE, state.pid

    if state.status == StoredStatus.PAUSED:
        return EffectiveStatus.PAUSED, state.pid

    # StoredStatus.ENDED (or any unknown value)
    return EffectiveStatus.ENDED, state.pid


# ---------------------------------------------------------------------------
# Epoch ms -> ISO 8601 helper
# ---------------------------------------------------------------------------


def _epoch_ms_to_iso(epoch_ms: int) -> str:
    """Convert epoch milliseconds to an ISO 8601 UTC string."""
    try:
        if epoch_ms <= 0:
            return ""
        dt = datetime.fromtimestamp(epoch_ms / 1000.0, tz=timezone.utc)
        return dt.isoformat()
    except (OSError, ValueError, OverflowError, TypeError):
        return ""


# ---------------------------------------------------------------------------
# Sorting helper
# ---------------------------------------------------------------------------


def _sort_rows(rows: list[dict]) -> None:
    """Sort rows in-place by status priority, then by created_at descending."""
    rows.sort(
        key=lambda r: (
            _STATUS_PRIORITY.get(r["status"], 99),
            _invert_string(r.get("created_at", "")),
        ),
    )


# ---------------------------------------------------------------------------
# Split discovery: managed (fast) vs unmanaged (slow)
# ---------------------------------------------------------------------------


def discover_managed_sessions(
    running_pids: set[int] | None = None,
) -> tuple[list[dict], set[str], set[int]]:
    """Fast path: read BetterClaude state files and derive effective status.

    Args:
        running_pids: Set of PIDs of running Claude processes, as returned
            by find_claude_processes(). If None, calls find_claude_processes()
            internally (backward compatibility).

    For ACTIVE sessions whose stored PID is not in running_pids, does a
    targeted lookup of the Claude PID file for that session to handle the
    terminal-launcher PID mismatch case.

    Returns:
        (rows, managed_session_ids, managed_pids) -- the rows are sorted,
        and the two sets are needed by discover_unmanaged_sessions() to
        filter out already-managed entries.
    """
    if running_pids is None:
        running_pids = {pid for pid, _cwd in find_claude_processes()}

    states = read_all_states()

    # Build the session-id -> Claude PID fallback map only for ACTIVE sessions
    # whose stored PID is NOT in running_pids (i.e., likely a dead terminal
    # launcher). This avoids scanning all PID files -- only targeted reads.
    claude_pid_by_session: dict[str, int] = {}
    for state in states:
        if state.status != StoredStatus.ACTIVE:
            continue
        if state.pid is not None and state.pid in running_pids:
            # Stored PID is alive and is a Claude process -- no fallback needed.
            continue
        # Stored PID is dead or not a Claude process; do a targeted lookup
        # for each running PID to find one that matches this session ID.
        for pid in running_pids:
            entry = _lookup_claude_pid_file(pid)
            if entry and entry["session_id"] == state.id:
                claude_pid_by_session[state.id] = pid
                break

    rows: list[dict] = []
    managed_session_ids: set[str] = set()
    managed_pids: set[int] = set()

    for state in states:
        eff_status, eff_pid = _derive_effective_status(
            state, running_pids, claude_pid_by_session,
        )
        managed_session_ids.add(state.id)
        # eff_pid may differ from state.pid when the stored PID was a dead
        # terminal launcher and the real Claude PID was found via PID files.
        if eff_pid is not None:
            managed_pids.add(eff_pid)
        rows.append({
            "id": state.id,
            "status": eff_status,
            "pid": eff_pid,
            "directory": state.project.cwd,
            "branch": state.project.git_branch,
            "launcher": state.launcher.tool,
            "created_at": state.created_at,
            "state": state,
        })

    _sort_rows(rows)
    return rows, managed_session_ids, managed_pids


def discover_unmanaged_sessions(
    managed_session_ids: set[str],
    managed_pids: set[int],
    running_pids: set[int] | None = None,
    running_claude: list[tuple[int, str]] | None = None,
) -> list[dict]:
    """Discover running Claude processes not tracked by BetterClaude state files.

    Args:
        managed_session_ids: Session IDs already known from managed state files.
        managed_pids: PIDs already accounted for in managed sessions.
        running_pids: Set of running Claude PIDs (for filtering). If None,
            derived from running_claude or find_claude_processes().
        running_claude: List of (pid, cwd) tuples from find_claude_processes().
            If None, calls find_claude_processes() internally.

    For each running PID not in managed_pids, does a targeted PID file lookup
    to get the session ID. If no PID file exists, still creates an unmanaged
    row using the cwd from the process scan.

    Returns sorted unmanaged rows.
    """
    if running_claude is None:
        running_claude = find_claude_processes()
    if running_pids is None:
        running_pids = {pid for pid, _cwd in running_claude}

    rows: list[dict] = []

    for pid, proc_cwd in running_claude:
        # Skip PIDs already accounted for by a managed session.
        if pid in managed_pids:
            continue

        # Targeted lookup: try to get session ID and metadata from PID file.
        entry = _lookup_claude_pid_file(pid)

        if entry and entry["session_id"]:
            session_id = entry["session_id"]
            # Skip if this session ID is already managed.
            if session_id in managed_session_ids:
                continue
            cwd = entry["cwd"] or proc_cwd
            started_at = _epoch_ms_to_iso(entry["started_at"])
            profile_dir = entry["profile_dir"]
        else:
            # No PID file found -- use process scan data.
            session_id = f"unmanaged-{pid}"
            cwd = proc_cwd
            started_at = ""
            profile_dir = ""

        rows.append({
            "id": session_id,
            "status": EffectiveStatus.UNMANAGED,
            "pid": pid,
            "directory": cwd,
            "branch": None,
            "launcher": "unknown",
            "created_at": started_at,
            "state": None,
            "profile": profile_dir,
        })

    _sort_rows(rows)
    return rows


# ---------------------------------------------------------------------------
# Combined discovery (convenience for non-TUI callers like check.py)
# ---------------------------------------------------------------------------


def discover_sessions() -> list[dict]:
    """Discover all sessions from BetterClaude state files and running processes.

    Calls find_claude_processes() once and passes the result to both
    discover_managed_sessions() and discover_unmanaged_sessions(), avoiding
    redundant /proc scans.

    Returns a sorted list of row dicts ready for SessionTable.refresh_data().
    Each dict has keys: id, status, pid, directory, branch, launcher,
    created_at, state.
    """
    running_claude = find_claude_processes()
    running_pids = {pid for pid, _cwd in running_claude}

    managed_rows, managed_sids, managed_pids = discover_managed_sessions(
        running_pids=running_pids,
    )
    unmanaged_rows = discover_unmanaged_sessions(
        managed_sids, managed_pids,
        running_pids=running_pids,
        running_claude=running_claude,
    )
    all_rows = managed_rows + unmanaged_rows
    _sort_rows(all_rows)
    return all_rows


def _invert_string(s: str) -> str:
    """Invert a string for reverse lexicographic sorting.

    Maps each printable ASCII character to its complement so that sorting
    ascending on the inverted string produces descending order on the original.
    Empty strings get a high sort value (sort last).
    """
    if not s:
        return "\xff"
    return "".join(chr(126 - ord(c) + 32) if 32 <= ord(c) <= 126 else c for c in s)
