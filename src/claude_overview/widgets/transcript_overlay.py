"""Transcript overlay -- modal screen showing scrollable JSONL transcript.

Opened via the L key on a selected session row. Displays all messages
as one-line summaries with expand/collapse via Enter or Space. Starts
scrolled to the bottom (most recent messages). Escape closes.

Uses ListView + ListItem for proper keyboard navigation and focus handling.
"""

from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.screen import ModalScreen
from textual.widgets import ListView, ListItem, Static

from claude_overview.transcript.formatter import (
    format_message_expanded,
    format_message_line,
)
from claude_overview.transcript.reader import TranscriptReader, resolve_transcript_path


class TranscriptOverlay(ModalScreen[None]):
    """Modal showing a scrollable transcript with expand/collapse messages."""

    CSS = """
    TranscriptOverlay {
        align: center middle;
    }
    #transcript-list {
        width: 90%;
        height: 90%;
        border: thick $background;
        background: $surface;
        padding: 1 2;
    }
    .msg-line {
        height: auto;
    }
    .msg-expanded {
        background: $surface-darken-1;
        padding: 0 1;
        margin: 0 0 1 0;
        height: auto;
    }
    .truncation-notice {
        background: $warning;
        color: $text;
        text-align: center;
        padding: 0 1;
        margin: 0 0 1 0;
        height: auto;
    }
    """

    BINDINGS = [
        Binding("escape", "dismiss_overlay", "Close"),
        # Space toggles expand/collapse; Enter is handled via ListView.Selected
        Binding("space", "toggle_expand", "Expand/Collapse", show=False),
    ]

    def __init__(self, session_id: str, transcript_path: str | None = None):
        super().__init__()
        self._session_id = session_id
        self._transcript_path = transcript_path
        self._reader: TranscriptReader | None = None
        self._expanded: set[int] = set()  # indices of expanded messages
        # Map widget IDs to message indices for quick lookup
        self._widget_index: dict[str, int] = {}

    def compose(self) -> ComposeResult:
        yield ListView(id="transcript-list")

    def on_mount(self) -> None:
        self._load_transcript()

    def _load_transcript(self) -> None:
        path = resolve_transcript_path(self._session_id, self._transcript_path)
        lv = self.query_one("#transcript-list", ListView)

        if path is None:
            lv.mount(ListItem(Static("No transcript found for this session.")))
            return

        self._reader = TranscriptReader(path)
        count = self._reader.load()

        if count == 0:
            lv.mount(ListItem(Static("Transcript is empty.")))
            return

        if self._reader.truncated:
            notice = Static(
                "Large transcript: showing most recent messages only.",
                classes="truncation-notice",
            )
            lv.append(ListItem(notice))

        for i in range(count):
            data = self._reader.get_full(i)
            if data is None:
                continue
            line = format_message_line(data)
            widget_id = f"msg-{i}"
            static = Static(line, id=widget_id, classes="msg-line")
            self._widget_index[widget_id] = i
            lv.append(ListItem(static))

        # Scroll to bottom to show most recent messages
        lv.scroll_end(animate=False)

    def action_dismiss_overlay(self) -> None:
        self.dismiss(None)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        """Enter key pressed on a highlighted item -- toggle expand/collapse."""
        self._toggle_from_list_item(event.item)

    def action_toggle_expand(self) -> None:
        """Space key: toggle expand/collapse on the currently highlighted item."""
        lv = self.query_one("#transcript-list", ListView)
        if lv.index is not None and 0 <= lv.index < len(lv.children):
            item = lv.children[lv.index]
            if isinstance(item, ListItem):
                self._toggle_from_list_item(item)

    def _toggle_from_list_item(self, item: ListItem) -> None:
        """Find the Static inside a ListItem and toggle its message."""
        try:
            static = item.query_one(Static)
        except Exception:
            return
        wid = static.id
        if wid and wid in self._widget_index:
            self._toggle_message(wid)

    def on_click(self, event) -> None:
        """Handle clicks on message widgets to expand/collapse them."""
        # Walk up from the click target to find a msg-* widget
        current = event.widget if hasattr(event, "widget") else None
        while current is not None:
            wid = getattr(current, "id", None)
            if wid and wid in self._widget_index:
                self._toggle_message(wid)
                return
            current = getattr(current, "parent", None)

    def _toggle_message(self, widget_id: str) -> None:
        """Expand or collapse a message by its widget ID."""
        if self._reader is None:
            return
        index = self._widget_index.get(widget_id)
        if index is None:
            return

        try:
            widget = self.query_one(f"#{widget_id}", Static)
        except Exception:
            return

        if index in self._expanded:
            # Collapse: show one-line summary again
            self._expanded.discard(index)
            data = self._reader.get_full(index)
            if data is not None:
                widget.update(format_message_line(data))
            widget.remove_class("msg-expanded")
            widget.add_class("msg-line")
        else:
            # Expand: show full message content
            self._expanded.add(index)
            data = self._reader.get_full(index)
            if data is not None:
                widget.update(format_message_expanded(data))
            widget.remove_class("msg-line")
            widget.add_class("msg-expanded")
