"""Ptyxis terminal adapter.

Launches Claude sessions inside ptyxis with a unique GApplication app-id
so the compositor can track each window independently.
"""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path

from claude_overview.terminal.base import TerminalAdapter


class PtyxisAdapter(TerminalAdapter):
    """Adapter that spawns sessions in ptyxis terminal windows."""

    def launch(
        self,
        session_id: str,
        name: str,
        cwd: Path,
        claude_command: list[str],
        env: dict[str, str] | None = None,
    ) -> int:
        # Short UUID for the DBus app-id (first 8 hex chars, no hyphens).
        # Prefixed with 's' because each DBus bus-name segment must start
        # with a letter, and the UUID could start with a digit.
        short_id = session_id.replace("-", "")[:8]
        app_id = f"org.betterclaude.Session.s{short_id}"

        # bash -c script that:
        #   1. cd to the working directory ($1)
        #   2. Runs the claude command ($2, $3, ...)
        #   3. Falls back to bash to keep the window alive after claude exits
        bash_script = 'cd "$1" && shift && "$@"; exec bash'

        cmd = [
            "ptyxis",
            "-s",
            f"--gapplication-app-id={app_id}",
            f"--title=claude: {name}",
            "--",
            "bash",
            "-c",
            bash_script,
            "_",  # $0 placeholder
            str(cwd),  # $1 -- working directory
            *claude_command,  # $2, $3, ... -- the command to run
        ]

        proc = subprocess.Popen(cmd, env=env)

        # Reap the child in a daemon thread to avoid leaving a zombie
        # process in the process table.  ptyxis -s (standalone) stays
        # alive until the terminal window is closed, so without this
        # the zombie would persist for the entire session lifetime.
        reaper = threading.Thread(target=proc.wait, daemon=True)
        reaper.start()

        return proc.pid
