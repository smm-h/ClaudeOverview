"""Main GTK4 application window and entry point.

Builds the top-level Adw.ApplicationWindow with a responsive
sidebar/content split layout using AdwNavigationSplitView.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402


class OverviewWindow(Adw.ApplicationWindow):
    """Primary application window with sidebar + content split."""

    def __init__(self, **kwargs) -> None:
        super().__init__(default_width=960, default_height=640, **kwargs)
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
