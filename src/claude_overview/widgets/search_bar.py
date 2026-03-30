"""Search bar widget for filtering session rows.

A thin wrapper around Textual's Input widget, toggled by the "/" key.
The OverviewApp listens for Input.Changed events from this widget
to filter the session table in real time.
"""

from __future__ import annotations

from textual.widgets import Input


class SearchBar(Input):
    """Bottom-docked search input, hidden by default."""

    DEFAULT_CSS = """
    SearchBar {
        dock: bottom;
        display: none;
    }
    """

    def __init__(self) -> None:
        super().__init__(
            id="search-input",
            placeholder="Search (type to filter, Esc to close)...",
        )
