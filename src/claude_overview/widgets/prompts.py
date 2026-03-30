"""Modal prompts for the TUI (e.g. new-session dialog)."""

from __future__ import annotations

import os
from pathlib import Path

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Select


class NewSessionPrompt(ModalScreen[dict | None]):
    """Modal prompt for creating a new session.

    Returns a dict with keys ``cwd``, ``profile``, and ``flags`` on
    confirmation, or ``None`` when the user cancels.
    """

    CSS = """
    NewSessionPrompt {
        align: center middle;
    }
    #dialog {
        width: 70;
        height: auto;
        max-height: 20;
        border: thick $background;
        background: $surface;
        padding: 1 2;
    }
    .field-label {
        margin-top: 1;
    }
    #buttons {
        margin-top: 1;
        align: center middle;
    }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label("New Claude Session", classes="title")
            yield Label("Working directory:", classes="field-label")
            yield Input(
                value=os.getcwd(),
                id="cwd-input",
                placeholder="/path/to/project",
            )
            yield Label("Profile:", classes="field-label")
            yield Select(
                self._get_profiles(),
                id="profile-select",
                allow_blank=True,
            )
            yield Label("CLI flags:", classes="field-label")
            yield Input(id="flags-input", placeholder="--flag1 --flag2")
            with Horizontal(id="buttons"):
                yield Button("Launch", variant="primary", id="launch-btn")
                yield Button("Cancel", id="cancel-btn")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _get_profiles() -> list[tuple[str, str]]:
        """Scan ~/.claude-*/ directories for profile options."""
        home = Path.home()
        profiles: list[tuple[str, str]] = []
        # Include ~/.claude itself if it exists
        base = home / ".claude"
        if base.is_dir():
            profiles.append((str(base), str(base)))
        # Then any ~/.claude-* directories, sorted
        for d in sorted(home.glob(".claude-*")):
            if d.is_dir():
                profiles.append((str(d), str(d)))
        return profiles if profiles else [("(default)", "")]

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "launch-btn":
            self._do_launch()
        else:
            self.dismiss(None)

    def key_escape(self) -> None:
        self.dismiss(None)

    def _do_launch(self) -> None:
        cwd = self.query_one("#cwd-input", Input).value.strip()
        profile = self.query_one("#profile-select", Select).value
        flags = self.query_one("#flags-input", Input).value.strip()
        if not cwd:
            return
        self.dismiss({
            "cwd": cwd,
            "profile": profile if profile != Select.BLANK else None,
            "flags": flags,
        })
