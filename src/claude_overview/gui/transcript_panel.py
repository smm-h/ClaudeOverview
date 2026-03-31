"""Transcript viewer panel -- displays Claude session transcripts.

Uses GtkListBox with Adw.ActionRow for virtualized-enough scrolling.
Each message row can be expanded/collapsed by clicking.  Messages are
loaded from JSONL transcript files via TranscriptReader in a background
thread.
"""

from __future__ import annotations

import logging
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from claude_overview.transcript.reader import (  # noqa: E402
    TranscriptReader,
    resolve_transcript_path,
)

log = logging.getLogger(__name__)


# -- CSS for role-based message coloring -------------------------------------

_TRANSCRIPT_CSS = """
.user-message {
    color: @blue_3;
}
.assistant-message {
    color: @green_4;
}
.system-message {
    color: alpha(@theme_fg_color, 0.55);
    font-style: italic;
}
.tool-label {
    color: @purple_3;
    font-family: monospace;
    font-size: 0.9em;
}
.timestamp-label {
    color: alpha(@theme_fg_color, 0.45);
    font-size: 0.85em;
}
.message-content {
    font-family: monospace;
    font-size: 0.9em;
    padding: 8px 12px;
}
.match-count-label {
    color: alpha(@theme_fg_color, 0.6);
    font-size: 0.85em;
}
.truncation-banner {
    background-color: alpha(@warning_color, 0.15);
    padding: 6px 12px;
}
"""

_css_provider: Gtk.CssProvider | None = None


def _ensure_css() -> None:
    """Load transcript CSS once into the default display.

    Called during widget init.  If no display is available yet (e.g.,
    during import-time tests), the provider is created but not attached;
    it will be attached on the next call once a display exists.
    """
    global _css_provider
    if _css_provider is not None:
        return
    _css_provider = Gtk.CssProvider()
    _css_provider.load_from_string(_TRANSCRIPT_CSS)

    from gi.repository import Gdk  # noqa: E402

    display = Gdk.Display.get_default()
    if display is not None:
        Gtk.StyleContext.add_provider_for_display(
            display,
            _css_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )


# -- Helper: extract display text from JSONL message dicts ------------------

_ROLE_CSS = {
    "user": "user-message",
    "assistant": "assistant-message",
    "system": "system-message",
    "summary": "system-message",
}


def _extract_role(data: dict) -> str:
    """Return a display role string from a JSONL line dict."""
    msg_type = data.get("type") or ""
    if msg_type in ("user", "assistant", "summary"):
        return msg_type
    # system, result, etc.
    return msg_type or "unknown"


def _extract_summary(data: dict) -> str:
    """One-line summary for the collapsed row."""
    msg_type = data.get("type") or ""
    message = data.get("message") or {}

    if msg_type == "user":
        content = message.get("content") or ""
        if isinstance(content, str):
            return content[:200].replace("\n", " ")
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block.get("text") or "")
                elif isinstance(block, str):
                    parts.append(block)
            return " ".join(parts)[:200].replace("\n", " ")
        return str(content)[:200]

    if msg_type == "assistant":
        content = message.get("content") or []
        if isinstance(content, list):
            parts = _extract_assistant_summary_parts(content)
            return " | ".join(parts)[:200] if parts else "(empty)"
        return str(content)[:200]

    if msg_type == "summary":
        summary = data.get("summary") or ""
        if isinstance(summary, str):
            return summary[:200].replace("\n", " ")
        return str(summary)[:200]

    # Other types: show type name only
    return f"({msg_type})" if msg_type else "(unknown)"


def _extract_assistant_summary_parts(content: list) -> list[str]:
    """Extract brief display parts from assistant content blocks."""
    parts = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type") or ""
        if btype == "text":
            text = (block.get("text") or "")[:120].replace("\n", " ")
            parts.append(text)
        elif btype == "tool_use":
            name = block.get("name") or "?"
            inp = block.get("input") or {}
            detail = ""
            if "file_path" in inp:
                detail = f" {inp['file_path']}"
            elif "command" in inp:
                detail = f" {str(inp['command'])[:60]}"
            elif "pattern" in inp:
                detail = f" {inp['pattern']}"
            parts.append(f"[{name}]{detail}")
        elif btype == "thinking":
            parts.append("[thinking...]")
    return parts


