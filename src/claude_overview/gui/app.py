"""Main GTK4 application window and entry point.

Builds the top-level Adw.ApplicationWindow with a responsive
sidebar/content split layout using AdwNavigationSplitView.
"""

from __future__ import annotations

import os
import threading
from datetime import datetime, timezone

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, GObject, Gtk  # noqa: E402

from claude_overview.gui.detail_panel import DetailPanel
from claude_overview.state.discovery import (
    _sort_rows,
    discover_managed_sessions,
    discover_unmanaged_sessions,
)
from claude_overview.state.schema import EffectiveStatus, SessionState

# Refresh intervals in seconds.
_MANAGED_REFRESH_INTERVAL = 5
_ORPHAN_SCAN_INTERVAL = 30

# Map EffectiveStatus to (icon_name, css_class).
_STATUS_STYLE: dict[EffectiveStatus, tuple[str, str]] = {
    EffectiveStatus.RUNNING: ("radio-symbolic", "success"),
    EffectiveStatus.PAUSED: ("radio-symbolic", "accent"),
    EffectiveStatus.STALE: ("radio-symbolic", "warning"),
    EffectiveStatus.ENDED: ("radio-symbolic", "dim-label"),
    EffectiveStatus.UNMANAGED: ("radio-mixed-symbolic", "dim-label"),
}


