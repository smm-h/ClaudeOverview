"""Simple Y/N confirmation modal screen."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.screen import ModalScreen
from textual.widgets import Static


class ConfirmModal(ModalScreen[bool]):
    """A minimal confirmation dialog that returns True (Y/Enter) or False (N/Escape).

    Usage:
        self.push_screen(ConfirmModal("Delete 3 session(s)?"), callback=on_confirm)
    """

    CSS = """
    ConfirmModal {
        align: center middle;
    }
    #confirm-box {
        width: 50;
        height: auto;
        border: thick $background;
        background: $surface;
        padding: 2 4;
    }
    """

    def __init__(self, message: str) -> None:
        super().__init__()
        self._message = message

    def compose(self) -> ComposeResult:
        yield Static(
            f"{self._message}\n\n[Y/n]",
            id="confirm-box",
        )

    def key_y(self) -> None:
        self.dismiss(True)

    def key_enter(self) -> None:
        self.dismiss(True)

    def key_n(self) -> None:
        self.dismiss(False)

    def key_escape(self) -> None:
        self.dismiss(False)
