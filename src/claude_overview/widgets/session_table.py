"""Session table widget -- DataTable with checkbox selection and status coloring.

Displays discovered Claude sessions in a row-cursor DataTable. Each row is
keyed by the session UUID so that selection state survives refresh cycles.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from rich.text import Text
from textual.binding import Binding
from textual.widgets import DataTable

from claude_overview.state.schema import EffectiveStatus

# ---------------------------------------------------------------------------
# Column definitions (label, key, content_type hint)
# ---------------------------------------------------------------------------

_COLUMNS: list[tuple[str, str]] = [
    ("", "select"),          # checkbox column -- no header text
    ("ID", "id"),
    ("Status", "status"),
    ("PID", "pid"),
    ("Directory", "directory"),
    ("Branch", "branch"),
    ("Launcher", "launcher"),
    ("Age", "age"),
]

# Status -> Rich style mapping for the status cell.
_STATUS_STYLES: dict[EffectiveStatus, str] = {
    EffectiveStatus.RUNNING: "bold green",
    EffectiveStatus.STALE: "bold yellow",
    EffectiveStatus.PAUSED: "bold blue",
    EffectiveStatus.ENDED: "dim",
    EffectiveStatus.UNMANAGED: "italic white",
}

_HOME_PREFIX = str(Path.home())


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def shorten_path(path: str) -> str:
    """Replace the user's home directory prefix with ~ for compact display."""
    if path == _HOME_PREFIX:
        return "~"
    if path.startswith(_HOME_PREFIX + "/"):
        return "~" + path[len(_HOME_PREFIX):]
    return path


def format_age(created_at: str) -> str:
    """Convert an ISO 8601 timestamp to a human-friendly relative age.

    Returns strings like "10m", "2h", "1d", "3w", "2mo", "1y".
    Returns "?" if the timestamp cannot be parsed.
    """
    if not created_at:
        return "?"
    try:
        # Support both timezone-aware and naive ISO timestamps.
        ts = datetime.fromisoformat(created_at)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - ts
    except (ValueError, TypeError):
        return "?"

    total_seconds = int(delta.total_seconds())
    if total_seconds < 0:
        return "0s"

    minutes = total_seconds // 60
    hours = total_seconds // 3600
    days = total_seconds // 86400
    weeks = days // 7
    months = days // 30
    years = days // 365

    if years >= 1:
        return f"{years}y"
    if months >= 1:
        return f"{months}mo"
    if weeks >= 1:
        return f"{weeks}w"
    if days >= 1:
        return f"{days}d"
    if hours >= 1:
        return f"{hours}h"
    if minutes >= 1:
        return f"{minutes}m"
    return f"{total_seconds}s"


def _checkbox(selected: bool) -> Text:
    """Render a Rich Text checkbox that retains its style under the cursor.

    We use Text objects so that cursor_foreground_priority = "renderable"
    preserves the checkbox appearance when the row is highlighted.
    """
    if selected:
        return Text("[x]", style="bold cyan")
    return Text("[ ]", style="dim")


def _status_text(status: EffectiveStatus) -> Text:
    """Render a status value as a Rich Text with the appropriate color."""
    style = _STATUS_STYLES.get(status, "")
    return Text(status.value, style=style)


# ---------------------------------------------------------------------------
# Widget
# ---------------------------------------------------------------------------


class SessionTable(DataTable):
    """DataTable showing Claude sessions with checkbox selection."""

    BINDINGS = [
        Binding("space", "toggle_row_selection", "Toggle", show=False),
        Binding("ctrl+a", "select_all", "Select All", show=False),
    ]

    def __init__(self) -> None:
        # Preserve Rich cell colors even when the cursor highlights a row.
        # These must be passed to __init__, not set as class-level attributes,
        # because DataTable.__init__ overwrites them from its own defaults.
        super().__init__(
            cursor_type="row",
            cursor_foreground_priority="renderable",
            cursor_background_priority="renderable",
        )
        # Track selected session UUIDs independent of row ordering.
        self._selected_ids: set[str] = set()

    def on_mount(self) -> None:
        """Set up columns when the widget is mounted."""
        for label, key in _COLUMNS:
            self.add_column(label, key=key)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def refresh_data(
        self,
        rows: list[dict] | None = None,
    ) -> None:
        """Populate the table from a list of session row dicts.

        Each dict should contain keys matching EffectiveStatus plus display
        fields.  If *rows* is None the table is cleared (Phase 2 will supply
        real data).

        Expected dict keys:
            id, status (EffectiveStatus), pid, directory, branch,
            launcher, created_at
        """
        if rows is None:
            self.clear()
            return

        # Build a set of incoming IDs so we can prune stale selections.
        incoming_ids = {r["id"] for r in rows}
        self._selected_ids &= incoming_ids

        # Determine current row keys so we can update in-place or add new rows.
        existing_keys = set(self.rows.keys())

        seen_keys = set()
        for row_data in rows:
            sid = row_data["id"]
            seen_keys.add(sid)
            status: EffectiveStatus = row_data["status"]
            selected = sid in self._selected_ids

            cells = [
                _checkbox(selected),
                Text(sid[:8]),  # truncated UUID for display
                _status_text(status),
                Text(str(row_data.get("pid", ""))),
                Text(shorten_path(row_data.get("directory", ""))),
                Text(row_data.get("branch", "") or ""),
                Text(row_data.get("launcher", "")),
                Text(format_age(row_data.get("created_at", ""))),
            ]

            if sid in existing_keys:
                # Update each cell in-place to preserve cursor position.
                for col_key, cell_value in zip(
                    [k for _, k in _COLUMNS], cells
                ):
                    self.update_cell(sid, col_key, cell_value)
            else:
                self.add_row(*cells, key=sid)

        # Remove rows that are no longer present in the data.
        for old_key in existing_keys - seen_keys:
            self.remove_row(old_key)

    def get_selected_ids(self) -> set[str]:
        """Return the set of session UUIDs that are currently checked."""
        return set(self._selected_ids)

    def toggle_selection(self, row_key: str) -> None:
        """Toggle the checkbox for a single row identified by its UUID key."""
        if row_key in self._selected_ids:
            self._selected_ids.discard(row_key)
        else:
            self._selected_ids.add(row_key)
        selected = row_key in self._selected_ids
        self.update_cell(row_key, "select", _checkbox(selected))

    def invert_selection(self) -> None:
        """Flip the checkbox state for every visible row."""
        for row_key in self.rows:
            # row_key is a RowKey; its .value is the string we passed as key=.
            sid = row_key.value
            if sid in self._selected_ids:
                self._selected_ids.discard(sid)
            else:
                self._selected_ids.add(sid)
            selected = sid in self._selected_ids
            self.update_cell(row_key, "select", _checkbox(selected))

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def action_toggle_row_selection(self) -> None:
        """Toggle the checkbox for the row under the cursor (Space key)."""
        if self.row_count == 0:
            return
        # Use coordinate_to_cell_key to resolve cursor position to a RowKey.
        cell_key = self.coordinate_to_cell_key(self.cursor_coordinate)
        self.toggle_selection(cell_key.row_key.value)

    def action_select_all(self) -> None:
        """Select all visible rows (ctrl+A)."""
        for row_key in self.rows:
            sid = row_key.value
            self._selected_ids.add(sid)
            self.update_cell(row_key, "select", _checkbox(True))