def _extract_full_content(data: dict) -> str:
    """Full message content for the expanded view."""
    msg_type = data.get("type") or ""
    message = data.get("message") or {}
    parts: list[str] = []

    if msg_type == "user":
        content = message.get("content") or ""
        if isinstance(content, str):
            parts.append(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(block.get("text") or "")
                elif isinstance(block, str):
                    parts.append(block)

    elif msg_type == "assistant":
        content = message.get("content") or []
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type") or ""
                if btype == "text":
                    parts.append(block.get("text") or "")
                elif btype == "tool_use":
                    name = block.get("name") or "?"
                    inp = block.get("input") or {}
                    parts.append(f"\n[Tool: {name}]")
                    for k, v in inp.items():
                        val_str = str(v)
                        if len(val_str) > 500:
                            val_str = val_str[:500] + "..."
                        parts.append(f"  {k}: {val_str}")
                elif btype == "thinking":
                    text = block.get("thinking") or ""
                    parts.append(f"\n[thinking]\n{text[:1000]}")

        # Token usage if available
        usage = message.get("usage") or {}
        if usage:
            inp_tok = usage.get("input_tokens") or 0
            out_tok = usage.get("output_tokens") or 0
            parts.append(f"\nTokens: {inp_tok} in / {out_tok} out")

    elif msg_type == "summary":
        parts.append(str(data.get("summary") or ""))

    else:
        # Generic fallback: show the keys
        for k, v in data.items():
            if k in ("type", "uuid", "timestamp"):
                continue
            val_str = str(v)
            if len(val_str) > 300:
                val_str = val_str[:300] + "..."
            parts.append(f"{k}: {val_str}")

    return "\n".join(parts)


def _extract_tool_calls(data: dict) -> str:
    """Comma-separated tool call names for assistant messages."""
    msg_type = data.get("type") or ""
    if msg_type != "assistant":
        return ""
    message = data.get("message") or {}
    content = message.get("content") or []
    if not isinstance(content, list):
        return ""
    names = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "tool_use":
            names.append(block.get("name") or "?")
    return ", ".join(names)


def _extract_timestamp(data: dict) -> str:
    """Extract timestamp string from JSONL line."""
    return data.get("timestamp") or ""


# -- TranscriptPanel ---------------------------------------------------------


class TranscriptPanel(Gtk.Box):
    """Panel that displays a Claude session transcript with search and
    expand/collapse per message.
    """

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        _ensure_css()

        self._reader: TranscriptReader | None = None
        self._session_id: str | None = None
        # Parsed message data for all loaded lines (list of dicts).
        self._messages: list[dict] = []
        # Track which indices are expanded.
        self._expanded: set[int] = set()
        # Search state.
        self._search_text: str = ""
        # Callback to go back to detail view.
        self._on_back: object | None = None

        self._build_ui()

    def _build_ui(self) -> None:
        # Header bar with back button and search toggle.
        self._header = Adw.HeaderBar()
        self._header.set_title_widget(Gtk.Label(label="Transcript"))

        self._back_btn = Gtk.Button(icon_name="go-previous-symbolic")
        self._back_btn.set_tooltip_text("Back to detail")
        self._back_btn.connect("clicked", self._on_back_clicked)
        self._header.pack_start(self._back_btn)

        self._search_toggle = Gtk.ToggleButton(icon_name="system-search-symbolic")
        self._search_toggle.set_tooltip_text("Search transcript")
        self._header.pack_end(self._search_toggle)

        # Scroll-to-bottom button.
        self._scroll_bottom_btn = Gtk.Button(icon_name="go-bottom-symbolic")
        self._scroll_bottom_btn.set_tooltip_text("Scroll to latest message")
        self._scroll_bottom_btn.connect("clicked", self._on_scroll_bottom)
        self._header.pack_end(self._scroll_bottom_btn)

        self.append(self._header)

        # Search bar.
        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_hexpand(True)
        self._search_bar = Gtk.SearchBar()
        self._search_bar.set_child(self._search_entry)
        self._search_bar.connect_entry(self._search_entry)
        self._search_entry.connect("search-changed", self._on_search_changed)
        self._search_toggle.bind_property(
            "active",
            self._search_bar,
            "search-mode-enabled",
            # GObject.BindingFlags.BIDIRECTIONAL -- import at top level
            2,  # BIDIRECTIONAL = 2
        )
        self.append(self._search_bar)

        # Match count label (shown below search bar when searching).
        self._match_label = Gtk.Label(label="")
        self._match_label.add_css_class("match-count-label")
        self._match_label.set_halign(Gtk.Align.START)
        self._match_label.set_margin_start(12)
        self._match_label.set_margin_top(4)
        self._match_label.set_margin_bottom(4)
        self._match_label.set_visible(False)
        self.append(self._match_label)

        # Truncation banner (shown when transcript was tail-loaded).
        self._truncation_banner = Gtk.Label(
            label="Transcript truncated -- showing most recent messages only",
        )
        self._truncation_banner.add_css_class("truncation-banner")
        self._truncation_banner.set_halign(Gtk.Align.FILL)
        self._truncation_banner.set_visible(False)
        self.append(self._truncation_banner)

        # Main content area: a stack with spinner, list, and empty state.
        self._stack = Gtk.Stack()
        self._stack.set_vexpand(True)
        self._stack.set_hexpand(True)

        # Spinner page (loading).
        spinner_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            valign=Gtk.Align.CENTER,
            halign=Gtk.Align.CENTER,
        )
        self._spinner = Adw.Spinner()
        spinner_box.append(self._spinner)
        loading_label = Gtk.Label(label="Loading transcript...")
        loading_label.add_css_class("dim-label")
        loading_label.set_margin_top(12)
        spinner_box.append(loading_label)
        self._stack.add_named(spinner_box, "loading")

        # Empty state page.
        self._empty_status = Adw.StatusPage(
            title="No transcript found",
            icon_name="dialog-information-symbolic",
            description="This session has no transcript file.",
        )
        self._stack.add_named(self._empty_status, "empty")

        # List page.
        list_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vexpand=True,
        )
        self._listbox = Gtk.ListBox()
        self._listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self._listbox.add_css_class("boxed-list")
        self._listbox.connect("row-activated", self._on_row_activated)
        list_scroll.set_child(self._listbox)
        self._scroll_window = list_scroll
        self._stack.add_named(list_scroll, "list")

        self.append(self._stack)

    # -- Public API -----------------------------------------------------------

    def set_on_back(self, callback) -> None:
        """Set callback invoked when the back button is pressed."""
        self._on_back = callback

    def load_transcript(
        self, session_id: str, transcript_path: str | None
    ) -> None:
        """Load a transcript in a background thread.

        Shows a spinner while loading.  On completion, populates the
        message list or shows an empty state.
        """
        self._session_id = session_id
        self._messages.clear()
        self._expanded.clear()
        self._search_text = ""
        self._search_entry.set_text("")
        self._match_label.set_visible(False)
        self._truncation_banner.set_visible(False)

        # Clear existing rows.
        while (child := self._listbox.get_row_at_index(0)) is not None:
            self._listbox.remove(child)

        self._stack.set_visible_child_name("loading")

        def _worker() -> None:
            path = resolve_transcript_path(session_id, transcript_path)
            if path is None:
                GLib.idle_add(self._on_load_done, None, 0, False)
                return
            reader = TranscriptReader(path)
            count = reader.load()
            if count == 0:
                GLib.idle_add(self._on_load_done, None, 0, False)
                return
            # Parse all messages in the background thread to avoid
            # blocking the UI during incremental get_full calls.
            messages = []
            for i in range(count):
                data = reader.get_full(i)
                if data is not None:
                    messages.append(data)
            GLib.idle_add(
                self._on_load_done, messages, count, reader.truncated,
            )

        threading.Thread(target=_worker, daemon=True).start()

    def clear(self) -> None:
        """Clear the transcript view."""
        self._messages.clear()
        self._expanded.clear()
        self._reader = None
        self._session_id = None
        while (child := self._listbox.get_row_at_index(0)) is not None:
            self._listbox.remove(child)
        self._stack.set_visible_child_name("empty")
        self._truncation_banner.set_visible(False)
        self._match_label.set_visible(False)

    # -- Private: load completion (main thread) -------------------------------

    def _on_load_done(
        self,
        messages: list[dict] | None,
        count: int,
        truncated: bool,
    ) -> bool:
        """Called on the main thread when background loading finishes."""
        if messages is None or len(messages) == 0:
            self._stack.set_visible_child_name("empty")
            return False

        self._messages = messages
        self._truncation_banner.set_visible(truncated)

        self._populate_list()
        self._stack.set_visible_child_name("list")

        # Scroll to the bottom after the list is populated.
        # Use idle_add to ensure the list has been laid out.
        GLib.idle_add(self._scroll_to_bottom)
        return False

    def _populate_list(self) -> None:
        """Build all list rows from self._messages."""
        while (child := self._listbox.get_row_at_index(0)) is not None:
            self._listbox.remove(child)

        for idx, data in enumerate(self._messages):
            row = self._build_row(idx, data)
            self._listbox.append(row)

        # Apply filter if search is active.
        if self._search_text:
            self._listbox.set_filter_func(self._filter_func)
        else:
            self._listbox.set_filter_func(None)

    def _build_row(self, idx: int, data: dict) -> Gtk.ListBoxRow:
        """Build a single collapsed or expanded row for the given message."""
        role = _extract_role(data)
        summary = _extract_summary(data)
        timestamp = _extract_timestamp(data)
        css_class = _ROLE_CSS.get(role, "system-message")
        is_expanded = idx in self._expanded

        if is_expanded:
            return self._build_expanded_row(idx, data, role, timestamp, css_class)
        else:
            return self._build_collapsed_row(idx, role, summary, timestamp, css_class)

    def _build_collapsed_row(
        self,
        idx: int,
        role: str,
        summary: str,
        timestamp: str,
        css_class: str,
    ) -> Gtk.ListBoxRow:
        """Build a single-line collapsed row."""
        box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
            margin_top=6,
            margin_bottom=6,
            margin_start=12,
            margin_end=12,
        )

        # Role indicator.
        role_label = Gtk.Label(label=f"[{role}]")
        role_label.add_css_class(css_class)
        role_label.set_xalign(0)
        role_label.set_width_chars(12)
        box.append(role_label)

        # Summary text (ellipsized).
        summary_label = Gtk.Label(label=summary)
        summary_label.set_hexpand(True)
        summary_label.set_xalign(0)
        summary_label.set_ellipsize(3)  # Pango.EllipsizeMode.END = 3
        summary_label.set_single_line_mode(True)
        box.append(summary_label)

        # Timestamp on the right.
        if timestamp:
            # Show only the time portion if it looks like an ISO timestamp.
            display_ts = timestamp
            if "T" in timestamp:
                display_ts = timestamp.split("T")[1][:8]
            ts_label = Gtk.Label(label=display_ts)
            ts_label.add_css_class("timestamp-label")
            ts_label.set_halign(Gtk.Align.END)
            box.append(ts_label)

        row = Gtk.ListBoxRow()
        row.set_child(box)
        row.set_activatable(True)
        # Stash the index for expand/collapse.
        row._msg_index = idx  # type: ignore[attr-defined]
        return row

    def _build_expanded_row(
        self,
        idx: int,
        data: dict,
        role: str,
        timestamp: str,
        css_class: str,
    ) -> Gtk.ListBoxRow:
        """Build an expanded row with full message content."""
        outer = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=4,
            margin_top=8,
            margin_bottom=8,
            margin_start=12,
            margin_end=12,
        )

        # Header: role + timestamp.
        header = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
        )
        role_label = Gtk.Label(label=f"[{role}]")
        role_label.add_css_class(css_class)
        role_label.set_xalign(0)
        header.append(role_label)

        if timestamp:
            ts_label = Gtk.Label(label=timestamp)
            ts_label.add_css_class("timestamp-label")
            ts_label.set_hexpand(True)
            ts_label.set_halign(Gtk.Align.END)
            header.append(ts_label)

        outer.append(header)

        # Tool calls badge for assistant messages.
        tool_calls = _extract_tool_calls(data)
        if tool_calls:
            tool_label = Gtk.Label(label=f"Tools: {tool_calls}")
            tool_label.add_css_class("tool-label")
            tool_label.set_xalign(0)
            tool_label.set_wrap(True)
            tool_label.set_margin_top(2)
            outer.append(tool_label)

        # Full content in a read-only TextView.
        full_content = _extract_full_content(data)
        text_view = Gtk.TextView()
        text_view.set_editable(False)
        text_view.set_cursor_visible(False)
        text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        text_view.add_css_class("message-content")
        text_view.get_buffer().set_text(full_content)
        # Limit height for very long messages to keep scrolling manageable.
        # A ScrolledWindow with max_content_height caps the per-message height.
        content_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            max_content_height=400,
            propagate_natural_height=True,
        )
        content_scroll.set_child(text_view)
        content_scroll.set_margin_top(4)
        outer.append(content_scroll)

        row = Gtk.ListBoxRow()
        row.set_child(outer)
        row.set_activatable(True)
        row._msg_index = idx  # type: ignore[attr-defined]
        return row

    # -- Expand / collapse ----------------------------------------------------

    def _on_row_activated(
        self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow
    ) -> None:
        """Toggle expanded state when a row is clicked."""
        idx = row._msg_index  # type: ignore[attr-defined]
        if idx in self._expanded:
            self._expanded.discard(idx)
        else:
            self._expanded.add(idx)

        # Rebuild just this row: remove and re-insert at the same position.
        pos = row.get_index()
        self._listbox.remove(row)
        new_row = self._build_row(idx, self._messages[idx])
        # Insert at the correct position.
        self._listbox.insert(new_row, pos)

    # -- Search ---------------------------------------------------------------

    def _on_search_changed(self, entry: Gtk.SearchEntry) -> None:
        """Filter messages by search text."""
        self._search_text = entry.get_text().strip().lower()
        if self._search_text:
            self._listbox.set_filter_func(self._filter_func)
            # Count matches.
            count = sum(1 for m in self._messages if self._matches(m))
            self._match_label.set_label(
                f"{count} / {len(self._messages)} messages"
            )
            self._match_label.set_visible(True)
        else:
            self._listbox.set_filter_func(None)
            self._match_label.set_visible(False)

    def _filter_func(self, row: Gtk.ListBoxRow) -> bool:
        """Return True if the row matches the current search text."""
        if not self._search_text:
            return True
        idx = row._msg_index  # type: ignore[attr-defined]
        if 0 <= idx < len(self._messages):
            return self._matches(self._messages[idx])
        return False

    def _matches(self, data: dict) -> bool:
        """Check if a message dict matches the search text."""
        needle = self._search_text
        # Check summary.
        if needle in _extract_summary(data).lower():
            return True
        # Check role.
        if needle in _extract_role(data).lower():
            return True
        # Check full content (could be expensive for many messages).
        if needle in _extract_full_content(data).lower():
            return True
        return False

    # -- Navigation -----------------------------------------------------------

    def _on_back_clicked(self, _button: Gtk.Button) -> None:
        """Go back to the detail view."""
        if self._on_back is not None:
            self._on_back()

    def _on_scroll_bottom(self, _button: Gtk.Button) -> None:
        """Scroll to the last message."""
        self._scroll_to_bottom()

    def _scroll_to_bottom(self) -> bool:
        """Scroll the list to the last row. Returns False for idle_add."""
        adj = self._scroll_window.get_vadjustment()
        if adj is not None:
            adj.set_value(adj.get_upper())
        return False
