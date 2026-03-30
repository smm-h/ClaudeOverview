"""Welcome screen shown on first run when ~/.betterclaude/sessions/ doesn't exist."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import Static


class WelcomeScreen(Screen):
    """Shown on first launch to confirm creation of the sessions directory.

    Pressing Y or Enter creates the directory and proceeds to the main TUI.
    Pressing N or Escape exits the application.
    """

    CSS = """
    WelcomeScreen {
        align: center middle;
    }
    #welcome-box {
        width: 60;
        height: auto;
        border: thick $background;
        background: $surface;
        padding: 2 4;
    }
    """

    def compose(self) -> ComposeResult:
        yield Static(
            "Welcome to [bold]claude-overview[/bold] -- Claude session overview.\n\n"
            "This will create:  [bold]~/.betterclaude/sessions/[/bold]\n\n"
            "Proceed? [Y/n]",
            id="welcome-box",
        )

    def key_y(self) -> None:
        self._proceed()

    def key_enter(self) -> None:
        self._proceed()

    def key_n(self) -> None:
        self.dismiss(False)

    def key_escape(self) -> None:
        self.dismiss(False)

    def _proceed(self) -> None:
        """Create sessions directory and dismiss this screen."""
        from claude_overview.state.store import ensure_sessions_dir

        ensure_sessions_dir()
        self.dismiss(True)
