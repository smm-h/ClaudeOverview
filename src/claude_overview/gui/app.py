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

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from claude_overview.state.discovery import discover_managed_sessions
from claude_overview.state.schema import EffectiveStatus, SessionState


class OverviewWindow(Adw.ApplicationWindow):
    """Primary application window with sidebar + content split."""

    def __init__(self, **kwargs) -> None:
        super().__init__(default_width=960, default_height=640, **kwargs)

        # Session data populated asynchronously by _populate_sessions.
        self._all_rows: list[dict] = []
        self._managed_session_ids: set[str] = set()
        self._managed_pids: set[int] = set()
        self._show_ended: bool = False

        self._build_ui()

    # -- UI construction ------------------------------------------------------

    def _build_ui(self) -> None:
        # Sidebar: header with "+" button + scrollable session list
        sidebar_header = Adw.HeaderBar()
        sidebar_header.set_title_widget(Gtk.Label(label="Sessions"))

        new_session_btn = Gtk.Button(icon_name="list-add-symbolic")
        new_session_btn.set_tooltip_text("New session")
        sidebar_header.pack_start(new_session_btn)

        self._session_list = Gtk.ListBox()
        self._session_list.add_css_class("navigation-sidebar")
        self._session_list.set_selection_mode(Gtk.SelectionMode.SINGLE)

        sidebar_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vexpand=True,
        )
        sidebar_scroll.set_child(self._session_list)

        sidebar_toolbar = Adw.ToolbarView()
        sidebar_toolbar.add_top_bar(sidebar_header)
        sidebar_toolbar.set_content(sidebar_scroll)

        sidebar_page = Adw.NavigationPage(
            title="Sessions",
            child=sidebar_toolbar,
        )

        # Content: header + placeholder status page
        content_header = Adw.HeaderBar()

        status_page = Adw.StatusPage(
            title="Select a session",
            icon_name="dialog-information-symbolic",
        )

        content_toolbar = Adw.ToolbarView()
        content_toolbar.add_top_bar(content_header)
        content_toolbar.set_content(status_page)

        content_page = Adw.NavigationPage(
            title="Overview",
            child=content_toolbar,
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

        self._populate_sessions()

    # -- Session discovery (runs in background thread) -------------------------

    def _populate_sessions(self) -> None:
        """Kick off managed-session discovery in a background thread."""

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
        self._all_rows = rows
        self._managed_session_ids = managed_session_ids
        self._managed_pids = managed_pids

        # Clear existing rows from the list box.
        while (child := self._session_list.get_row_at_index(0)) is not None:
            self._session_list.remove(child)

        home = os.path.expanduser("~")

        for row_dict in rows:
            # Optionally hide ENDED sessions.
            if not self._show_ended and row_dict["status"] is EffectiveStatus.ENDED:
                continue

            action_row = Adw.ActionRow()
            # Stash the row dict for later selection handling.
            action_row._session_row = row_dict  # type: ignore[attr-defined]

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

        return False  # do not reschedule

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
        win.present()


def run_gui() -> None:
    """Create and run the GTK4 application."""
    app = OverviewApp()
    app.run()
