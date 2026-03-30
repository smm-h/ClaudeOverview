"""Abstract base class for terminal adapters."""

from __future__ import annotations

import abc
from pathlib import Path


class TerminalAdapter(abc.ABC):
    """Interface for launching sessions in terminal emulators."""

    @abc.abstractmethod
    def launch(
        self,
        session_id: str,
        name: str,
        cwd: Path,
        claude_command: list[str],
        env: dict[str, str] | None = None,
    ) -> int:
        """Launch a terminal with the given claude command.

        Returns the terminal process PID (the PID the compositor sees
        as the window owner).
        """
        ...
