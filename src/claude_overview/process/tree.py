"""Process inspection using raw /proc/ reads. No psutil dependency.

Provides helpers to parse process information from the Linux procfs,
check PID liveness, identify Claude CLI processes, and walk the
process tree to find terminal ancestors.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path


def parse_proc_stat(pid: int) -> dict | None:
    """Parse /proc/<pid>/stat and return {pid, comm, ppid, tty_nr}, or None on error.

    The comm field (field 2) is parenthesized and may contain ANY character
    including ')' and spaces. We use rindex(')') to find the rightmost closing
    paren, which correctly delimits even adversarial comm values.
    """
    try:
        raw = Path(f"/proc/{pid}/stat").read_text()
    except (OSError, ValueError):
        return None

    # Find the comm field boundaries: first '(' and last ')'
    try:
        lparen = raw.index("(")
        rparen = raw.rindex(")")
    except ValueError:
        return None

    comm = raw[lparen + 1 : rparen]
    # Fields after the comm: state, ppid, pgrp, ...
    # Split on whitespace; field 0 = state, field 1 = ppid
    rest = raw[rparen + 2 :].split()
    if len(rest) < 2:
        return None

    try:
        return {
            "pid": int(raw[:lparen].strip()),
            "comm": comm,
            "ppid": int(rest[1]),
            # tty_nr is field 7 of stat (rest index 4 after comm):
            # rest[0]=state, rest[1]=ppid, rest[2]=pgrp, rest[3]=session, rest[4]=tty_nr
            "tty_nr": int(rest[4]) if len(rest) > 4 else 0,
        }
    except (ValueError, IndexError):
        return None


def get_tty_nr(pid: int) -> int:
    """Read the controlling terminal number (tty_nr) from /proc/<pid>/stat.

    Returns the raw tty_nr integer, or 0 if the process has no controlling
    terminal or if /proc/<pid>/stat cannot be read.
    """
    stat = parse_proc_stat(pid)
    return stat["tty_nr"] if stat else 0


def is_pid_alive(pid: int) -> bool:
    """Check whether a PID is alive using os.kill(pid, 0).

    Returns True if the process exists (even if owned by another user,
    which raises PermissionError). Returns False only if the process
    does not exist (ESRCH).
    """
    if pid <= 0:
        # pid=0 signals the caller's process group (always succeeds),
        # negative pids signal other process groups. Neither is a real PID.
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        # Process exists but belongs to a different user.
        return True
    except ProcessLookupError:
        return False
    except OSError as exc:
        # EPERM means the process exists; ESRCH means it does not.
        if exc.errno == errno.EPERM:
            return True
        return False


def is_claude_process(pid: int) -> bool:
    """Return True if /proc/<pid>/comm is exactly 'claude'."""
    try:
        comm = Path(f"/proc/{pid}/comm").read_text().strip()
        return comm == "claude"
    except (OSError, ValueError):
        return False


def find_terminal_ancestor(pid: int, window_pids: set[int]) -> int | None:
    """Walk up the process tree via ppid, returning the first ancestor in window_pids.

    Stops at PID 1 (init) or if a cycle is detected. Returns None if no
    ancestor in window_pids is found.
    """
    visited: set[int] = set()
    current = pid

    while current > 1 and current not in visited:
        visited.add(current)
        stat = parse_proc_stat(current)
        if stat is None:
            return None

        ppid = stat["ppid"]
        if ppid in window_pids:
            return ppid

        current = ppid

    return None


def find_claude_processes() -> list[tuple[int, str]]:
    """Scan /proc for all running claude processes.

    Returns [(pid, cwd), ...] where cwd is the process working directory.
    This is a cheap operation -- only reads /proc/<pid>/comm and /proc/<pid>/cwd.
    """
    results: list[tuple[int, str]] = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        try:
            comm = Path(f"/proc/{pid}/comm").read_text().strip()
            if comm != "claude":
                continue
            cwd = os.readlink(f"/proc/{pid}/cwd")
            results.append((pid, cwd))
        except OSError:
            # Process may have exited between listing and reading.
            continue
    return results
