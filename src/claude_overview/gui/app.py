"""Main GTK4 application window and entry point.

Builds the top-level Adw.ApplicationWindow with a responsive
sidebar/content split layout using AdwNavigationSplitView.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from claude_overview.gui import actions as gui_actions  # noqa: E402
from claude_overview.gui.common import build_minimap, relative_age, status_icon  # noqa: E402
from claude_overview.gui.detail_panel import DetailPanel  # noqa: E402
from claude_overview.gui.dialogs import show_new_session_dialog  # noqa: E402
from claude_overview.gui.transcript_panel import TranscriptPanel  # noqa: E402
from claude_overview.state.discovery import (  # noqa: E402
    _sort_rows,
    discover_managed_sessions,
    discover_unmanaged_sessions,
)
from claude_overview.process.tree import find_terminal_ancestor, get_tty_nr  # noqa: E402
from claude_overview.state.schema import EffectiveStatus, SessionState  # noqa: E402

log = logging.getLogger(__name__)

# Refresh intervals in seconds.
_MANAGED_REFRESH_INTERVAL = 5
_ORPHAN_SCAN_INTERVAL = 30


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

        # True until the first managed scan completes; triggers an immediate
        # orphan scan at startup instead of waiting for the 30-second timer.
        self._initial_managed_scan_pending: bool = True

        # Track the currently selected session ID for selection preservation.
        self._selected_session_id: str | None = None

        # Guard: suppresses _on_session_selected while _restore_selection
        # is programmatically re-selecting a row, avoiding a redundant
        # show_session call (the signal handler would call it, then
        # _restore_selection would call it again).
        self._restoring_selection: bool = False

        # Guard: prevent double-clicks on action buttons while an action
        # is running in a background thread.
        self._action_in_flight: bool = False

        # Compositor data cached by _populate_sessions for minimap rendering.
        self._monitors: list[dict] = []
        self._window_list: list[dict] = []
        # Precomputed session_id -> window dict, built once per _rebuild_list
        # cycle by _build_window_assignments to handle PTY-based disambiguation.
        self._window_assignments: dict[str, dict] = {}

        # Selection mode state: when True, rows show checkboxes for
        # multi-select and the content pane shows a bulk action bar.
        self._selection_mode: bool = False
        self._checked_ids: set[str] = set()

        self._build_ui()

    # -- UI construction ------------------------------------------------------

    def _build_ui(self) -> None:
        # Sidebar: header with "+" button and ended toggle
        sidebar_header = Adw.HeaderBar()
        sidebar_header.set_title_widget(Gtk.Label(label="Sessions"))

        new_session_btn = Gtk.Button(icon_name="list-add-symbolic")
        new_session_btn.set_tooltip_text("New session (Ctrl+N)")
        new_session_btn.connect("clicked", self._on_new_session_clicked)
        sidebar_header.pack_start(new_session_btn)

        # -- Phase 1.7: Ended-sessions toggle button
        self._ended_btn = Gtk.ToggleButton(icon_name="view-more-symbolic")
        self._ended_btn.set_tooltip_text("Show ended sessions")
        self._ended_btn.connect("toggled", self._on_ended_toggled)
        sidebar_header.pack_end(self._ended_btn)

        # -- Selection mode toggle button (GNOME-style multi-select)
        self._selection_mode_btn = Gtk.ToggleButton(
            icon_name="object-select-symbolic",
        )
        self._selection_mode_btn.set_tooltip_text("Selection mode")
        self._selection_mode_btn.connect("toggled", self._on_selection_mode_toggled)
        sidebar_header.pack_end(self._selection_mode_btn)

        # Phase 7: Primary menu in the sidebar header bar.
        primary_menu = self._build_primary_menu()
        menu_btn = Gtk.MenuButton(
            icon_name="open-menu-symbolic",
            tooltip_text="Main menu",
            primary=True,
        )
        popover = Gtk.PopoverMenu.new_from_model(primary_menu)
        menu_btn.set_popover(popover)
        sidebar_header.pack_end(menu_btn)

        # -- Phase 1.6: Search entry (always visible in sidebar)
        self._search_entry = Gtk.SearchEntry()
        self._search_entry.set_hexpand(True)
        self._search_entry.set_margin_start(6)
        self._search_entry.set_margin_end(6)
        self._search_entry.set_margin_top(6)
        self._search_entry.connect("search-changed", self._on_search_changed)

        # Session list box
        self._session_list = Gtk.ListBox()

        self._session_list.set_selection_mode(Gtk.SelectionMode.SINGLE)

        sidebar_scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vexpand=True,
        )
        sidebar_scroll.set_child(self._session_list)

        # Use a vertical box to stack search entry above the scroll window.
        sidebar_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        sidebar_content.append(self._search_entry)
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
        self._transcript_panel = TranscriptPanel()
        self._transcript_panel.set_on_back(self._on_transcript_back)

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
            min_sidebar_width=280,
            max_sidebar_width=480,
            sidebar_width_fraction=0.33,
        )

        # Toast overlay wraps the split view for future notifications
        self._toast_overlay = Adw.ToastOverlay(child=self._split_view)

        # Responsive breakpoint: collapse sidebar on narrow windows
        breakpoint_ = Adw.Breakpoint()
        breakpoint_.set_condition(Adw.BreakpointCondition.parse("max-width: 680sp"))
        breakpoint_.add_setter(self._split_view, "collapsed", True)
        self.add_breakpoint(breakpoint_)

        self.set_content(self._toast_overlay)

        # -- Phase 1.6: Ctrl+F keyboard shortcut to focus search entry
        focus_search_action = Gio.SimpleAction(name="toggle-search")
        focus_search_action.connect("activate", self._on_focus_search)
        self.add_action(focus_search_action)

        # M4: Empty-state placeholder shown when list has no visible rows.
        placeholder = Adw.StatusPage(
            title="No sessions",
            description="Use the + button to create one",
            icon_name="info-symbolic",
        )
        self._session_list.set_placeholder(placeholder)

        # Phase 2: connect selection to detail panel.
        self._session_list.connect("row-selected", self._on_session_selected)

        # Phase 3: wire action buttons in the detail panel.
        self._detail_panel.set_on_action(self._on_detail_action)

        # Phase 3: keyboard shortcut actions for session operations.
        for action_name in ("pause-session", "resume-session", "delete-session", "focus-session"):
            action = Gio.SimpleAction(name=action_name)
            action.connect("activate", self._on_shortcut_action, action_name)
            self.add_action(action)

        # Phase 4: new-session action (Ctrl+N).
        new_session_action = Gio.SimpleAction(name="new-session")
        new_session_action.connect("activate", lambda *_: self._on_new_session_clicked(None))
        self.add_action(new_session_action)

        # Phase 7: window actions for primary menu items.
        shortcuts_action = Gio.SimpleAction(name="show-help-overlay")
        shortcuts_action.connect("activate", self._on_show_shortcuts)
        self.add_action(shortcuts_action)

        check_env_action = Gio.SimpleAction(name="check-env")
        check_env_action.connect("activate", self._on_check_env)
        self.add_action(check_env_action)

        about_action = Gio.SimpleAction(name="about")
        about_action.connect("activate", self._on_about)
        self.add_action(about_action)

        # -- Selection mode actions: select-all, exit-selection-mode
        select_all_action = Gio.SimpleAction(name="select-all")
        select_all_action.connect("activate", self._on_select_all)
        self.add_action(select_all_action)

        exit_selection_action = Gio.SimpleAction(name="exit-selection-mode")
        exit_selection_action.connect("activate", self._on_exit_selection_mode)
        self.add_action(exit_selection_action)

        # -- Bulk menu actions (Feature B): pause-all, resume-all, delete-ended
        pause_all_action = Gio.SimpleAction(name="pause-all")
        pause_all_action.connect("activate", self._on_pause_all)
        self.add_action(pause_all_action)

        resume_all_action = Gio.SimpleAction(name="resume-all")
        resume_all_action.connect("activate", self._on_resume_all)
        self.add_action(resume_all_action)

        delete_ended_action = Gio.SimpleAction(name="delete-ended")
        delete_ended_action.connect("activate", self._on_delete_ended)
        self.add_action(delete_ended_action)

        # Phase 3: right-click context menu on session list rows.
        self._setup_context_menu()

        self._populate_sessions()
        self._start_timers()

        # Phase 7.6: check for missing binaries after startup.
        self._check_missing_binaries()

        # M1: Cancel timers when the window is destroyed.
        self.connect("destroy", self._on_window_destroy)

    # -- Phase 7: Primary menu and dialogs ------------------------------------

    def _build_primary_menu(self) -> Gio.Menu:
        """Build the hamburger menu model for the content header bar."""
        menu = Gio.Menu()

        # Bulk actions section.
        bulk_section = Gio.Menu()
        bulk_section.append("Pause All Running", "win.pause-all")
        bulk_section.append("Resume All Paused", "win.resume-all")
        bulk_section.append("Delete All Ended", "win.delete-ended")
        menu.append_section(None, bulk_section)

        # General section.
        general_section = Gio.Menu()
        general_section.append("Keyboard Shortcuts", "win.show-help-overlay")
        general_section.append("Check Environment", "win.check-env")
        general_section.append("About", "win.about")
        menu.append_section(None, general_section)

        return menu

    def _on_show_shortcuts(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        """Open the keyboard shortcuts dialog."""
        dialog = Adw.ShortcutsDialog()

        # General section.
        general_section = Adw.ShortcutsSection(title="General")
        for title, accel in [
            ("New session", "<Control>n"),
            ("Search sessions", "<Control>f"),
            ("Select all", "<Control>a"),
            ("Exit selection mode", "Escape"),
            ("Keyboard shortcuts", "<Control>question"),
            ("Quit", "<Control>q"),
        ]:
            general_section.add(Adw.ShortcutsItem(
                title=title, accelerator=accel,
            ))

        # Session section.
        session_section = Adw.ShortcutsSection(title="Session")
        for title, accel in [
            ("Pause", "<Control>p"),
            ("Resume", "<Control>r"),
            ("Focus terminal", "<Control>g"),
            ("Delete", "<Control>Delete"),
        ]:
            session_section.add(Adw.ShortcutsItem(
                title=title, accelerator=accel,
            ))

        dialog.add(general_section)
        dialog.add(session_section)
        dialog.present(self)

    def _on_about(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        """Open the About dialog."""
        dialog = Adw.AboutDialog(
            application_name="Claude Overview",
            application_icon="utilities-terminal-symbolic",
            developer_name="SMMH",
            version="0.1.0",
            website="https://github.com/smm-h/claude-overview",
            issue_url="https://github.com/smm-h/claude-overview/issues",
            license_type=Gtk.License.MIT_X11,
        )
        dialog.present(self)

    def _on_check_env(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        """Run health checks in a background thread and show results."""

        def _worker() -> None:
            from claude_overview.check import (
                _check_binary,
                _check_compositor_extension,
                _check_mutter_display_config,
                _check_orphaned_pid_files,
                _check_sessions_dir,
                _check_stale_sessions,
            )

            checks = [
                _check_sessions_dir(),
                _check_binary("claude", "Claude CLI"),
                _check_binary("ptyxis", "Terminal emulator"),
                _check_compositor_extension(),
                _check_mutter_display_config(),
                _check_stale_sessions(),
                _check_orphaned_pid_files(),
            ]
            GLib.idle_add(self._show_check_env_results, checks)

        threading.Thread(target=_worker, daemon=True).start()

    def _show_check_env_results(
        self, checks: list[tuple[str, str, str]]
    ) -> bool:
        """Show health check results in an alert dialog (main thread)."""
        # Icon name and CSS class for each check level.
        _LEVEL_STYLE: dict[str, tuple[str, str]] = {
            "OK": ("emblem-ok-symbolic", "success"),
            "WARN": ("dialog-warning-symbolic", "warning"),
            "FAIL": ("dialog-error-symbolic", "error"),
        }

        listbox = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        listbox.add_css_class("boxed-list")

        for level, title, subtitle in checks:
            icon_name, css_class = _LEVEL_STYLE.get(
                level, ("dialog-information-symbolic", "")
            )
            icon = Gtk.Image.new_from_icon_name(icon_name)
            icon.add_css_class(css_class)

            row = Adw.ActionRow(title=title, subtitle=subtitle)
            row.add_prefix(icon)
            listbox.append(row)

        dialog = Adw.AlertDialog(heading="Environment Check")
        dialog.set_extra_child(listbox)
        dialog.add_response("close", "Close")
        dialog.set_default_response("close")
        dialog.set_close_response("close")
        dialog.choose(self, None, None)
        return False

    def _check_missing_binaries(self) -> None:
        """Check for missing binaries in a background thread after startup."""

        def _worker() -> None:
            missing: list[str] = []
            if shutil.which("claude") is None:
                missing.append("claude")
            if shutil.which("ptyxis") is None:
                missing.append("ptyxis")
            if missing:
                msg = "Missing binary: " + ", ".join(missing)
                GLib.idle_add(self._show_toast, msg)

        threading.Thread(target=_worker, daemon=True).start()

    # -- Selection mode ---------------------------------------------------------

    def _on_selection_mode_toggled(self, btn: Gtk.ToggleButton) -> None:
        """Enter or exit selection mode when the toggle button changes."""
        if btn.get_active():
            self._selection_mode = True
            self._rebuild_list()
            self._show_bulk_action_bar()
        else:
            self._selection_mode = False
            self._checked_ids.clear()
            self._rebuild_list()
            # Restore content pane to normal state.
            self._content_toolbar.set_content(self._empty_status)

    def _exit_selection_mode(self) -> None:
        """Programmatically leave selection mode (after bulk action, Escape)."""
        self._selection_mode = False
        self._checked_ids.clear()
        # Block the toggled signal to prevent the handler from firing and
        # causing a double rebuild when we programmatically deactivate.
        self._selection_mode_btn.handler_block_by_func(self._on_selection_mode_toggled)
        self._selection_mode_btn.set_active(False)
        self._selection_mode_btn.handler_unblock_by_func(self._on_selection_mode_toggled)
        self._rebuild_list()
        self._content_toolbar.set_content(self._empty_status)

    def _on_exit_selection_mode(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        """Escape key handler: exit selection mode."""
        if self._selection_mode:
            self._exit_selection_mode()

    def _on_select_all(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        """Ctrl+A handler: select all visible sessions."""
        if self._search_entry.has_focus():
            return  # let Ctrl+A select text in search entry
        if not self._selection_mode:
            # Enter selection mode first.
            self._selection_mode_btn.set_active(True)

        # Add all visible (non-filtered) row IDs to _checked_ids.
        idx = 0
        while (row := self._session_list.get_row_at_index(idx)) is not None:
            if self._filter_func(row):
                row_dict = row._session_row  # type: ignore[union-attr]
                self._checked_ids.add(row_dict["id"])
            idx += 1

        # Refresh checkboxes and bulk action bar.
        self._sync_all_checkboxes()
        self._update_bulk_action_bar()

    def _on_row_checkbox_toggled(
        self, check: Gtk.CheckButton, session_id: str
    ) -> None:
        """Handle direct checkbox toggle (keyboard / accessibility)."""
        if check.get_active():
            self._checked_ids.add(session_id)
        else:
            self._checked_ids.discard(session_id)
        self._update_bulk_action_bar()

    def _sync_row_checkbox(self, row: Gtk.ListBoxRow) -> None:
        """Update the checkbox on a single row to match _checked_ids."""
        action_row = row.get_child() if not isinstance(row, Adw.ActionRow) else row
        if not isinstance(action_row, Adw.ActionRow):
            return
        check = getattr(action_row, "_selection_check", None)
        if check is None:
            return
        row_dict = action_row._session_row  # type: ignore[attr-defined]
        sid = row_dict["id"]
        # Block signal to avoid re-entrant toggled handler.
        check.handler_block_by_func(self._on_row_checkbox_toggled)
        check.set_active(sid in self._checked_ids)
        check.handler_unblock_by_func(self._on_row_checkbox_toggled)

    def _sync_all_checkboxes(self) -> None:
        """Sync every visible row's checkbox with _checked_ids."""
        idx = 0
        while (row := self._session_list.get_row_at_index(idx)) is not None:
            self._sync_row_checkbox(row)
            idx += 1

    # -- Bulk action bar (content pane in selection mode) --------------------

    def _show_bulk_action_bar(self) -> None:
        """Replace the content pane with the bulk action widget."""
        self._bulk_action_bar = self._build_bulk_action_bar()
        self._content_toolbar.set_content(self._bulk_action_bar)

    def _build_bulk_action_bar(self) -> Gtk.Box:
        """Build the bulk action bar: count label + action buttons."""
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
            hexpand=True,
            vexpand=True,
        )

        # Count label.
        self._bulk_count_label = Gtk.Label()
        self._bulk_count_label.add_css_class("title-2")
        box.append(self._bulk_count_label)

        # Button row.
        btn_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
            halign=Gtk.Align.CENTER,
        )

        self._bulk_pause_btn = Gtk.Button(label="Pause")
        self._bulk_pause_btn.add_css_class("suggested-action")
        self._bulk_pause_btn.connect("clicked", self._on_bulk_pause)
        btn_box.append(self._bulk_pause_btn)

        self._bulk_resume_btn = Gtk.Button(label="Resume")
        self._bulk_resume_btn.add_css_class("suggested-action")
        self._bulk_resume_btn.connect("clicked", self._on_bulk_resume)
        btn_box.append(self._bulk_resume_btn)

        self._bulk_delete_btn = Gtk.Button(label="Delete")
        self._bulk_delete_btn.add_css_class("destructive-action")
        self._bulk_delete_btn.connect("clicked", self._on_bulk_delete)
        btn_box.append(self._bulk_delete_btn)

        box.append(btn_box)

        # Select All / Select None row.
        sel_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
            halign=Gtk.Align.CENTER,
        )

        select_all_btn = Gtk.Button(label="Select All")
        select_all_btn.connect("clicked", lambda _: self._on_select_all(None, None))
        sel_box.append(select_all_btn)

        select_none_btn = Gtk.Button(label="Select None")
        select_none_btn.connect("clicked", self._on_select_none)
        sel_box.append(select_none_btn)

        box.append(sel_box)

        self._update_bulk_action_bar()
        return box

    def _update_bulk_action_bar(self) -> None:
        """Refresh the bulk action bar count and button sensitivity."""
        if not hasattr(self, "_bulk_count_label"):
            return

        # Prune checked IDs that no longer exist in the current row set
        # (e.g. sessions deleted or disappeared between refreshes).
        current_ids = {r["id"] for r in self._all_rows}
        self._checked_ids &= current_ids

        n = len(self._checked_ids)
        self._bulk_count_label.set_label(
            f"{n} session{'s' if n != 1 else ''} selected"
        )

        # Determine which statuses the checked sessions have.
        checked_rows = [
            r for r in self._all_rows if r["id"] in self._checked_ids
        ]
        has_running = any(
            r["status"] is EffectiveStatus.RUNNING for r in checked_rows
        )
        has_paused = any(
            r["status"] in (EffectiveStatus.PAUSED, EffectiveStatus.STALE)
            for r in checked_rows
        )

        self._bulk_pause_btn.set_sensitive(has_running)
        self._bulk_resume_btn.set_sensitive(has_paused)
        self._bulk_delete_btn.set_sensitive(n > 0)

    def _on_select_none(self, _btn: Gtk.Button) -> None:
        """Clear all checked sessions."""
        self._checked_ids.clear()
        self._sync_all_checkboxes()
        self._update_bulk_action_bar()

    def _on_bulk_pause(self, _btn: Gtk.Button) -> None:
        """Pause all checked sessions that are RUNNING."""
        ids = {
            r["id"]
            for r in self._all_rows
            if r["id"] in self._checked_ids
            and r["status"] is EffectiveStatus.RUNNING
        }
        if not ids:
            self._show_toast("No running sessions selected.")
            return
        self._exit_selection_mode()
        self._run_action_in_background(gui_actions.pause_sessions, ids)

    def _on_bulk_resume(self, _btn: Gtk.Button) -> None:
        """Resume all checked sessions that are PAUSED or STALE."""
        ids = {
            r["id"]
            for r in self._all_rows
            if r["id"] in self._checked_ids
            and r["status"] in (EffectiveStatus.PAUSED, EffectiveStatus.STALE)
        }
        if not ids:
            self._show_toast("No paused sessions selected.")
            return
        self._exit_selection_mode()
        self._run_action_in_background(gui_actions.resume_sessions, ids)

    def _on_bulk_delete(self, _btn: Gtk.Button) -> None:
        """Delete all checked sessions (with confirmation)."""
        ids = {
            r["id"]
            for r in self._all_rows
            if r["id"] in self._checked_ids
        }
        if not ids:
            self._show_toast("No sessions selected.")
            return
        n = len(ids)
        dialog = Adw.AlertDialog(
            heading="Delete Sessions?",
            body=f"Delete {n} session{'s' if n != 1 else ''}? Running sessions will be killed.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("delete", "Delete")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog._bulk_delete_ids = ids  # type: ignore[attr-defined]
        dialog.choose(self, None, self._on_bulk_delete_response)

    def _on_bulk_delete_response(
        self, dialog: Adw.AlertDialog, result: Gio.AsyncResult
    ) -> None:
        """Handle the bulk delete confirmation dialog response."""
        response = dialog.choose_finish(result)
        if response == "delete":
            ids = dialog._bulk_delete_ids  # type: ignore[attr-defined]
            self._exit_selection_mode()
            self._run_action_in_background(gui_actions.delete_sessions, ids)

    # -- Bulk menu actions (Feature B) --------------------------------------

    def _on_pause_all(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        """Pause all running sessions (kebab menu action)."""
        ids = {
            r["id"]
            for r in self._all_rows
            if r["status"] is EffectiveStatus.RUNNING
        }
        if not ids:
            self._show_toast("No running sessions.")
            return
        n = len(ids)
        dialog = Adw.AlertDialog(
            heading="Pause All Running?",
            body=f"Pause {n} running session{'s' if n != 1 else ''}?",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("pause", "Pause")
        dialog.set_response_appearance("pause", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog._bulk_ids = ids  # type: ignore[attr-defined]
        dialog.choose(self, None, self._on_pause_all_response)

    def _on_pause_all_response(
        self, dialog: Adw.AlertDialog, result: Gio.AsyncResult
    ) -> None:
        response = dialog.choose_finish(result)
        if response == "pause":
            ids = dialog._bulk_ids  # type: ignore[attr-defined]
            self._run_action_in_background(gui_actions.pause_sessions, ids)

    def _on_resume_all(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        """Resume all paused sessions (kebab menu action)."""
        ids = {
            r["id"]
            for r in self._all_rows
            if r["status"] in (EffectiveStatus.PAUSED, EffectiveStatus.STALE)
        }
        if not ids:
            self._show_toast("No paused sessions.")
            return
        n = len(ids)
        dialog = Adw.AlertDialog(
            heading="Resume All Paused?",
            body=f"Resume {n} paused session{'s' if n != 1 else ''}?",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("resume", "Resume")
        dialog.set_response_appearance("resume", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog._bulk_ids = ids  # type: ignore[attr-defined]
        dialog.choose(self, None, self._on_resume_all_response)

    def _on_resume_all_response(
        self, dialog: Adw.AlertDialog, result: Gio.AsyncResult
    ) -> None:
        response = dialog.choose_finish(result)
        if response == "resume":
            ids = dialog._bulk_ids  # type: ignore[attr-defined]
            self._run_action_in_background(gui_actions.resume_sessions, ids)

    def _on_delete_ended(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        """Delete all ended sessions (kebab menu action)."""
        ids = {
            r["id"]
            for r in self._all_rows
            if r["status"] is EffectiveStatus.ENDED
        }
        if not ids:
            self._show_toast("No ended sessions.")
            return
        n = len(ids)
        dialog = Adw.AlertDialog(
            heading="Delete All Ended?",
            body=f"Delete {n} ended session{'s' if n != 1 else ''}?",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("delete", "Delete")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog._bulk_ids = ids  # type: ignore[attr-defined]
        dialog.choose(self, None, self._on_delete_ended_response)

    def _on_delete_ended_response(
        self, dialog: Adw.AlertDialog, result: Gio.AsyncResult
    ) -> None:
        response = dialog.choose_finish(result)
        if response == "delete":
            ids = dialog._bulk_ids  # type: ignore[attr-defined]
            self._run_action_in_background(gui_actions.delete_sessions, ids)

    # -- Phase 1.6: Search action callback ------------------------------------

    def _on_focus_search(
        self, _action: Gio.SimpleAction, _param: GLib.Variant | None
    ) -> None:
        """Focus the search entry via Ctrl+F."""
        self._search_entry.grab_focus()

    # -- Phase 4: New session dialog -------------------------------------------

    def _on_new_session_clicked(self, _btn: Gtk.Button | None) -> None:
        """Open the new-session dialog (triggered by + button or Ctrl+N)."""
        show_new_session_dialog(self, self._on_new_session_result)

    def _on_new_session_result(
        self, cwd: str | None, profile: str | None, flags: str | None
    ) -> None:
        """Handle the result from the new-session dialog.

        If *cwd* is None the user cancelled; otherwise launch in background.
        """
        if cwd is None:
            return
        self._run_action_in_background(
            gui_actions.launch_new_session, cwd, profile, flags,
        )

    # -- Phase 2: Session selection -> detail panel -----------------------------

    def _on_session_selected(
        self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None
    ) -> None:
        """Show the detail panel for the selected session, or the empty page."""
        # Skip when _restore_selection is driving the select_row call --
        # it will call show_session itself after the signal returns.
        if self._restoring_selection:
            return

        # In selection mode, toggle the row's checkbox instead of
        # showing the detail panel.
        if self._selection_mode and row is not None:
            row_dict = row._session_row  # type: ignore[union-attr]
            sid = row_dict["id"]
            if sid in self._checked_ids:
                self._checked_ids.discard(sid)
            else:
                self._checked_ids.add(sid)
            # Update the checkbox widget on this row.
            self._sync_row_checkbox(row)
            self._update_bulk_action_bar()
            return

        if row is None:
            self._selected_session_id = None
            self._detail_panel.clear()
            self._content_toolbar.set_content(self._empty_status)
            return

        row_dict = row._session_row  # type: ignore[union-attr]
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

    # -- Phase 3: Session actions (pause, resume, focus, delete, adopt) -------

    def _on_detail_action(self, action: str, row_dict: dict) -> None:
        """Handle action button clicks from the detail panel."""
        if action == "delete":
            self._confirm_and_delete(row_dict)
        elif action == "adopt":
            self._run_action_in_background(
                gui_actions.adopt_session, row_dict,
            )
        elif action == "pause":
            self._run_action_in_background(
                gui_actions.pause_sessions, {row_dict["id"]},
            )
        elif action == "resume":
            self._run_action_in_background(
                gui_actions.resume_sessions, {row_dict["id"]},
            )
        elif action == "focus":
            pid = row_dict.get("pid")
            if pid is None:
                self._show_toast("Focus: no PID available.")
                return
            self._run_action_in_background(
                gui_actions.focus_session, row_dict["id"], pid,
            )
        elif action == "log":
            self._show_transcript(row_dict)

    def _show_transcript(self, row_dict: dict) -> None:
        """Switch the content pane from detail view to transcript view."""
        session_id = row_dict["id"]
        state: SessionState | None = row_dict.get("state")
        transcript_path = state.claude.transcript_path if state else None
        self._transcript_panel.load_transcript(session_id, transcript_path)
        self._content_toolbar.set_content(self._transcript_panel)

    def _on_transcript_back(self) -> None:
        """Switch back from transcript view to detail view."""
        self._transcript_panel.clear()
        row_dict = self._get_selected_row_dict()
        if row_dict is not None:
            self._detail_panel.show_session(row_dict)
            self._content_toolbar.set_content(self._detail_panel)
        else:
            self._content_toolbar.set_content(self._empty_status)

    def _on_shortcut_action(
        self,
        _action: Gio.SimpleAction,
        _param: GLib.Variant | None,
        action_name: str,
    ) -> None:
        """Handle keyboard shortcut actions by delegating to _on_detail_action."""

        row_dict = self._get_selected_row_dict()
        if row_dict is None:
            return
        # Map shortcut action names to detail panel action names.
        name_map = {
            "pause-session": "pause",
            "resume-session": "resume",
            "delete-session": "delete",
            "focus-session": "focus",
        }
        detail_action = name_map.get(action_name)
        if detail_action:
            self._on_detail_action(detail_action, row_dict)

    def _get_selected_row_dict(self) -> dict | None:
        """Return the row dict for the currently selected session, or None."""
        row = self._session_list.get_selected_row()
        if row is None:
            return None
        return row._session_row  # type: ignore[union-attr]

    def _run_action_in_background(self, func, *args) -> None:
        """Spawn a background thread to run an action function.

        The last positional argument to *func* is always the on_done callback,
        which is injected here to relay results to the main thread.
        Prevents double-clicks via _action_in_flight guard.
        """
        if self._action_in_flight:
            return
        self._action_in_flight = True

        def _on_done(message: str) -> None:
            GLib.idle_add(self._on_action_done, message)

        def _worker() -> None:
            try:
                func(*args, _on_done)
            except Exception as exc:
                log.exception("Action failed: %s", exc)
                GLib.idle_add(self._on_action_done, f"Action failed: {exc}")

        threading.Thread(target=_worker, daemon=True).start()

    def _on_action_done(self, message: str) -> bool:
        """Handle action completion on the main thread.

        Shows a toast, clears the in-flight guard, and refreshes the list.
        Returns False so GLib.idle_add does not reschedule.
        """
        self._action_in_flight = False
        self._show_toast(message)
        self._populate_sessions()
        return False

    def _show_toast(self, message: str) -> None:
        """Show a brief toast notification."""
        toast = Adw.Toast(title=message)
        toast.set_timeout(3)
        self._toast_overlay.add_toast(toast)

    def _confirm_and_delete(self, row_dict: dict) -> None:
        """Show a confirmation dialog before deleting a session."""
        dialog = Adw.AlertDialog(
            heading="Delete Session?",
            body="Running sessions will be killed.",
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("delete", "Delete")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        # Stash the row dict so the response callback can use it.
        dialog._delete_row_dict = row_dict  # type: ignore[attr-defined]
        dialog.choose(self, None, self._on_delete_response)

    def _on_delete_response(
        self,
        dialog: Adw.AlertDialog,
        result: Gio.AsyncResult,
    ) -> None:
        """Handle the delete confirmation dialog response."""
        response = dialog.choose_finish(result)
        if response == "delete":
            row_dict = dialog._delete_row_dict  # type: ignore[attr-defined]
            self._run_action_in_background(
                gui_actions.delete_sessions, {row_dict["id"]},
            )

    # -- Phase 3: Right-click context menu on session list ---------------------

    def _setup_context_menu(self) -> None:
        """Attach a right-click context menu to the session list."""
        # Build the GMenu model.
        menu = Gio.Menu()
        menu.append("Pause", "win.ctx-pause")
        menu.append("Resume", "win.ctx-resume")
        menu.append("Focus", "win.ctx-focus")
        menu.append("Delete", "win.ctx-delete")
        menu.append("Adopt", "win.ctx-adopt")

        # PopoverMenu that shows the context menu.
        self._ctx_popover = Gtk.PopoverMenu.new_from_model(menu)
        self._ctx_popover.set_parent(self._session_list)
        self._ctx_popover.set_has_arrow(False)

        # Register context-menu actions.
        for ctx_name, detail_name in [
            ("ctx-pause", "pause"),
            ("ctx-resume", "resume"),
            ("ctx-focus", "focus"),
            ("ctx-delete", "delete"),
            ("ctx-adopt", "adopt"),
        ]:
            action = Gio.SimpleAction(name=ctx_name)
            action.connect("activate", self._on_ctx_action, detail_name)
            self.add_action(action)

        # GestureClick for right-click (button 3).
        gesture = Gtk.GestureClick(button=3)
        gesture.connect("pressed", self._on_list_right_click)
        self._session_list.add_controller(gesture)

        # Track the row_dict targeted by the context menu.
        self._ctx_row_dict: dict | None = None

    def _on_list_right_click(
        self,
        gesture: Gtk.GestureClick,
        _n_press: int,
        x: float,
        y: float,
    ) -> None:
        """Handle right-click on the session list: select row and show context menu."""
        row = self._session_list.get_row_at_y(int(y))
        if row is None:
            return

        # Select the row under the cursor.
        self._session_list.select_row(row)
        row_dict = row._session_row  # type: ignore[union-attr]
        self._ctx_row_dict = row_dict

        status = row_dict["status"]
        pid = row_dict.get("pid")
        is_managed = status is not EffectiveStatus.UNMANAGED

        # Enable/disable context actions based on session status.
        self._set_action_enabled("ctx-pause", status is EffectiveStatus.RUNNING)
        self._set_action_enabled(
            "ctx-resume",
            status in (EffectiveStatus.PAUSED, EffectiveStatus.STALE),
        )
        self._set_action_enabled(
            "ctx-focus",
            status is EffectiveStatus.RUNNING and pid is not None,
        )
        self._set_action_enabled("ctx-delete", is_managed)
        self._set_action_enabled("ctx-adopt", status is EffectiveStatus.UNMANAGED)

        # Position and show the popover at the click coordinates.
        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1
        self._ctx_popover.set_pointing_to(rect)
        self._ctx_popover.popup()

    def _set_action_enabled(self, action_name: str, enabled: bool) -> None:
        """Enable or disable a window action by name."""
        action = self.lookup_action(action_name)
        if action is not None:
            action.set_enabled(enabled)

    def _on_ctx_action(
        self,
        _action: Gio.SimpleAction,
        _param: GLib.Variant | None,
        detail_name: str,
    ) -> None:
        """Handle context menu action activation."""
        if self._ctx_row_dict is not None:
            self._on_detail_action(detail_name, self._ctx_row_dict)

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
        """Auto-adopt newly-discovered unmanaged sessions.

        Instead of showing unmanaged rows in the sidebar and waiting for
        manual adoption, each orphan is adopted immediately in a background
        thread.  The adopted sessions will appear as managed on the next
        5-second managed refresh cycle.

        Returns False so GLib.idle_add does not reschedule.
        """
        self._orphan_scan_in_flight = False

        if not unmanaged_rows:
            return False

        # Adopt every discovered orphan in a single background thread.
        def _adopt_all() -> None:
            adopted = 0
            for row_dict in unmanaged_rows:
                try:
                    gui_actions.adopt_session(row_dict, lambda _msg: None)
                    adopted += 1
                except Exception:
                    log.exception(
                        "Auto-adopt failed for session %s",
                        row_dict.get("id", "?")[:8],
                    )
            if adopted:
                GLib.idle_add(self._on_auto_adopt_done, adopted)

        threading.Thread(target=_adopt_all, daemon=True).start()
        return False

    def _on_auto_adopt_done(self, count: int) -> bool:
        """Refresh the managed list after auto-adopting orphan sessions.

        Returns False so GLib.idle_add does not reschedule.
        """
        log.info("Auto-adopted %d orphan session(s)", count)
        self._populate_sessions()
        return False

    # -- Session discovery (runs in background thread) -------------------------

    def _populate_sessions(self) -> None:
        """Kick off managed-session discovery in a background thread."""
        if self._refresh_in_flight:
            return
        self._refresh_in_flight = True

        def _discover() -> None:
            rows, sids, pids = discover_managed_sessions()

            # Fetch compositor data for minimap rendering.
            monitors: list[dict] = []
            windows: list[dict] = []
            try:
                from claude_overview.compositor.gnome import GnomeCompositor

                compositor = GnomeCompositor()
                if compositor.is_available():
                    monitors = compositor.get_monitors()
                    windows = compositor.list_windows()
            except Exception:
                # Compositor unavailable -- minimaps will render empty.
                pass

            # Hand results back to the GTK main thread.
            GLib.idle_add(
                self._on_sessions_discovered, rows, sids, pids, monitors, windows,
            )

        thread = threading.Thread(target=_discover, daemon=True)
        thread.start()

    def _on_sessions_discovered(
        self,
        rows: list[dict],
        managed_session_ids: set[str],
        managed_pids: set[int],
        monitors: list[dict],
        windows: list[dict],
    ) -> bool:
        """Callback invoked on the main thread with discovery results.

        Returns False so GLib.idle_add does not reschedule.
        """
        self._refresh_in_flight = False
        self._managed_session_ids = managed_session_ids
        self._managed_pids = managed_pids
        self._monitors = monitors
        self._window_list = windows

        # Preserve any existing unmanaged rows (they come from orphan scans).
        unmanaged = [
            r for r in self._all_rows if r["status"] is EffectiveStatus.UNMANAGED
        ]
        self._all_rows = rows + unmanaged
        _sort_rows(self._all_rows)
        self._rebuild_list()

        # On the first managed scan completion, kick off an immediate orphan
        # scan so unmanaged sessions appear right away instead of waiting
        # for the 30-second timer tick.
        if self._initial_managed_scan_pending:
            self._initial_managed_scan_pending = False
            self._scan_orphans()

        return False  # do not reschedule

    # -- List rebuilding (shared by discovery + orphan callbacks) ---------------

    def _rebuild_list(self) -> None:
        """Clear and repopulate the session list box from _all_rows.

        Filtering (search + ended toggle) is handled by the GtkListBox
        filter function, so all rows are added unconditionally here.
        """
        # Guard against GTK emitting row-selected(None) during removal,
        # which would clear _selected_session_id before _restore_selection
        # gets a chance to use it.
        self._restoring_selection = True

        # Clear existing rows.
        while (child := self._session_list.get_row_at_index(0)) is not None:
            self._session_list.remove(child)

        # Precompute window assignments for all RUNNING sessions so that
        # PTY-based disambiguation can see all sessions at once.
        self._window_assignments = self._build_window_assignments()

        home = os.path.expanduser("~")

        for row_dict in self._all_rows:
            action_row = Adw.ActionRow()
            # Stash the row dict for filter/selection handling.
            action_row._session_row = row_dict  # type: ignore[attr-defined]

            # In selection mode, prepend a checkbox before the status icon.
            if self._selection_mode:
                check = Gtk.CheckButton()
                check.set_active(row_dict["id"] in self._checked_ids)
                # Connect toggled to update _checked_ids directly (for
                # accessibility / keyboard toggle on the checkbox itself).
                check.connect(
                    "toggled",
                    self._on_row_checkbox_toggled,
                    row_dict["id"],
                )
                action_row.add_prefix(check)
                # Stash the checkbox on the row for easy access in
                # _sync_row_checkbox (avoids fragile widget tree walking).
                action_row._selection_check = check  # type: ignore[attr-defined]

            # -- Phase 1.4: status icon prefix
            action_row.add_prefix(status_icon(row_dict["status"]))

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
            age_text = relative_age(row_dict.get("created_at", ""))
            if age_text:
                age_label = Gtk.Label(label=age_text)
                age_label.add_css_class("dim-label")
                action_row.add_suffix(age_label)

            # -- Suffix: minimap (added after age label so it appears rightmost)
            win_rect = self._get_window_rect_for_session(row_dict)
            minimap = build_minimap(self._monitors, win_rect, row_dict["status"])
            action_row.add_suffix(minimap)

            self._session_list.append(action_row)

        # Install (or re-install) the unified filter function.
        self._session_list.set_filter_func(self._filter_func)

        # All rows are back -- drop the guard so _restore_selection's
        # select_row call (and its own guard) works normally.
        self._restoring_selection = False

        # In selection mode, keep the bulk action bar visible and refresh it
        # (timer rebuilds must not clobber the content pane).
        if self._selection_mode:
            if hasattr(self, '_bulk_action_bar') and self._content_toolbar.get_content() is self._bulk_action_bar:
                self._update_bulk_action_bar()
            else:
                self._show_bulk_action_bar()
            return

        # Preserve selection: re-select the previously selected session if
        # it still exists in the list; otherwise clear the detail panel.
        self._restore_selection()

    # -- Minimap helpers --------------------------------------------------------

    def _build_window_assignments(self) -> dict[str, dict]:
        """Precompute session_id -> window dict for all RUNNING sessions.

        Handles the case where multiple sessions share a terminal emulator
        PID (e.g. Ptyxis) by using each session's controlling PTY (tty_nr)
        to create deterministic 1:1 assignments.

        Strategy priority per session:
          1. Stored window_id (compositor stable sequence)
          2. wm_class match (unique per ClaudeOverview-launched session)
          3. PID-based ancestor lookup, with PTY-based disambiguation when
             the ancestor owns multiple windows
        """
        assignments: dict[str, dict] = {}

        if not self._window_list:
            return assignments

        # Index windows by stable sequence ID for fast lookup.
        window_by_id: dict[int, dict] = {w["id"]: w for w in self._window_list}

        # Index windows by owning PID (one PID may own multiple windows).
        window_by_pid: dict[int, list[dict]] = {}
        for w in self._window_list:
            wpid = w.get("pid")
            if wpid:
                window_by_pid.setdefault(wpid, []).append(w)

        # Set of window PIDs for find_terminal_ancestor calls.
        window_pid_set = set(window_by_pid.keys())

        # Collect RUNNING sessions that need PID-based resolution,
        # grouped by their terminal ancestor PID.
        # Key: ancestor_pid, Value: list of (session_id, claude_pid) tuples.
        ancestor_groups: dict[int, list[tuple[str, int]]] = {}

        # Set of already-claimed window IDs (prevent double-assignment).
        claimed_window_ids: set[int] = set()

        for row_dict in self._all_rows:
            if row_dict["status"] is not EffectiveStatus.RUNNING:
                continue

            sid = row_dict["id"]
            pid = row_dict.get("pid")
            if not pid:
                continue

            # Strategy 1: stored window_id.
            state: SessionState | None = row_dict.get("state")
            if state and state.window_id is not None:
                win = window_by_id.get(state.window_id)
                if win:
                    assignments[sid] = win
                    claimed_window_ids.add(win["id"])
                    continue

            # Strategy 2: wm_class match.
            short_id = sid.replace("-", "")[:8]
            expected_wm_class = f"org.betterclaude.Session.s{short_id}"
            wm_match = None
            for w in self._window_list:
                if w.get("wm_class") == expected_wm_class:
                    wm_match = w
                    break
            if wm_match:
                assignments[sid] = wm_match
                claimed_window_ids.add(wm_match["id"])
                continue

            # Strategy 3: PID-based -- defer to ancestor grouping.
            # Direct PID match first.
            if pid in window_pid_set:
                ancestor_pid = pid
            else:
                ancestor_pid = find_terminal_ancestor(pid, window_pid_set)

            if ancestor_pid is not None:
                ancestor_groups.setdefault(ancestor_pid, []).append((sid, pid))

        # Resolve ancestor groups: for each terminal PID, assign its
        # windows to the sessions that descend from it.
        for ancestor_pid, sessions in ancestor_groups.items():
            # Get unclaimed windows for this ancestor.
            all_wins = window_by_pid.get(ancestor_pid, [])
            available_wins = [w for w in all_wins if w["id"] not in claimed_window_ids]

            if not available_wins:
                continue

            if len(sessions) == 1:
                # Only one session -- take the first available window.
                win = available_wins[0]
                assignments[sessions[0][0]] = win
                claimed_window_ids.add(win["id"])
                continue

            if len(available_wins) == 1:
                # Multiple sessions but only one window -- ambiguous.
                # Fall back to title matching, then first match.
                win = available_wins[0]
                for sid, _ in sessions:
                    # Only assign to first; rest get nothing (avoid duplicates).
                    if sid not in assignments:
                        assignments[sid] = win
                        claimed_window_ids.add(win["id"])
                        break
                continue

            # Multiple sessions AND multiple windows: use PTY-based
            # disambiguation. Each Claude process has a different tty_nr
            # (different PTY slave), so sorting by tty_nr and by window
            # stable ID produces a deterministic, distinct assignment.
            sessions_with_tty = [
                (sid, cpid, get_tty_nr(cpid)) for sid, cpid in sessions
            ]
            # Sort sessions by tty_nr (ascending); sessions with tty_nr=0
            # (unreadable) sort first and get lowest-ID windows.
            sessions_with_tty.sort(key=lambda t: t[2])
            # Sort windows by stable sequence ID (ascending).
            available_wins.sort(key=lambda w: w["id"])

            for i, (sid, _, _tty) in enumerate(sessions_with_tty):
                if i < len(available_wins):
                    win = available_wins[i]
                    assignments[sid] = win
                    claimed_window_ids.add(win["id"])

        return assignments

    def _get_window_rect_for_session(self, row_dict: dict) -> dict | None:
        """Return a logical-pixel window rect for a session, or None.

        For RUNNING sessions: uses the precomputed _window_assignments dict
        (built by _build_window_assignments at the start of each rebuild cycle).
        For PAUSED sessions: uses the saved pause_resume geometry.
        For all others: returns None (no window highlight).
        """
        status = row_dict["status"]

        if status is EffectiveStatus.PAUSED:
            state: SessionState | None = row_dict.get("state")
            if state and state.pause_resume and state.pause_resume.geometry:
                geom = state.pause_resume.geometry
                # Saved geometry is in physical pixels. Convert to logical
                # using the saved scale (or 1.0 if absent).
                scale = state.pause_resume.geometry_scale or 1.0
                return {
                    "x": geom.x / scale,
                    "y": geom.y / scale,
                    "width": geom.width / scale,
                    "height": geom.height / scale,
                }
            return None

        if status is not EffectiveStatus.RUNNING:
            return None

        win = self._window_assignments.get(row_dict["id"])
        if win is None:
            return None

        # Window coords are in physical pixels; divide by the monitor scale
        # of the monitor the window center lands on, to get logical coords
        # consistent with the monitor layout.
        wx, wy = win["x"], win["y"]
        ww, wh = win["width"], win["height"]
        cx, cy = wx + ww / 2, wy + wh / 2
        scale = 1.0
        for m in self._monitors:
            ms = m.get("scale", 1.0)
            # Monitor rect is logical; window center is physical -- convert.
            lx, ly = cx / ms, cy / ms
            if (m["x"] <= lx < m["x"] + m["width"]
                    and m["y"] <= ly < m["y"] + m["height"]):
                scale = ms
                break

        return {
            "x": wx / scale,
            "y": wy / scale,
            "width": ww / scale,
            "height": wh / scale,
        }

    # -- Filtering (search + ended toggle) ------------------------------------

    def _filter_func(self, row: Gtk.ListBoxRow) -> bool:
        """Unified filter: hides ended sessions and applies search text."""
        row_dict = row._session_row  # type: ignore[union-attr]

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
                row.get_title(),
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
            row_dict = row._session_row  # type: ignore[union-attr]
            if row_dict["id"] == self._selected_session_id:
                # Suppress the row-selected signal handler to avoid a
                # redundant show_session call.
                self._restoring_selection = True
                self._session_list.select_row(row)
                self._restoring_selection = False
                # Refresh the detail panel with potentially updated data.
                self._detail_panel.show_session(row_dict)
                return
            idx += 1

        # Previously selected session is gone -- clear detail panel.
        self._selected_session_id = None
        self._detail_panel.clear()
        self._content_toolbar.set_content(self._empty_status)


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

        # Register Ctrl+F accelerator to focus the search entry.
        self.set_accels_for_action("win.toggle-search", ["<Control>f"])

        # Phase 4: Ctrl+N for new session.
        self.set_accels_for_action("win.new-session", ["<Control>n"])

        # Phase 3: keyboard shortcuts for session actions.
        self.set_accels_for_action("win.pause-session", ["<Control>p"])
        self.set_accels_for_action("win.resume-session", ["<Control>r"])
        self.set_accels_for_action("win.delete-session", ["<Control>Delete"])
        self.set_accels_for_action("win.focus-session", ["<Control>g"])

        # Phase 7: Ctrl+? to open keyboard shortcuts dialog.
        self.set_accels_for_action("win.show-help-overlay", ["<Control>question"])

        # Selection mode: Ctrl+A to select all, Escape to exit.
        self.set_accels_for_action("win.select-all", ["<Control>a"])
        self.set_accels_for_action("win.exit-selection-mode", ["Escape"])

        win.present()


def run_gui() -> None:
    """Create and run the GTK4 application."""
    app = OverviewApp()
    # Pass empty argv to avoid leaking CLI subcommands to GApplication.
    app.run([])
