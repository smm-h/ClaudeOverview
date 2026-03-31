"""Detail panel widget for displaying full session metadata.

Shows a scrollable layout of AdwPreferencesGroup sections populated
from a session row dict and its on-disk SessionState (for managed sessions).
Includes an action bar with Pause/Resume/Focus/Delete buttons that are
contextually enabled/disabled based on session status.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import datetime, timezone

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gtk  # noqa: E402

from claude_overview.state.schema import EffectiveStatus, SessionState  # noqa: E402
from claude_overview.state.store import read_state  # noqa: E402

# Map EffectiveStatus to (icon_name, css_class) -- mirrors app.py.
_STATUS_STYLE: dict[EffectiveStatus, tuple[str, str]] = {
    EffectiveStatus.RUNNING: ("radio-symbolic", "success"),
    EffectiveStatus.PAUSED: ("radio-symbolic", "accent"),
    EffectiveStatus.STALE: ("radio-symbolic", "warning"),
    EffectiveStatus.ENDED: ("radio-symbolic", "dim-label"),
    EffectiveStatus.UNMANAGED: ("radio-mixed-symbolic", "dim-label"),
}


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

        # -- Action bar: Pause | Resume | Focus | Delete -----------------------
        self._action_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
            margin_bottom=12,
        )

        self._pause_btn = Gtk.Button(label="Pause", icon_name="media-playback-pause-symbolic")
        self._pause_btn.add_css_class("flat")
        self._pause_btn.connect("clicked", self._on_btn_clicked, "pause")

        self._resume_btn = Gtk.Button(label="Resume", icon_name="media-playback-start-symbolic")
        self._resume_btn.add_css_class("flat")
        self._resume_btn.connect("clicked", self._on_btn_clicked, "resume")

        self._focus_btn = Gtk.Button(label="Focus", icon_name="find-location-symbolic")
        self._focus_btn.add_css_class("flat")
        self._focus_btn.connect("clicked", self._on_btn_clicked, "focus")

        self._delete_btn = Gtk.Button(label="Delete", icon_name="user-trash-symbolic")
        self._delete_btn.add_css_class("flat")
        self._delete_btn.add_css_class("destructive-action")
        self._delete_btn.connect("clicked", self._on_btn_clicked, "delete")

        self._adopt_btn = Gtk.Button(label="Adopt", icon_name="list-add-symbolic")
        self._adopt_btn.add_css_class("flat")
        self._adopt_btn.connect("clicked", self._on_btn_clicked, "adopt")

        self._action_box.append(self._pause_btn)
        self._action_box.append(self._resume_btn)
        self._action_box.append(self._focus_btn)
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
            age = self._relative_age(created_at)
            if age:
                created_subtitle = f"{created_at}  ({age})"
        self._add_row(session_group, "Created", created_subtitle or "Unknown")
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

        # -- Section: External Links -------------------------------------------
        links = state.external_links
        has_links = links.linear_issue_id or links.linear_issue_url or links.pr_url
        if has_links:
            links_group = Adw.PreferencesGroup(title="External Links")
            if links.linear_issue_id:
                self._add_row(links_group, "Linear ID", links.linear_issue_id)
            if links.linear_issue_url:
                link_row = self._add_activatable_link_row(
                    links_group, "Linear URL", links.linear_issue_url
                )
                # Just add to group, already handled.
                del link_row  # linter appeasement
            if links.pr_url:
                self._add_activatable_link_row(
                    links_group, "PR URL", links.pr_url
                )
            self._content_box.append(links_group)

        # -- Section: Claude ---------------------------------------------------
        claude = state.claude
        has_claude = (
            claude.profile
            or claude.name
            or claude.cli_flags
            or claude.transcript_path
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
            if claude.transcript_path:
                display_tp = claude.transcript_path.replace(home, "~", 1)
                self._add_row(claude_group, "Transcript", display_tp)
            self._content_box.append(claude_group)

        # -- Section: Pause/Resume ---------------------------------------------
        pr = state.pause_resume
        if pr.paused_at:
            pause_group = Adw.PreferencesGroup(title="Pause/Resume")
            self._add_row(pause_group, "Paused at", pr.paused_at)
            if pr.geometry:
                geo = pr.geometry
                geo_str = f"{geo.x}, {geo.y}, {geo.width} x {geo.height}"
                self._add_row(pause_group, "Geometry", geo_str)
                if geo.monitor_connector:
                    self._add_row(pause_group, "Monitor", geo.monitor_connector)
            if pr.geometry_scale is not None:
                self._add_row(pause_group, "Scale", str(pr.geometry_scale))
            self._content_box.append(pause_group)

        # -- Section: Notes ----------------------------------------------------
        # Only show for managed sessions (state is not None is already checked).
        notes_group = Adw.PreferencesGroup(title="Notes")
        notes_text = state.notes or "No notes"
        notes_label = Gtk.Label(
            label=notes_text,
            wrap=True,
            xalign=0,
            margin_top=8,
            margin_bottom=8,
            margin_start=12,
            margin_end=12,
            selectable=True,
        )
        if not state.notes:
            notes_label.add_css_class("dim-label")
        notes_group.add(notes_label)
        self._content_box.append(notes_group)

        # -- Section: Tags -----------------------------------------------------
        if state.tags:
            tags_group = Adw.PreferencesGroup(title="Tags")
            for key, value in state.tags.items():
                self._add_row(tags_group, key, value)
            self._content_box.append(tags_group)

    def clear(self) -> None:
        """Remove all sections, returning to an empty state."""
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
        self._open_uri(f"file://{path}")

    def _open_uri(self, uri: str) -> None:
        """Open a URI using Gtk.UriLauncher."""
        # Walk up the widget tree to find the toplevel window.
        parent = self.get_root()
        launcher = Gtk.UriLauncher(uri=uri)
        launcher.launch(parent, None, None)

    @staticmethod
    def _relative_age(iso_timestamp: str) -> str:
        """Convert an ISO 8601 timestamp to a human-readable relative age."""
        if not iso_timestamp:
            return ""
        try:
            dt = datetime.fromisoformat(iso_timestamp)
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
