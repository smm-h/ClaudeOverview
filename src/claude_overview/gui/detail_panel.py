"""Detail panel widget for displaying full session metadata.

Shows a scrollable layout of AdwPreferencesGroup sections populated
from a session row dict and its on-disk SessionState (for managed sessions).
Includes an action bar with Pause/Resume/Focus/Delete buttons that are
contextually enabled/disabled based on session status.

Editable fields (External Links, Notes, Tags) auto-save with a 500ms
debounce after the last keystroke.
"""

from __future__ import annotations

import os
from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk  # noqa: E402

from claude_overview.gui.common import _STATUS_STYLE, relative_age  # noqa: E402
from claude_overview.state.schema import EffectiveStatus, SessionState  # noqa: E402
from claude_overview.state.store import read_state, write_state  # noqa: E402


class DetailPanel(Gtk.ScrolledWindow):
    """Scrollable panel displaying full metadata for a selected session."""

    def __init__(self) -> None:
        super().__init__(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vexpand=True,
            hexpand=True,
        )
        # Clamp content to a readable width.
        self._clamp = Adw.Clamp(maximum_size=700, margin_top=12, margin_bottom=24)
        # Vertical box holds all preference groups.
        self._content_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=18,
            margin_start=12,
            margin_end=12,
        )
        self._clamp.set_child(self._content_box)
        self.set_child(self._clamp)

        # Action callback: (action_name, row_dict) -> None.
        self._on_action: Callable[[str, dict], None] | None = None
        # Currently displayed row dict, needed by action button handlers.
        self._current_row_dict: dict | None = None

        # Debounce timer for auto-save (0 = no pending save).
        self._save_timer_id: int = 0
        # Guard flag: when True, widget value changes are from show_session()
        # population, not user edits, so we skip scheduling saves.
        self._populating: bool = False

        # Editable widget references (created once, reused across show_session).
        self._linear_id_entry: Adw.EntryRow | None = None
        self._linear_url_entry: Adw.EntryRow | None = None
        self._pr_url_entry: Adw.EntryRow | None = None
        self._notes_textview: Gtk.TextView | None = None
        self._tags_entry: Adw.EntryRow | None = None

        # -- Action bar: Pause | Resume | Focus | Delete -----------------------
        self._action_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
            margin_bottom=12,
        )

        self._pause_btn = Gtk.Button(label="Pause", icon_name="media-playback-pause-symbolic")
        self._pause_btn.add_css_class("flat")
        self._pause_btn.set_tooltip_text("Pause session (Ctrl+P)")
        self._pause_btn.connect("clicked", self._on_btn_clicked, "pause")

        self._resume_btn = Gtk.Button(label="Resume", icon_name="media-playback-start-symbolic")
        self._resume_btn.add_css_class("flat")
        self._resume_btn.set_tooltip_text("Resume session (Ctrl+R)")
        self._resume_btn.connect("clicked", self._on_btn_clicked, "resume")

        self._focus_btn = Gtk.Button(label="Focus", icon_name="find-location-symbolic")
        self._focus_btn.add_css_class("flat")
        self._focus_btn.set_tooltip_text("Focus terminal (Ctrl+G)")
        self._focus_btn.connect("clicked", self._on_btn_clicked, "focus")

        self._delete_btn = Gtk.Button(label="Delete", icon_name="user-trash-symbolic")
        self._delete_btn.add_css_class("flat")
        self._delete_btn.add_css_class("destructive-action")
        self._delete_btn.set_tooltip_text("Delete session (Ctrl+Delete)")
        self._delete_btn.connect("clicked", self._on_btn_clicked, "delete")

        self._adopt_btn = Gtk.Button(label="Adopt", icon_name="list-add-symbolic")
        self._adopt_btn.add_css_class("flat")
        self._adopt_btn.set_tooltip_text("Adopt unmanaged session")
        self._adopt_btn.connect("clicked", self._on_btn_clicked, "adopt")

        self._log_btn = Gtk.Button(label="Log", icon_name="document-open-symbolic")
        self._log_btn.add_css_class("flat")
        self._log_btn.set_tooltip_text("View session transcript")
        self._log_btn.connect("clicked", self._on_btn_clicked, "log")

        self._action_box.append(self._pause_btn)
        self._action_box.append(self._resume_btn)
        self._action_box.append(self._focus_btn)
        self._action_box.append(self._log_btn)
        self._action_box.append(self._delete_btn)
        self._action_box.append(self._adopt_btn)

    # -- Public API -----------------------------------------------------------

    def set_on_action(self, callback: Callable[[str, dict], None]) -> None:
        """Set callback for action buttons. Called with (action_name, row_dict)."""
        self._on_action = callback

    def show_session(self, row_dict: dict) -> None:
        """Populate all sections from the row dict.

        For managed sessions (row_dict["state"] is not None), reads the
        full state from disk to get the latest data.  For unmanaged
        sessions, shows limited info derived from the row dict alone.
        """
        self.clear()
        self._current_row_dict = row_dict

        session_id: str = row_dict["id"]
        status: EffectiveStatus = row_dict["status"]
        pid = row_dict.get("pid")
        created_at: str = row_dict.get("created_at", "")

        # Try to get full state from disk for managed sessions.
        state: SessionState | None = row_dict.get("state")
        if state is not None:
            fresh = read_state(session_id)
            if fresh is not None:
                state = fresh

        home = os.path.expanduser("~")

        # -- Action bar (contextual enable/disable) ----------------------------
        is_managed = status is not EffectiveStatus.UNMANAGED
        self._pause_btn.set_sensitive(status is EffectiveStatus.RUNNING)
        self._resume_btn.set_sensitive(
            status in (EffectiveStatus.PAUSED, EffectiveStatus.STALE),
        )
        self._focus_btn.set_sensitive(
            status is EffectiveStatus.RUNNING and pid is not None,
        )
        self._delete_btn.set_sensitive(is_managed)
        # Adopt is only for unmanaged sessions.
        self._adopt_btn.set_visible(status is EffectiveStatus.UNMANAGED)
        self._content_box.append(self._action_box)

        # -- Section: Session --------------------------------------------------
        session_group = Adw.PreferencesGroup(title="Session")
        self._add_row(session_group, "ID", session_id)

        status_row = Adw.ActionRow(title="Status", subtitle=status.value)
        icon_name, css_class = _STATUS_STYLE.get(
            status, ("radio-symbolic", "dim-label")
        )
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.add_css_class(css_class)
        status_row.add_prefix(icon)
        session_group.add(status_row)

        self._add_row(session_group, "PID", str(pid) if pid is not None else "None")

        created_subtitle = created_at
        if created_at:
            age = relative_age(created_at)
            if age:
                created_subtitle = f"{created_at}  ({age})"
        self._add_row(session_group, "Created", created_subtitle or "Unknown")

        # Show ended_at timestamp when the session has ended.
        if state is not None and state.ended_at:
            ended_subtitle = state.ended_at
            ended_age = relative_age(state.ended_at)
            if ended_age:
                ended_subtitle = f"{state.ended_at}  ({ended_age})"
            self._add_row(session_group, "Ended", ended_subtitle)

        self._content_box.append(session_group)

        # -- Section: Project --------------------------------------------------
        if state is not None:
            proj = state.project
            has_project = proj.cwd or proj.git_branch or proj.git_repo or proj.worktree_path
            if has_project:
                project_group = Adw.PreferencesGroup(title="Project")

                if proj.cwd:
                    display_dir = proj.cwd.replace(home, "~", 1)
                    dir_row = Adw.ActionRow(title="Directory", subtitle=display_dir)
                    # "Open" button to launch file manager.
                    open_btn = Gtk.Button(icon_name="folder-symbolic")
                    open_btn.set_valign(Gtk.Align.CENTER)
                    open_btn.set_tooltip_text("Open in file manager")
                    # Capture cwd for the closure.
                    cwd = proj.cwd
                    open_btn.connect(
                        "clicked",
                        lambda _btn, path=cwd: self._open_directory(path),
                    )
                    dir_row.add_suffix(open_btn)
                    project_group.add(dir_row)

                if proj.git_branch:
                    self._add_row(project_group, "Branch", proj.git_branch)
                if proj.git_repo:
                    self._add_row(project_group, "Repository", proj.git_repo)
                if proj.repo_shorthand:
                    self._add_row(project_group, "Shorthand", proj.repo_shorthand)
                if proj.worktree_path:
                    display_wt = proj.worktree_path.replace(home, "~", 1)
                    self._add_row(project_group, "Worktree", display_wt)

                self._content_box.append(project_group)
        else:
            # Unmanaged session: show directory from row dict if available.
            directory = row_dict.get("directory", "")
            if directory:
                project_group = Adw.PreferencesGroup(title="Project")
                display_dir = directory.replace(home, "~", 1)
                dir_row = Adw.ActionRow(title="Directory", subtitle=display_dir)
                open_btn = Gtk.Button(icon_name="folder-symbolic")
                open_btn.set_valign(Gtk.Align.CENTER)
                open_btn.set_tooltip_text("Open in file manager")
                open_btn.connect(
                    "clicked",
                    lambda _btn, path=directory: self._open_directory(path),
                )
                dir_row.add_suffix(open_btn)
                project_group.add(dir_row)
                self._content_box.append(project_group)

        # Remaining sections require full state (managed sessions only).
        if state is None:
            return

        # -- Section: Launcher -------------------------------------------------
        launcher = state.launcher
        if launcher.tool and launcher.tool != "unknown":
            launcher_group = Adw.PreferencesGroup(title="Launcher")
            self._add_row(launcher_group, "Tool", launcher.tool)
            if launcher.version:
                self._add_row(launcher_group, "Version", launcher.version)
            if launcher.command:
                self._add_row(launcher_group, "Command", launcher.command)
            self._content_box.append(launcher_group)

        # -- Section: External Links (editable) --------------------------------
        # Suppress save triggers while populating widgets with current values.
        self._populating = True

        links = state.external_links
        links_group = Adw.PreferencesGroup(title="External Links")

        self._linear_id_entry = Adw.EntryRow(title="Linear ID")
        self._linear_id_entry.set_text(links.linear_issue_id or "")
        self._linear_id_entry.connect("changed", self._on_editable_changed)
        links_group.add(self._linear_id_entry)

        self._linear_url_entry = Adw.EntryRow(title="Linear URL")
        self._linear_url_entry.set_text(links.linear_issue_url or "")
        self._linear_url_entry.connect("changed", self._on_editable_changed)
        links_group.add(self._linear_url_entry)

        self._pr_url_entry = Adw.EntryRow(title="PR URL")
        self._pr_url_entry.set_text(links.pr_url or "")
        self._pr_url_entry.connect("changed", self._on_editable_changed)
        links_group.add(self._pr_url_entry)

        self._content_box.append(links_group)

        # -- Section: Claude ---------------------------------------------------
        claude = state.claude
        has_claude = (
            claude.profile
            or claude.name
            or claude.cli_flags
            or claude.transcript_path
            or claude.system_prompt_file
            or claude.resume_flag
        )
        if has_claude:
            claude_group = Adw.PreferencesGroup(title="Claude")
            if claude.profile:
                self._add_row(claude_group, "Profile", claude.profile)
            if claude.name:
                self._add_row(claude_group, "Name", claude.name)
            if claude.cli_flags:
                self._add_row(
                    claude_group, "CLI Flags", " ".join(claude.cli_flags)
                )
            if claude.system_prompt_file:
                display_spf = claude.system_prompt_file.replace(home, "~", 1)
                self._add_row(claude_group, "System Prompt File", display_spf)
            if claude.resume_flag:
                self._add_row(claude_group, "Resume Flag", claude.resume_flag)
            if claude.transcript_path:
                display_tp = claude.transcript_path.replace(home, "~", 1)
                self._add_row(claude_group, "Transcript", display_tp)
            self._content_box.append(claude_group)

        # -- Section: Pause/Resume ---------------------------------------------
        pr = state.pause_resume
        if pr.paused_at:
            pause_group = Adw.PreferencesGroup(title="Pause/Resume")
            self._add_row(pause_group, "Paused at", pr.paused_at)
            if pr.terminal:
                self._add_row(pause_group, "Terminal", pr.terminal)
            if pr.geometry:
                geo = pr.geometry
                geo_str = f"{geo.x}, {geo.y}, {geo.width} x {geo.height}"
                self._add_row(pause_group, "Geometry", geo_str)
                if geo.monitor_connector:
                    self._add_row(pause_group, "Monitor", geo.monitor_connector)
            if pr.geometry_scale is not None:
                self._add_row(pause_group, "Scale", str(pr.geometry_scale))
            self._content_box.append(pause_group)

        # -- Section: Notes (editable) -----------------------------------------
        notes_group = Adw.PreferencesGroup(title="Notes")

        # Frame gives the TextView a subtle border that fits the Adw style.
        frame = Gtk.Frame()
        frame.set_margin_start(12)
        frame.set_margin_end(12)
        frame.set_margin_top(8)
        frame.set_margin_bottom(8)

        self._notes_textview = Gtk.TextView(
            editable=True,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            top_margin=8,
            bottom_margin=8,
            left_margin=8,
            right_margin=8,
        )
        self._notes_textview.set_size_request(-1, 80)
        # Add the "view" CSS class for a subtle inset background.
        self._notes_textview.add_css_class("view")

        buf = self._notes_textview.get_buffer()
        if state.notes:
            buf.set_text(state.notes)
        buf.connect("changed", self._on_editable_changed)

        frame.set_child(self._notes_textview)
        notes_group.add(frame)
        self._content_box.append(notes_group)

        # -- Section: Tags (editable) ------------------------------------------
        tags_group = Adw.PreferencesGroup(title="Tags")

        self._tags_entry = Adw.EntryRow(title="Tags")
        # Format existing tags as comma-separated key=value pairs.
        if state.tags:
            tags_text = ", ".join(f"{k}={v}" for k, v in state.tags.items())
            self._tags_entry.set_text(tags_text)
        self._tags_entry.connect("changed", self._on_editable_changed)
        tags_group.add(self._tags_entry)
        self._content_box.append(tags_group)

        # Done populating -- future changes are user edits.
        self._populating = False

    def clear(self) -> None:
        """Remove all sections, returning to an empty state."""
        # Cancel any pending debounced save.
        if self._save_timer_id:
            GLib.source_remove(self._save_timer_id)
            self._save_timer_id = 0

        # Drop references to editable widgets (they will be destroyed with
        # the content box children below).
        self._linear_id_entry = None
        self._linear_url_entry = None
        self._pr_url_entry = None
        self._notes_textview = None
        self._tags_entry = None

        # Unparent the action box first -- it's reused across show_session
        # calls and must not be destroyed when we clear the content box.
        if self._action_box.get_parent() is not None:
            self._content_box.remove(self._action_box)
        while (child := self._content_box.get_first_child()) is not None:
            self._content_box.remove(child)

    # -- Action button handler -------------------------------------------------

    def _on_btn_clicked(self, _button: Gtk.Button, action_name: str) -> None:
        """Forward button clicks to the registered action callback."""
        if self._on_action is not None and self._current_row_dict is not None:
            self._on_action(action_name, self._current_row_dict)

    # -- Editable field helpers ------------------------------------------------

    def _on_editable_changed(self, _widget: Gtk.Widget) -> None:
        """Called when any editable field changes; triggers debounced save."""
        if not self._populating:
            self._schedule_save()

    def _schedule_save(self) -> None:
        """Debounced save: writes after 500ms of no changes."""
        if self._save_timer_id:
            GLib.source_remove(self._save_timer_id)
        self._save_timer_id = GLib.timeout_add(500, self._do_save)

    def _do_save(self) -> bool:
        """Write edited fields to disk. Returns False to not repeat."""
        self._save_timer_id = 0
        if self._current_row_dict is None:
            return False

        session_id = self._current_row_dict["id"]
        state = read_state(session_id)
        if state is None:
            return False

        # Update fields from widgets.
        if self._linear_id_entry is not None:
            state.external_links.linear_issue_id = (
                self._linear_id_entry.get_text().strip() or None
            )
        if self._linear_url_entry is not None:
            state.external_links.linear_issue_url = (
                self._linear_url_entry.get_text().strip() or None
            )
        if self._pr_url_entry is not None:
            state.external_links.pr_url = (
                self._pr_url_entry.get_text().strip() or None
            )
        if self._notes_textview is not None:
            state.notes = self._get_notes_text().strip() or None
        if self._tags_entry is not None:
            state.tags = self._parse_tags(self._tags_entry.get_text())

        write_state(state)
        return False

    def _get_notes_text(self) -> str:
        """Extract the full text from the notes TextView buffer."""
        if self._notes_textview is None:
            return ""
        buf = self._notes_textview.get_buffer()
        return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)

    @staticmethod
    def _parse_tags(text: str) -> dict[str, str]:
        """Parse 'key1=val1, key2=val2' into a dict."""
        tags: dict[str, str] = {}
        for part in text.split(","):
            part = part.strip()
            if "=" in part:
                k, _, v = part.partition("=")
                k, v = k.strip(), v.strip()
                if k:
                    tags[k] = v
        return tags

    # -- Private helpers -------------------------------------------------------

    @staticmethod
    def _add_row(group: Adw.PreferencesGroup, title: str, subtitle: str) -> Adw.ActionRow:
        """Create an AdwActionRow with title/subtitle and add it to *group*."""
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        # Allow selecting/copying the subtitle text.
        row.set_subtitle_selectable(True)
        group.add(row)
        return row

    def _add_activatable_link_row(
        self,
        group: Adw.PreferencesGroup,
        title: str,
        url: str,
    ) -> Adw.ActionRow:
        """Create an activatable row that opens a URL when clicked."""
        row = Adw.ActionRow(title=title, subtitle=url)
        row.set_subtitle_selectable(True)
        row.set_activatable(True)
        # Suffix icon hinting it's a link.
        link_icon = Gtk.Image.new_from_icon_name("external-link-symbolic")
        link_icon.add_css_class("dim-label")
        row.add_suffix(link_icon)
        row.connect("activated", lambda _row, u=url: self._open_uri(u))
        group.add(row)
        return row

    def _open_directory(self, path: str) -> None:
        """Open a directory in the system file manager."""
        self._open_uri(GLib.filename_to_uri(path, None))

    def _open_uri(self, uri: str) -> None:
        """Open a URI using Gtk.UriLauncher."""
        # Walk up the widget tree to find the toplevel window.
        parent = self.get_root()
        launcher = Gtk.UriLauncher(uri=uri)
        launcher.launch(parent, None, None)