class OverviewWindow(Adw.ApplicationWindow):
    """Primary application window with sidebar + content split."""

    def __init__(self, **kwargs) -> None:
        super().__init__(default_width=960, default_height=640, **kwargs)

        # Session data populated asynchronously by _populate_sessions.
        self._all_rows: list[dict] = []
        self._managed_session_ids: set[str] = set()
        self._managed_pids: set[int] = set()
        self._show_ended: bool = False

        # Timer source IDs for cancellation.
        self._managed_timer_id: int = 0
        self._orphan_timer_id: int = 0

        # Race guards: prevent overlapping discovery threads.
        self._refresh_in_flight: bool = False
        self._orphan_scan_in_flight: bool = False

        # Track the currently selected session ID for selection preservation.
        self._selected_session_id: str | None = None

        self._build_ui()

    # -- UI construction ------------------------------------------------------

    def _build_ui(self) -> None:
        # Sidebar: header with "+" button, search toggle, ended toggle
        sidebar_header = Adw.HeaderBar()
        sidebar_header.set_title_widget(Gtk.Label(label="Sessions"))

        new_session_btn = Gtk.Button(icon_name="list-add-symbolic")
        new_session_btn.set_tooltip_text("New session")
        sidebar_header.pack_start(new_session_btn)

        # -- Phase 1.7: Ended-sessions toggle button
        self._ended_btn = Gtk.ToggleButton(icon_name="view-more-symbolic")
        self._ended_btn.set_tooltip_text("Show ended sessions")
        self._ended_btn.connect("toggled", self._on_ended_toggled)
        sidebar_header.pack_end(self._ended_btn)

        # -- Phase 1.6: Search toggle button
        self._search_btn = Gtk.ToggleButton(icon_name="system-search-symbolic")
        self._search_btn.set_tooltip_text("Search sessions")
        sidebar_header.pack_end(self._search_btn)

        # -- Phase 1.6: Search bar + entry
        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_hexpand(True)
        self._search_bar = Gtk.SearchBar()
        self._search_bar.set_child(self._search_entry)
        self._search_bar.connect_entry(self._search_entry)
        self._search_entry.connect("search-changed", self._on_search_changed)
        # Bidirectional binding between toggle button and search bar mode.
        self._search_btn.bind_property(
            "active",
            self._search_bar,
            "search-mode-enabled",
            GObject.BindingFlags.BIDIRECTIONAL,
        )

        # Session list box
        self._session_list = Gtk.ListBox()
        self._session_list.add_css_class("navigation-sidebar")
        self._session_list.set_selection_mode(Gtk.SelectionMode.SINGLE)

        sidebar_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vexpand=True,
        )
        sidebar_scroll.set_child(self._session_list)

        # Use a vertical box to stack search bar above the scroll window.
        sidebar_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        sidebar_content.append(self._search_bar)
        sidebar_content.append(sidebar_scroll)

        sidebar_toolbar = Adw.ToolbarView()
        sidebar_toolbar.add_top_bar(sidebar_header)
        sidebar_toolbar.set_content(sidebar_content)

        sidebar_page = Adw.NavigationPage(
            title="Sessions",
            child=sidebar_toolbar,
        )

        # Content: header + detail panel (or empty status page)
        content_header = Adw.HeaderBar()

        self._empty_status = Adw.StatusPage(
            title="Select a session",
            icon_name="dialog-information-symbolic",
        )
        self._detail_panel = DetailPanel()

        self._content_toolbar = Adw.ToolbarView()
        self._content_toolbar.add_top_bar(content_header)
        # Default to the empty status page until a session is selected.
        self._content_toolbar.set_content(self._empty_status)

        content_page = Adw.NavigationPage(
            title="Overview",
            child=self._content_toolbar,
        )

        # Split view combining sidebar and content
        self._split_view = Adw.NavigationSplitView(
            sidebar=sidebar_page,
            content=content_page,
        )

        # Toast overlay wraps the split view for future notifications
        self._toast_overlay = Adw.ToastOverlay(child=self._split_view)

        # Responsive breakpoint: collapse sidebar on narrow windows
        breakpoint_ = Adw.Breakpoint()
        breakpoint_.set_condition(Adw.BreakpointCondition.parse("max-width: 680sp"))
        breakpoint_.add_setter(self._split_view, "collapsed", True)
        self.add_breakpoint(breakpoint_)

        self.set_content(self._toast_overlay)

        # Typing anywhere in the window activates the search bar.
        self._search_bar.set_key_capture_widget(self)

        # -- Phase 1.6: Ctrl+F keyboard shortcut for search toggle
        toggle_search_action = Gio.SimpleAction(name="toggle-search")
        toggle_search_action.connect("activate", self._on_toggle_search)
        self.add_action(toggle_search_action)

        # M4: Empty-state placeholder shown when list has no visible rows.
        placeholder = Adw.StatusPage(
            title="No sessions",
            description="Use the + button to create one",
            icon_name="info-symbolic",
        )
        self._session_list.set_placeholder(placeholder)

        # Phase 2: connect selection to detail panel.
        self._session_list.connect("row-selected", self._on_session_selected)

        self._populate_sessions()
        self._start_timers()

        # M1: Cancel timers when the window is destroyed.
        self.connect("destroy", self._on_window_destroy)

    # -- Phase 1.6: Search action callback ------------------------------------

    def _on_toggle_search(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        """Toggle the search bar open/closed via Ctrl+F."""
        self._search_btn.set_active(not self._search_btn.get_active())

    # -- Phase 2: Session selection -> detail panel -----------------------------

    def _on_session_selected(
        self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None
    ) -> None:
        """Show the detail panel for the selected session, or the empty page."""
        if row is None:
            self._selected_session_id = None
            self._detail_panel.clear()
            self._content_toolbar.set_content(self._empty_status)
            return

        child = row.get_child()
        row_dict = child._session_row  # type: ignore[union-attr]
        self._selected_session_id = row_dict["id"]
        self._detail_panel.show_session(row_dict)
        self._content_toolbar.set_content(self._detail_panel)

    # -- M1: Timer cleanup on window close -------------------------------------

    def _on_window_destroy(self, _widget: Gtk.Widget) -> None:
        """Cancel periodic timers so callbacks don't fire after teardown."""
        if self._managed_timer_id:
            GLib.source_remove(self._managed_timer_id)
            self._managed_timer_id = 0
        if self._orphan_timer_id:
            GLib.source_remove(self._orphan_timer_id)
            self._orphan_timer_id = 0

    # -- Phase 1.4: Status icon factory ---------------------------------------

    @staticmethod
    def _status_icon(status: EffectiveStatus) -> Gtk.Image:
        """Return a colored symbolic icon representing the session status."""
        icon_name, css_class = _STATUS_STYLE.get(
            status, ("radio-symbolic", "dim-label")
        )
        image = Gtk.Image.new_from_icon_name(icon_name)
        image.add_css_class(css_class)
        return image

    # -- Phase 1.5: Periodic timers -------------------------------------------

    def _start_timers(self) -> None:
        """Set up periodic refresh timers for managed and orphan scanning."""
        self._managed_timer_id = GLib.timeout_add_seconds(
            _MANAGED_REFRESH_INTERVAL, self._on_managed_timer
        )
        self._orphan_timer_id = GLib.timeout_add_seconds(
            _ORPHAN_SCAN_INTERVAL, self._on_orphan_timer
        )

    def _on_managed_timer(self) -> bool:
        """Timer callback: re-discover managed sessions every N seconds."""
        self._populate_sessions()
        return True  # keep the timer alive

    def _on_orphan_timer(self) -> bool:
        """Timer callback: scan for orphan/unmanaged sessions periodically."""
        self._scan_orphans()
        return True  # keep the timer alive

    def _scan_orphans(self) -> None:
        """Spawn a background thread to discover unmanaged sessions."""
        if self._orphan_scan_in_flight:
            return
        self._orphan_scan_in_flight = True

        # Snapshot current managed sets so the thread reads consistent data.
        sids = self._managed_session_ids.copy()
        pids = self._managed_pids.copy()

        def _discover() -> None:
            unmanaged = discover_unmanaged_sessions(sids, pids)
            GLib.idle_add(self._on_orphans_discovered, unmanaged)

        threading.Thread(target=_discover, daemon=True).start()

    def _on_orphans_discovered(self, unmanaged_rows: list[dict]) -> bool:
        """Merge newly-discovered unmanaged rows into the session list.

        Replaces any existing UNMANAGED rows, re-sorts, and rebuilds.
        Returns False so GLib.idle_add does not reschedule.
        """
        self._orphan_scan_in_flight = False
        # Strip old unmanaged rows and append new ones.
        managed = [
            r for r in self._all_rows if r["status"] is not EffectiveStatus.UNMANAGED
        ]
        self._all_rows = managed + unmanaged_rows
        _sort_rows(self._all_rows)
        self._rebuild_list()
        return False

    # -- Session discovery (runs in background thread) -------------------------

    def _populate_sessions(self) -> None:
        """Kick off managed-session discovery in a background thread."""
        if self._refresh_in_flight:
            return
        self._refresh_in_flight = True

        def _discover() -> None:
            rows, sids, pids = discover_managed_sessions()
            # Hand results back to the GTK main thread.
            GLib.idle_add(self._on_sessions_discovered, rows, sids, pids)

        thread = threading.Thread(target=_discover, daemon=True)
        thread.start()

    def _on_sessions_discovered(
        self,
        rows: list[dict],
        managed_session_ids: set[str],
        managed_pids: set[int],
    ) -> bool:
        """Callback invoked on the main thread with discovery results.

        Returns False so GLib.idle_add does not reschedule.
        """
        self._refresh_in_flight = False
        self._managed_session_ids = managed_session_ids
        self._managed_pids = managed_pids

        # Preserve any existing unmanaged rows (they come from orphan scans).
        unmanaged = [
            r for r in self._all_rows if r["status"] is EffectiveStatus.UNMANAGED
        ]
        self._all_rows = rows + unmanaged
        _sort_rows(self._all_rows)
        self._rebuild_list()
        return False  # do not reschedule

    # -- List rebuilding (shared by discovery + orphan callbacks) ---------------

    def _rebuild_list(self) -> None:
        """Clear and repopulate the session list box from _all_rows.

        Filtering (search + ended toggle) is handled by the GtkListBox
        filter function, so all rows are added unconditionally here.
        """
        # Clear existing rows.
        while (child := self._session_list.get_row_at_index(0)) is not None:
            self._session_list.remove(child)

        home = os.path.expanduser("~")

        for row_dict in self._all_rows:
            action_row = Adw.ActionRow()
            # Stash the row dict for filter/selection handling.
            action_row._session_row = row_dict  # type: ignore[attr-defined]

            # -- Phase 1.4: status icon prefix
            action_row.add_prefix(self._status_icon(row_dict["status"]))

            # -- Title: prefer claude.name > repo_shorthand > dir basename > id[:8]
            state: SessionState | None = row_dict.get("state")
            title = None
            if state is not None:
                if state.claude.name:
                    title = state.claude.name
                elif state.project.repo_shorthand:
                    title = state.project.repo_shorthand
            if not title:
                directory = row_dict.get("directory", "")
                if directory:
                    title = os.path.basename(directory)
            if not title:
                title = row_dict["id"][:8]
            action_row.set_title(title)

            # -- Subtitle: directory (with ~ substitution) + optional branch
            directory = row_dict.get("directory", "")
            display_dir = directory.replace(home, "~", 1) if directory else ""
            branch = row_dict.get("branch")
            subtitle = display_dir
            if branch:
                subtitle = f"{display_dir} @ {branch}" if display_dir else f"@ {branch}"
            action_row.set_subtitle(subtitle)

            # -- Suffix: relative age label, styled dim
            age_text = self._relative_age(row_dict.get("created_at", ""))
            if age_text:
                age_label = Gtk.Label(label=age_text)
                age_label.add_css_class("dim-label")
                action_row.add_suffix(age_label)

            self._session_list.append(action_row)

        # Install (or re-install) the unified filter function.
        self._session_list.set_filter_func(self._filter_func)

        # Preserve selection: re-select the previously selected session if
        # it still exists in the list; otherwise clear the detail panel.
        self._restore_selection()

    # -- Filtering (search + ended toggle) ------------------------------------

    def _filter_func(self, row: Gtk.ListBoxRow) -> bool:
        """Unified filter: hides ended sessions and applies search text."""
        child = row.get_child()
        row_dict = child._session_row  # type: ignore[union-attr]

        # Hide ended sessions when toggle is off.
        if not self._show_ended and row_dict["status"] is EffectiveStatus.ENDED:
            return False

        # Search filter.
        search_text = self._search_entry.get_text().strip().lower()
        if not search_text:
            return True

        return any(
            search_text in (field or "").lower()
            for field in [
                row_dict.get("id", ""),
                row_dict.get("directory", ""),
                row_dict.get("branch", ""),
                row_dict.get("launcher", ""),
                row_dict["status"].value,
                child.get_title(),
            ]
        )

    def _on_search_changed(self, _entry: Gtk.SearchEntry) -> None:
        """Re-run the filter when the search text changes."""
        self._session_list.invalidate_filter()

    def _on_ended_toggled(self, btn: Gtk.ToggleButton) -> None:
        """Show or hide ended sessions when the toggle changes."""
        self._show_ended = btn.get_active()
        self._session_list.invalidate_filter()

    # -- Selection preservation ------------------------------------------------

    def _restore_selection(self) -> None:
        """Re-select the previously selected session after a list rebuild.

        If the session ID is no longer in the list, clear the detail panel.
        """
        if self._selected_session_id is None:
            return

        idx = 0
        while (row := self._session_list.get_row_at_index(idx)) is not None:
            child = row.get_child()
            row_dict = child._session_row  # type: ignore[union-attr]
            if row_dict["id"] == self._selected_session_id:
                self._session_list.select_row(row)
                # Also refresh the detail panel with potentially updated data.
                self._detail_panel.show_session(row_dict)
                return
            idx += 1

        # Previously selected session is gone -- clear detail panel.
        self._selected_session_id = None
        self._detail_panel.clear()
        self._content_toolbar.set_content(self._empty_status)

    # -- Helpers ---------------------------------------------------------------

    @staticmethod
    def _relative_age(iso_timestamp: str) -> str:
        """Convert an ISO 8601 timestamp to a human-readable relative age.

        Returns strings like "just now", "3m ago", "2h ago", "5d ago", "2w ago".
        Returns "" if the timestamp is empty or unparseable.
        """
        if not iso_timestamp:
            return ""
        try:
            dt = datetime.fromisoformat(iso_timestamp)
            # Ensure timezone-aware comparison.
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            delta = datetime.now(timezone.utc) - dt
            seconds = int(delta.total_seconds())
        except (ValueError, TypeError):
            return ""

        if seconds < 60:
            return "just now"
        minutes = seconds // 60
        if minutes < 60:
            return f"{minutes}m ago"
        hours = minutes // 60
        if hours < 24:
            return f"{hours}h ago"
        days = hours // 24
        if days < 7:
            return f"{days}d ago"
        weeks = days // 7
        return f"{weeks}w ago"


class OverviewApp(Adw.Application):
    """Top-level Adw.Application for claude-overview."""

    def __init__(self) -> None:
        super().__init__(application_id="com.betterclaude.Overview")

    def do_activate(self) -> None:
        win = self.props.active_window
        if not win:
            win = OverviewWindow(application=self)

        # L4: Ctrl+Q to quit the application.
        quit_action = Gio.SimpleAction(name="quit")
        quit_action.connect("activate", lambda *_: self.quit())
        self.add_action(quit_action)
        self.set_accels_for_action("app.quit", ["<Control>q"])

        # Register Ctrl+F accelerator for the search toggle action.
        self.set_accels_for_action("win.toggle-search", ["<Control>f"])
        win.present()


def run_gui() -> None:
    """Create and run the GTK4 application."""
    app = OverviewApp()
    # Pass empty argv to avoid leaking CLI subcommands to GApplication.
    app.run([])
