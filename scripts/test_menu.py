#!/usr/bin/env python3
"""Minimal reproduction of the MenuButton-in-NavigationSplitView hierarchy.

Tests whether Gtk.MenuButton popover works inside:
  Adw.ApplicationWindow
    > Adw.ToastOverlay
      > Adw.NavigationSplitView
        > content: Adw.NavigationPage
          > Adw.ToolbarView
            > Adw.HeaderBar
              > Gtk.MenuButton

Two approaches are tested (toggle via --approach flag):
  A: btn.set_menu_model(menu)          -- GTK auto-creates PopoverMenu
  B: btn.set_popover(PopoverMenu)      -- explicit PopoverMenu (current app code)

Usage:
  ./scripts/test_menu.py            # default: approach B
  ./scripts/test_menu.py --approach A
  ./scripts/test_menu.py --approach B
"""

from __future__ import annotations

import argparse
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402


def _build_menu_model() -> Gio.Menu:
    """Build a simple Gio.Menu with test items."""
    menu = Gio.Menu()

    section1 = Gio.Menu()
    section1.append("Test Item One", "win.test-one")
    section1.append("Test Item Two", "win.test-two")
    menu.append_section(None, section1)

    section2 = Gio.Menu()
    section2.append("Test Item Three", "win.test-three")
    menu.append_section(None, section2)

    return menu


class TestWindow(Adw.ApplicationWindow):
    """Reproduces the exact widget hierarchy from OverviewWindow."""

    def __init__(self, approach: str, **kwargs) -> None:
        super().__init__(default_width=960, default_height=640, **kwargs)
        self._approach = approach
        self._build_ui()
        self._register_actions()

    def _build_ui(self) -> None:
        # -- Sidebar (matches OverviewWindow) --
        sidebar_header = Adw.HeaderBar()
        sidebar_header.set_title_widget(Gtk.Label(label="Sessions"))

        sidebar_toolbar = Adw.ToolbarView()
        sidebar_toolbar.add_top_bar(sidebar_header)
        sidebar_toolbar.set_content(
            Adw.StatusPage(title="Sidebar content", icon_name="folder-symbolic"),
        )

        sidebar_page = Adw.NavigationPage(
            title="Sessions",
            child=sidebar_toolbar,
        )

        # -- Content (matches OverviewWindow) --
        content_header = Adw.HeaderBar()

        # Build menu and attach to MenuButton using the chosen approach.
        menu_model = _build_menu_model()
        menu_btn = Gtk.MenuButton(
            icon_name="open-menu-symbolic",
            tooltip_text="Main menu",
            primary=True,
        )

        if self._approach == "A":
            # Approach A: let GTK create the PopoverMenu internally.
            menu_btn.set_menu_model(menu_model)
            print(f"[setup] Approach A: set_menu_model() on MenuButton")
        else:
            # Approach B: explicit PopoverMenu (matches current app code).
            popover = Gtk.PopoverMenu.new_from_model(menu_model)
            menu_btn.set_popover(popover)
            print(f"[setup] Approach B: explicit PopoverMenu + set_popover()")

        content_header.pack_end(menu_btn)

        content_toolbar = Adw.ToolbarView()
        content_toolbar.add_top_bar(content_header)
        content_toolbar.set_content(
            Adw.StatusPage(
                title="Content area",
                description=f"MenuButton approach: {self._approach}",
                icon_name="dialog-information-symbolic",
            ),
        )

        content_page = Adw.NavigationPage(
            title="Overview",
            child=content_toolbar,
        )

        # -- NavigationSplitView (matches OverviewWindow) --
        split_view = Adw.NavigationSplitView(
            sidebar=sidebar_page,
            content=content_page,
            min_sidebar_width=280,
            max_sidebar_width=400,
            sidebar_width_fraction=0.33,
        )

        # -- ToastOverlay wrapping split view (matches OverviewWindow) --
        toast_overlay = Adw.ToastOverlay(child=split_view)

        # -- Responsive breakpoint (matches OverviewWindow) --
        breakpoint_ = Adw.Breakpoint()
        breakpoint_.set_condition(Adw.BreakpointCondition.parse("max-width: 680sp"))
        breakpoint_.add_setter(split_view, "collapsed", True)
        self.add_breakpoint(breakpoint_)

        self.set_content(toast_overlay)

    def _register_actions(self) -> None:
        """Register win.test-one/two/three actions that print on activation."""
        for name in ("test-one", "test-two", "test-three"):
            action = Gio.SimpleAction(name=name)
            action.connect("activate", self._on_action_activated)
            self.add_action(action)

    @staticmethod
    def _on_action_activated(action: Gio.SimpleAction, _param: GLib.Variant | None) -> None:
        print(f"[action] {action.get_name()} activated")


class TestApp(Adw.Application):
    """Minimal Adw.Application that creates TestWindow."""

    def __init__(self, approach: str) -> None:
        super().__init__(application_id="com.betterclaude.MenuTest")
        self._approach = approach

    def do_activate(self) -> None:
        win = self.props.active_window
        if not win:
            win = TestWindow(approach=self._approach, application=self)
        win.present()


def main() -> None:
    parser = argparse.ArgumentParser(description="Test MenuButton in NavigationSplitView")
    parser.add_argument(
        "--approach",
        choices=["A", "B"],
        default="B",
        help="A = set_menu_model(), B = explicit PopoverMenu (default: B)",
    )
    args = parser.parse_args()

    print(f"[info] Running with approach {args.approach}")
    print(f"[info] GTK {Gtk.get_major_version()}.{Gtk.get_minor_version()}.{Gtk.get_micro_version()}")
    print(f"[info] libadwaita {Adw.get_major_version()}.{Adw.get_minor_version()}.{Adw.get_micro_version()}")

    app = TestApp(approach=args.approach)
    app.run([])


if __name__ == "__main__":
    main()
