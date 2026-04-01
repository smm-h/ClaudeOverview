"""Session discovery -- scan Claude PID files and BetterClaude state files.

Merges both sources into a unified list of session row dicts suitable
for display in the SessionTable widget.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

import orjson

from claude_overview.process.tree import is_claude_process, is_pid_alive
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
# Claude PID file scanning
# ---------------------------------------------------------------------------


def _scan_claude_pid_files() -> list[dict]:
    """Scan ~/.claude-*/sessions/*.json (and ~/.claude/) for live Claude processes.

    Each PID file is named <pid>.json and contains:
        {"pid": int, "sessionId": str, "cwd": str, "startedAt": int}

    Returns a list of dicts with keys: pid, session_id, cwd, started_at,
    profile_dir. Only includes entries where the PID is alive AND is a
    claude process.
    """
    home = Path.home()
    results: list[dict] = []

    # Collect all candidate directories: ~/.claude/ plus ~/.claude-*/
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
            except Exception:
                log.debug("Skipping unreadable PID file: %s", pid_file)
                continue

            pid = data.get("pid")
            if not isinstance(pid, int):
                continue

            # Only include if the PID is alive and is actually a claude process.
            if not is_pid_alive(pid) or not is_claude_process(pid):
                continue

            results.append({
                "pid": pid,
                "session_id": data.get("sessionId", ""),
                "cwd": data.get("cwd", ""),
                "started_at": data.get("startedAt", 0),
                "profile_dir": str(profile_dir),
            })

    return results


# ---------------------------------------------------------------------------
# Status derivation
# ---------------------------------------------------------------------------


def _derive_effective_status(
    state: SessionState,
    claude_pid_by_session: dict[str, int] | None = None,
) -> tuple[EffectiveStatus, int | None]:
    """Compute the effective display status from a stored SessionState.

    Returns (effective_status, effective_pid) where effective_pid may differ
    from state.pid when the stored PID is a dead terminal launcher and the
    real Claude PID was found via Claude's own PID files.

    - ACTIVE + PID alive and is claude -> RUNNING
    - ACTIVE + PID dead or not claude  -> STALE
    - PAUSED                           -> PAUSED
    - ENDED                            -> ENDED

    The stored PID may be a short-lived terminal launcher (e.g. ptyxis)
    that exits immediately after spawning.  When the stored PID fails the
    liveness check, we fall back to *claude_pid_by_session* -- a mapping
    from session-id to the real Claude PID obtained from Claude's own PID
    files (``~/.claude*/sessions/<pid>.json``).
    """
    if state.status == StoredStatus.ACTIVE:
        # Fast path: stored PID is the real claude process.
        if (
            state.pid is not None
            and is_pid_alive(state.pid)
            and is_claude_process(state.pid)
        ):
            return EffectiveStatus.RUNNING, state.pid

        # Fallback: the stored PID may be a dead terminal launcher.
        # Look up the real Claude PID from Claude's own PID files.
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


def discover_managed_sessions() -> tuple[list[dict], set[str], set[int]]:
    """Fast path: read BetterClaude state files and derive effective status.

    Also scans Claude PID files to build a session-id -> PID fallback map
    (needed for the PID mismatch fix where the stored PID is a dead terminal
    launcher like ptyxis). This PID scan is fast because it only reads small
    JSON files and checks /proc -- no heavy work.

    Returns:
        (rows, managed_session_ids, managed_pids) -- the rows are sorted,
        and the two sets are needed by discover_unmanaged_sessions() to
        filter out already-managed entries.
    """
    # Scan Claude PID files for the session-id -> PID fallback map.
    pid_entries = _scan_claude_pid_files()
    claude_pid_by_session: dict[str, int] = {
        e["session_id"]: e["pid"]
        for e in pid_entries
        if e["session_id"]
    }

    states = read_all_states()

    rows: list[dict] = []
    managed_session_ids: set[str] = set()
    managed_pids: set[int] = set()

    for state in states:
        eff_status, eff_pid = _derive_effective_status(state, claude_pid_by_session)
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
) -> list[dict]:
    """Slow path: scan Claude PID files for sessions not in BetterClaude state.

    This re-scans Claude PID files (which involves is_claude_process checks)
    and filters out entries already covered by managed sessions.

    Returns sorted unmanaged rows.
    """
    pid_entries = _scan_claude_pid_files()
    rows: list[dict] = []

    for entry in pid_entries:
        if entry["session_id"] in managed_session_ids:
            continue
        # Also skip entries whose PID already belongs to a managed session.
        # PID files may have empty/mismatched sessionId, so session_id-based
        # dedup alone is insufficient -- we must also dedup by PID.
        if entry["pid"] in managed_pids:
            continue
        rows.append({
            "id": entry["session_id"] or f"unmanaged-{entry['pid']}",
            "status": EffectiveStatus.UNMANAGED,
            "pid": entry["pid"],
            "directory": entry["cwd"],
            "branch": None,
            "launcher": "unknown",
            "created_at": _epoch_ms_to_iso(entry["started_at"]),
            "state": None,
            "profile": entry["profile_dir"],
        })

    _sort_rows(rows)
    return rows


# ---------------------------------------------------------------------------
# Combined discovery (convenience for non-TUI callers like check.py)
# ---------------------------------------------------------------------------


def discover_sessions() -> list[dict]:
    """Discover all sessions from BetterClaude state files and Claude PID files.

    Returns a sorted list of row dicts ready for SessionTable.refresh_data().
    Each dict has keys: id, status, pid, directory, branch, launcher,
    created_at, state.
    """
    managed_rows, managed_sids, managed_pids = discover_managed_sessions()
    unmanaged_rows = discover_unmanaged_sessions(managed_sids, managed_pids)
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
