"""CRUD operations on ~/.betterclaude/sessions/*.json state files.

This is the ONLY module that reads or writes session state files.
All writes are atomic (temp file + rename in the same directory).
"""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

import orjson

from claude_overview.state.schema import SessionState

log = logging.getLogger(__name__)

_SESSIONS_REL = Path(".betterclaude") / "sessions"


# ---------------------------------------------------------------------------
# Directory helpers
# ---------------------------------------------------------------------------

def get_sessions_dir() -> Path:
    """Return the sessions directory path. Does NOT create it."""
    return Path.home() / _SESSIONS_REL


def sessions_dir_exists() -> bool:
    return get_sessions_dir().is_dir()


def ensure_sessions_dir() -> Path:
    """Create the sessions directory (and parents) if missing, return its path."""
    d = get_sessions_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# Atomic write helper
# ---------------------------------------------------------------------------

def _atomic_write(path: Path, data: dict) -> None:
    """Write *data* as JSON to *path* atomically.

    Creates a temp file in the same directory, writes + fsyncs, then renames.
    Same-directory rename is atomic on POSIX filesystems.
    """
    content = orjson.dumps(data, option=orjson.OPT_INDENT_2)
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        os.write(fd, content)
        os.fsync(fd)
        os.close(fd)
        fd = -1  # prevent double-close if rename fails below
        os.rename(tmp_path, path)
    except BaseException:
        # Clean up on any failure (including KeyboardInterrupt)
        try:
            if fd >= 0:
                os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------

def write_state(session: SessionState) -> None:
    """Atomically write a session state to its JSON file."""
    path = get_sessions_dir() / f"{session.id}.json"
    _atomic_write(path, session.to_dict())


def read_state(session_id: str) -> SessionState | None:
    """Read a single session state. Returns None if missing or malformed."""
    path = get_sessions_dir() / f"{session_id}.json"
    try:
        raw = path.read_bytes()
        data = orjson.loads(raw)
        return SessionState.from_dict(data)
    except FileNotFoundError:
        return None
    except Exception:
        log.warning("Malformed state file, skipping: %s", path, exc_info=True)
        return None


def read_all_states() -> list[SessionState]:
    """Read every valid session state from the sessions directory."""
    d = get_sessions_dir()
    if not d.is_dir():
        return []

    states: list[SessionState] = []
    for entry in d.glob("*.json"):
        try:
            raw = entry.read_bytes()
            data = orjson.loads(raw)
            states.append(SessionState.from_dict(data))
        except Exception:
            log.warning("Malformed state file, skipping: %s", entry, exc_info=True)
    return states


def delete_state(session_id: str) -> bool:
    """Delete a session state file. Returns True if deleted, False if not found."""
    path = get_sessions_dir() / f"{session_id}.json"
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


def update_state(session_id: str, **updates: object) -> SessionState | None:
    """Read-modify-write convenience: apply *updates* to an existing state.

    Returns the updated SessionState, or None if the session doesn't exist.
    """
    state = read_state(session_id)
    if state is None:
        return None

    data = state.to_dict()
    data.update(updates)

    updated = SessionState.from_dict(data)
    write_state(updated)
    return updated
