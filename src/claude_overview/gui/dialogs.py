"""Dialog helpers for the GTK4 GUI.

Currently provides the new-session dialog (folder picker, profile dropdown,
CLI flags entry) used by the sidebar "+" button and Ctrl+N shortcut.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from claude_overview.state.profile import get_default_profile, read_all_profiles

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gio, Gtk  # noqa: E402


# ---------------------------------------------------------------------------
# Profile scanner
# ---------------------------------------------------------------------------


def _is_valid_claude_profile(path: Path) -> bool:
    """Check whether *path* looks like a real Claude profile directory.

    A valid profile must contain at least one of: ``settings.json``,
    ``credentials.json``, ``.credentials.json``, a ``projects/`` dir,
    or a ``sessions/`` dir.
    """
    markers = (
        path / "settings.json",
        path / "credentials.json",
        path / ".credentials.json",
        path / "projects",
        path / "sessions",
    )
    return any(m.exists() for m in markers)


def _profile_display_name(full_path: str) -> str:
    """Derive a short display name from a full profile path.

    ``~/.claude`` becomes ``claude``; ``~/.claude-work`` becomes
    ``claude-work``, etc.  The leading dot is stripped for cleanliness.
    """
    return Path(full_path).name.lstrip(".")


def _scan_profiles_from_filesystem() -> list[str]:
    """Fallback: scan ~/.claude and ~/.claude-* directories on the filesystem.

    Used when no profiles are registered in the profile store, so existing
    users who haven't set up profiles yet still get a working dropdown.
    """
    home = Path.home()
    profiles: list[str] = []
    base = home / ".claude"
    if base.is_dir() and _is_valid_claude_profile(base):
        profiles.append(str(base))
    for d in sorted(home.glob(".claude-*")):
        if d.is_dir() and _is_valid_claude_profile(d):
            profiles.append(str(d))
    return profiles


def _scan_profiles() -> list[str]:
    """Return a list of validated Claude profile directory paths.

    Prefers profiles registered in the profile store. Falls back to
    filesystem scanning if the store is empty (backward compatibility).
    """
    store_profiles = read_all_profiles()
    if store_profiles:
        return [p.claude_config_dir for p in store_profiles]
    return _scan_profiles_from_filesystem()


# ---------------------------------------------------------------------------
# New-session dialog
# ---------------------------------------------------------------------------


def show_new_session_dialog(
    parent: Adw.ApplicationWindow,
    on_result: Callable[[str | None, str | None, str | None], None],
) -> None:
    """Open an Adw.Dialog for creating a new Claude session.

    When the user clicks Launch, ``on_result(cwd, profile, flags)`` is called.
    When the user cancels (or closes the dialog), ``on_result(None, None, None)``
    is called.

    Parameters
    ----------
    parent:
        The parent window to present the dialog on.
    on_result:
        Callback receiving ``(cwd, profile, flags)`` on launch,
        or ``(None, None, None)`` on cancel.
    """
    dialog = Adw.Dialog()
    dialog.set_title("New Session")
    dialog.set_content_width(500)
    dialog.set_content_height(380)

    # -- Header bar with Launch button
    header = Adw.HeaderBar()

    cancel_btn = Gtk.Button(label="Cancel")
    header.pack_start(cancel_btn)

    launch_btn = Gtk.Button(label="Launch")
    launch_btn.add_css_class("suggested-action")
    header.pack_end(launch_btn)

    # -- Preferences page body
    page = Adw.PreferencesPage()
    group = Adw.PreferencesGroup(title="Session Configuration")

    # Directory row: display cwd as subtitle, folder-open button as suffix.
    cwd = os.getcwd()
    dir_row = Adw.ActionRow(title="Working Directory", subtitle=cwd)
    dir_row.set_subtitle_selectable(True)
    choose_btn = Gtk.Button(icon_name="folder-open-symbolic")
    choose_btn.set_valign(Gtk.Align.CENTER)
    dir_row.add_suffix(choose_btn)
    dir_row.set_activatable_widget(choose_btn)
    group.add(dir_row)

    # Profile dropdown row.
    # _scan_profiles() returns full paths; we show short display names in the
    # dropdown but keep the full paths for the launch callback.
    profile_paths = _scan_profiles()
    profile_model = Gtk.StringList()
    # First entry is a no-profile sentinel shown as "(default)".
    profile_model.append("(default)")
    for p in profile_paths:
        profile_model.append(_profile_display_name(p))

    profile_row = Adw.ComboRow(title="Profile")
    profile_row.set_model(profile_model)
    # Auto-select the default profile from the profile store if it exists
    # in the scanned list; otherwise stay on the "(default)" sentinel at
    # index 0.
    default_prof = get_default_profile()
    if default_prof and default_prof.claude_config_dir in profile_paths:
        idx = profile_paths.index(default_prof.claude_config_dir)
        # Model index is offset by 1 because index 0 is the "(default)"
        # sentinel.
        profile_row.set_selected(idx + 1)
    group.add(profile_row)

    # CLI flags entry row.
    flags_row = Adw.EntryRow(title="CLI Flags")
    group.add(flags_row)

    page.add(group)

    # -- Assemble toolbar view
    content = Adw.ToolbarView()
    content.add_top_bar(header)
    content.set_content(page)
    dialog.set_child(content)

    # -- Mutable state shared by callbacks via closure.
    state = {"cwd": cwd, "closed": False}

    # -- Folder chooser callback
    def _on_choose_clicked(_btn: Gtk.Button) -> None:
        file_dialog = Gtk.FileDialog()
        file_dialog.set_title("Select Working Directory")
        # Pre-select the current directory.
        current = Gio.File.new_for_path(state["cwd"])
        file_dialog.set_initial_folder(current)
        file_dialog.select_folder(parent, None, _on_folder_selected)

    def _on_folder_selected(
        file_dialog: Gtk.FileDialog, result: Gio.AsyncResult
    ) -> None:
        try:
            folder = file_dialog.select_folder_finish(result)
            if folder is not None:
                path = folder.get_path()
                if path:
                    state["cwd"] = path
                    dir_row.set_subtitle(path)
        except Exception:
            # User cancelled the folder chooser -- ignore.
            pass

    choose_btn.connect("clicked", _on_choose_clicked)

    # -- Launch / Cancel callbacks
    def _on_launch(_btn: Gtk.Button) -> None:
        if state["closed"]:
            return
        state["closed"] = True

        selected_idx = profile_row.get_selected()
        if selected_idx == 0:
            profile = None  # "(default)" sentinel
        else:
            # Map dropdown index back to full path (index 1 corresponds to
            # profile_paths[0], etc.).
            profile = profile_paths[selected_idx - 1]

        flags = flags_row.get_text().strip() or None

        dialog.close()
        on_result(state["cwd"], profile, flags)

    def _on_cancel(_btn: Gtk.Button) -> None:
        if state["closed"]:
            return
        state["closed"] = True
        dialog.close()
        on_result(None, None, None)

    def _on_dialog_closed(_dialog: Adw.Dialog) -> None:
        # Fires when closed via Escape or the X button (not via our buttons).
        if not state["closed"]:
            state["closed"] = True
            on_result(None, None, None)

    launch_btn.connect("clicked", _on_launch)
    cancel_btn.connect("clicked", _on_cancel)
    dialog.connect("closed", _on_dialog_closed)

    dialog.present(parent)
