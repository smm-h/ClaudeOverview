"""Main Textual TUI application for Claude session overview.

Composes the SessionTable widget with header, footer, status bar, and
search bar. Implements all keybinding actions including focus, adopt,
search, delete, and toggle-ended.
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

log = logging.getLogger(__name__)

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import Footer, Header, Input, Static
from textual import work

from claude_overview.state.discovery import (
    discover_managed_sessions,
    discover_sessions,
    discover_unmanaged_sessions,
    _sort_rows,
)
from claude_overview.state.schema import EffectiveStatus
from claude_overview.widgets.prompts import NewSessionPrompt
from claude_overview.widgets.search_bar import SearchBar
from claude_overview.widgets.session_table import SessionTable


class OverviewApp(App):
    """Claude Code Session Manager TUI."""

    TITLE = "claude-overview -- Claude Session Overview"

    CSS = """
    Screen {
        layout: vertical;
    }
    #status-bar {
        dock: bottom;
        height: 1;
        background: $surface;
        color: $text-muted;
        padding: 0 1;
    }
    """

    BINDINGS = [
        Binding("ctrl+r", "refresh_table", "Refresh"),
        Binding("ctrl+d", "full_discovery", "Full scan", key_display="ctrl+D"),
        Binding("ctrl+s", "pause", "Pause", key_display="ctrl+S"),
        Binding("ctrl+o", "resume", "Resume", key_display="ctrl+O"),
        Binding("ctrl+n", "new_session", "New", key_display="ctrl+N"),
        Binding("f", "focus_window", "Focus"),
        Binding("enter", "detail", "Detail"),
        Binding("l", "log", "Log"),
        Binding("a", "adopt", "Adopt"),
        Binding("e", "toggle_ended", "Ended"),
        Binding("t", "toggle_theme", "Theme"),
        Binding("asterisk", "invert_selection", "Invert"),
        Binding("slash", "search", "Search"),
        Binding("delete", "delete_sessions", "Delete"),
        Binding("escape", "quit", "Quit"),
    ]

    def __init__(self) -> None:
        super().__init__()
        # All discovered rows (before search filtering).
        self._all_rows: list[dict] = []
        # Whether to show ENDED sessions in the table.
        self._show_ended: bool = False
        # Cached sets from the last managed discovery, used by orphan scan.
        self._managed_session_ids: set[str] = set()
        self._managed_pids: set[int] = set()

    def compose(self) -> ComposeResult:
        yield Header()
        yield SessionTable()
        yield SearchBar()
        yield Static("", id="status-bar")
        yield Footer()

    def _detect_system_theme(self) -> str:
        """Return 'textual-light' or 'textual-dark' based on system preference."""
        import darkdetect

        return "textual-dark" if darkdetect.isDark() else "textual-light"

    def on_mount(self) -> None:
        """Show welcome screen if needed, then populate and run auto-checks."""
        self.theme = self._detect_system_theme()

        from claude_overview.state.store import sessions_dir_exists

        if not sessions_dir_exists():
            from claude_overview.widgets.welcome import WelcomeScreen

            def on_welcome_result(result: bool | None) -> None:
                if result:
                    self.action_refresh_table()
                    self._run_startup_checks()
                    self.set_interval(30, self._periodic_orphan_scan)
                else:
                    self.exit()

            self.push_screen(WelcomeScreen(), callback=on_welcome_result)
        else:
            self.action_refresh_table()
            self._run_startup_checks()
            self.set_interval(30, self._periodic_orphan_scan)

    @work(thread=True)
    def _run_startup_checks(self) -> None:
        """Check for missing dependencies and warn in the status bar.

        Runs in a worker thread to avoid blocking the UI on startup --
        the gnome-extensions subprocess alone can take up to 3 seconds.
        """
        warnings: list[str] = []

        if not shutil.which("claude"):
            warnings.append("claude not in PATH")
        if not shutil.which("ptyxis"):
            warnings.append("ptyxis not in PATH")

        # Check claude-overview extension (best-effort).
        try:
            import subprocess

            result = subprocess.run(
                ["gnome-extensions", "list", "--enabled"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if "claude-overview@smmh.dev" not in result.stdout:
                warnings.append("claude-overview extension missing")
        except Exception:
            warnings.append("cannot check claude-overview extension")

        if warnings:
            self.call_from_thread(
                self.set_status, f"Warnings: {'; '.join(warnings)}"
            )

    def set_status(self, message: str) -> None:
        """Update the single-line status bar at the bottom of the screen."""
        self.query_one("#status-bar", Static).update(message)

    # ------------------------------------------------------------------
    # Search filtering
    # ------------------------------------------------------------------

    def _apply_filter(self, text: str) -> None:
        """Filter _all_rows by substring match and refresh the table."""
        if not text:
            self.query_one(SessionTable).refresh_data(self._all_rows)
            return
        text_lower = text.lower()
        filtered = [
            r for r in self._all_rows
            if text_lower in r.get("id", "").lower()
            or text_lower in r.get("directory", "").lower()
            or text_lower in (r.get("branch") or "").lower()
            or text_lower in r.get("launcher", "").lower()
            or text_lower in r["status"].value.lower()
        ]
        self.query_one(SessionTable).refresh_data(filtered)

    def on_input_changed(self, event: Input.Changed) -> None:
        """React to search bar input changes."""
        if event.input.id == "search-input":
            self._apply_filter(event.value)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def action_refresh_table(self) -> None:
        """Refresh with managed sessions only (fast path). Orphans come via timer."""
        self._do_refresh_managed()

    @work(thread=True, exclusive=True, group="refresh")
    def _do_refresh_managed(self) -> None:
        """Worker: discover managed sessions and update the table."""
        managed_rows, sids, pids = discover_managed_sessions()
        self._managed_session_ids = sids
        self._managed_pids = pids
        self.call_from_thread(self._update_table_with_rows, managed_rows)

    def _periodic_orphan_scan(self) -> None:
        """Timer callback: kick off a background orphan scan."""
        self._do_orphan_scan()

    @work(thread=True, exclusive=True, group="orphan_scan")
    def _do_orphan_scan(self) -> None:
        """Worker: discover unmanaged sessions and merge into the table."""
        unmanaged = discover_unmanaged_sessions(
            self._managed_session_ids, self._managed_pids,
        )
        if unmanaged:
            self.call_from_thread(self._merge_unmanaged_rows, unmanaged)

    def _merge_unmanaged_rows(self, unmanaged: list[dict]) -> None:
        """Merge unmanaged rows into _all_rows, replacing any previous unmanaged entries."""
        # Remove old unmanaged rows, add new ones, re-sort.
        managed = [r for r in self._all_rows if r["status"] != EffectiveStatus.UNMANAGED]
        combined = managed + unmanaged
        _sort_rows(combined)
        self._update_table_with_rows(combined)

    def action_full_discovery(self) -> None:
        """Full discovery: managed + unmanaged in one shot (Ctrl+D)."""
        self._do_full_discovery()

    @work(thread=True, exclusive=True, group="refresh")
    def _do_full_discovery(self) -> None:
        """Worker: run combined discovery (managed + unmanaged)."""
        rows = discover_sessions()
        self.call_from_thread(self._update_table_with_rows, rows)

    def _update_table_with_rows(self, rows: list[dict]) -> None:
        """Apply ended filter, update _all_rows, refresh table and status bar.

        Must be called on the main thread.
        """
        # Filter out ended sessions unless toggled on.
        if not self._show_ended:
            rows = [r for r in rows if r["status"] != EffectiveStatus.ENDED]

        self._all_rows = rows
        table = self.query_one(SessionTable)

        # If search is active, apply the filter to the new data.
        search = self.query_one("#search-input", SearchBar)
        if search.display and search.value:
            self._apply_filter(search.value)
        else:
            table.refresh_data(rows)

        self._update_status_bar(rows)

    def _update_status_bar(self, rows: list[dict]) -> None:
        """Build and display status summary counts from the full row list."""
        counts: dict[str, int] = {}
        for row in rows:
            label = row["status"].value
            counts[label] = counts.get(label, 0) + 1
        priority_order = [
            EffectiveStatus.RUNNING,
            EffectiveStatus.UNMANAGED,
            EffectiveStatus.STALE,
            EffectiveStatus.PAUSED,
            EffectiveStatus.ENDED,
        ]
        parts = [
            f"{counts[s.value]} {s.value}"
            for s in priority_order
            if counts.get(s.value, 0) > 0
        ]
        summary = f"[{', '.join(parts)}]" if parts else "[no sessions]"
        ended_note = " (showing ended)" if self._show_ended else ""
        self.set_status(summary + ended_note)

    def action_pause(self) -> None:
        """Pause checked sessions: capture geometry, update state, kill process."""
        table = self.query_one(SessionTable)
        selected = table.get_selected_ids()
        if not selected:
            self.set_status("No sessions selected.")
            return
        self._do_pause(selected)

    @work(thread=True, exclusive=True)
    def _do_pause(self, session_ids: set[str]) -> None:
        """Background worker: pause each selected session sequentially."""
        import signal
        import time
        from datetime import datetime, timezone

        from claude_overview.compositor.gnome import GnomeCompositor
        from claude_overview.process.tree import find_terminal_ancestor, is_claude_process, is_pid_alive
        from claude_overview.state.schema import StoredStatus, WindowGeometry
        from claude_overview.state.store import write_state

        compositor = GnomeCompositor()
        has_compositor = compositor.is_available()

        paused = 0
        skipped = 0

        rows, _, _ = discover_managed_sessions()

        for sid in session_ids:
            # Find the row for this session.
            row = next((r for r in rows if r["id"] == sid), None)
            if row is None or row["status"] != EffectiveStatus.RUNNING:
                skipped += 1
                continue

            state = row.get("state")
            if state is None:
                skipped += 1
                continue

            # Use the effective PID from the row dict -- it may differ from
            # state.pid when the stored PID was a dead terminal launcher.
            pid = row.get("pid")
            if pid is None:
                skipped += 1
                continue

            # Capture geometry if compositor is available.
            geometry = None
            geometry_scale = None

            if has_compositor:
                windows = compositor.list_windows()
                window_pids = {w["pid"] for w in windows}
                ancestor_pid = find_terminal_ancestor(pid, window_pids)
                if ancestor_pid is not None:
                    win = next((w for w in windows if w["pid"] == ancestor_pid), None)
                    if win:
                        monitor = compositor.infer_monitor(
                            win["x"], win["y"], win["width"], win["height"],
                        )
                        geometry = WindowGeometry(
                            x=win["x"],
                            y=win["y"],
                            width=win["width"],
                            height=win["height"],
                            monitor_connector=monitor["connector"] if monitor else "unknown",
                        )
                        geometry_scale = monitor["scale"] if monitor else 1.0

            # Two-phase state write: keep PID until kill succeeds so we
            # can retry if kill fails.
            now = datetime.now(timezone.utc).isoformat()
            state.status = StoredStatus.PAUSED
            state.pause_resume.paused_at = now
            state.pause_resume.terminal = "ptyxis"
            if geometry:
                state.pause_resume.geometry = geometry
                state.pause_resume.geometry_scale = geometry_scale
            # Phase 1: write PAUSED state but preserve PID.
            write_state(state)

            # Phase 2: kill the process: SIGTERM, wait up to 3s, then SIGKILL.
            try:
                os.kill(pid, signal.SIGTERM)
                for _ in range(30):  # 3 seconds in 100ms steps
                    time.sleep(0.1)
                    if not is_pid_alive(pid):
                        break
                else:
                    # Guard: PID may have been reused after SIGTERM killed it.
                    if is_claude_process(pid):
                        os.kill(pid, signal.SIGKILL)
                    else:
                        log.warning("PID %d is no longer a claude process; skipping SIGKILL", pid)
            except ProcessLookupError:
                pass  # Already dead

            # Phase 3: PID is gone, clear it from state.
            state.pid = None
            write_state(state)

            paused += 1

        # Update UI from the worker thread.
        msg_parts = [f"Paused {paused} session(s)."]
        if skipped:
            msg_parts.append(f"Skipped {skipped} (not running).")
        if not has_compositor and paused > 0:
            msg_parts.append("(geometry not saved -- claude-overview extension missing)")

        self.call_from_thread(self.set_status, " ".join(msg_parts))
        self.call_from_thread(self.action_refresh_table)

    def action_resume(self) -> None:
        """Resume checked sessions: reopen terminals at saved positions."""
        table = self.query_one(SessionTable)
        selected = table.get_selected_ids()
        if not selected:
            self.set_status("No sessions selected.")
            return
        self._do_resume(selected)

    @work(thread=True, exclusive=True)
    def _do_resume(self, session_ids: set[str]) -> None:
        """Background worker: resume each selected session sequentially."""
        import time

        from claude_overview.compositor.gnome import GnomeCompositor
        from claude_overview.state.schema import StoredStatus
        from claude_overview.state.store import write_state
        from claude_overview.terminal.ptyxis import PtyxisAdapter

        compositor = GnomeCompositor()
        has_compositor = compositor.is_available()
        terminal = PtyxisAdapter()

        resumed = 0
        skipped = 0

        rows, _, _ = discover_managed_sessions()

        for sid in session_ids:
            row = next((r for r in rows if r["id"] == sid), None)
            if row is None:
                skipped += 1
                continue

            # Skip running sessions -- nothing to resume.
            if row["status"] == EffectiveStatus.RUNNING:
                skipped += 1
                continue

            state = row.get("state")
            if state is None:
                skipped += 1
                continue

            # Validate cwd exists on disk.
            cwd = Path(state.project.cwd)
            if not cwd.is_dir():
                self.call_from_thread(
                    self.set_status,
                    f"Skipped {sid[:8]}: directory does not exist: {state.project.cwd}",
                )
                skipped += 1
                continue

            # Build claude command: --resume instead of --session-id.
            claude_cmd = ["claude", "--dangerously-skip-permissions", "--resume", state.id]
            if state.claude.cli_flags:
                claude_cmd.extend(state.claude.cli_flags)
            if state.claude.system_prompt_file:
                spf = Path(state.claude.system_prompt_file)
                if spf.is_file():
                    claude_cmd.extend(["--append-system-prompt-file", str(spf)])

            # Inject CLAUDE_CONFIG_DIR and GH_TOKEN when resuming with a
            # non-default profile (mirrors actions.py's resume_sessions logic).
            env: dict[str, str] | None = None
            default_config_dir = str(Path.home() / ".claude")
            if state.claude.profile and state.claude.profile != default_config_dir:
                env = dict(os.environ)
                env["CLAUDE_CONFIG_DIR"] = state.claude.profile
                # Resolve GH_TOKEN from the profile's gh_user setting.
                from claude_overview.state.profile import find_profile_by_config_dir, resolve_gh_token
                profile = find_profile_by_config_dir(state.claude.profile)
                if profile:
                    token = resolve_gh_token(profile)
                    if token:
                        env["GH_TOKEN"] = token

            # Launch terminal.
            name = state.claude.name or sid[:8]
            pid = terminal.launch(
                session_id=state.id,
                name=name,
                cwd=cwd,
                claude_command=claude_cmd,
                env=env,
            )

            # Update state file with new PID and active status.
            state.status = StoredStatus.ACTIVE
            state.pid = pid
            state.pause_resume.paused_at = None
            write_state(state)

            # Restore geometry if saved and compositor available.
            if has_compositor and state.pause_resume.geometry:
                geo = state.pause_resume.geometry
                saved_scale = state.pause_resume.geometry_scale or 1.0

                # Poll for the new window (it takes a moment to appear).
                window_id = None
                for _ in range(25):  # 5 seconds in 200ms steps
                    time.sleep(0.2)
                    windows = compositor.list_windows()
                    for w in windows:
                        if w["pid"] == pid:
                            window_id = w["id"]
                            break
                    if window_id is not None:
                        break

                if window_id is not None:
                    target_x, target_y = geo.x, geo.y
                    target_w, target_h = geo.width, geo.height

                    monitors = compositor.get_monitors()
                    # Find monitor by saved connector.
                    target_monitor = None
                    for m in monitors:
                        if m["connector"] == geo.monitor_connector:
                            target_monitor = m
                            break
                    if target_monitor is None and monitors:
                        # Connector gone; use primary or first as fallback.
                        target_monitor = next(
                            (m for m in monitors if m.get("primary")), monitors[0]
                        )

                    if target_monitor:
                        current_scale = target_monitor["scale"]
                        if abs(saved_scale - current_scale) > 0.01:
                            # Scale changed -- convert coordinates.
                            ratio = saved_scale / current_scale
                            target_x = int(target_x * ratio)
                            target_y = int(target_y * ratio)
                            target_w = int(target_w * ratio)
                            target_h = int(target_h * ratio)

                        # Clamp to monitor bounds.
                        mon_x = int(target_monitor["x"])
                        mon_y = int(target_monitor["y"])
                        mon_w = int(target_monitor["width"])
                        mon_h = int(target_monitor["height"])
                        target_w = min(target_w, mon_w)
                        target_h = min(target_h, mon_h)
                        target_x = max(mon_x, min(target_x, mon_x + mon_w - target_w))
                        target_y = max(mon_y, min(target_y, mon_y + mon_h - target_h))

                    try:
                        compositor.move_resize(window_id, target_x, target_y, target_w, target_h)
                    except Exception as exc:
                        log.warning("Failed to restore geometry for %s: %s", sid[:8], exc)

            resumed += 1

        msg_parts = [f"Resumed {resumed} session(s)."]
        if skipped:
            msg_parts.append(f"Skipped {skipped}.")

        self.call_from_thread(self.set_status, " ".join(msg_parts))
        self.call_from_thread(self.action_refresh_table)

    def action_new_session(self) -> None:
        def on_result(result: dict | None) -> None:
            if result is None:
                return
            self._do_launch_session(
                cwd=Path(result["cwd"]),
                profile=result.get("profile"),
                flags=result.get("flags"),
            )

        self.push_screen(NewSessionPrompt(), callback=on_result)

    @work(thread=True, exclusive=True)
    def _do_launch_session(
        self,
        cwd: Path,
        profile: str | None,
        flags: str | None,
    ) -> None:
        """Background worker: launch a new Claude session off the main thread.

        The *profile* parameter is a claude_config_dir path from the TUI
        dropdown.  We resolve it to a Profile object before calling
        launch_session.
        """
        from claude_overview.launch import launch_session
        from claude_overview.state.profile import (
            Profile,
            find_profile_by_config_dir,
        )

        # Resolve the config dir path to a Profile object
        resolved_profile = None
        if profile:
            resolved_profile = find_profile_by_config_dir(profile)
            if resolved_profile is None:
                # Fallback: create an ad-hoc Profile from the path (e.g. when
                # the dropdown was populated via filesystem scan, not the store)
                dir_name = Path(profile).name.lstrip(".")
                resolved_profile = Profile(
                    name=dir_name, claude_config_dir=profile,
                )

        self.call_from_thread(self.set_status, "Launching session...")
        try:
            sid = launch_session(cwd=cwd, profile=resolved_profile, flags=flags)
            self.call_from_thread(self.set_status, f"Launched session {sid[:8]}")
        except Exception as exc:
            self.call_from_thread(self.set_status, f"Launch failed: {exc}")
            return
        self.call_from_thread(self.action_refresh_table)

    def action_focus_window(self) -> None:
        """Focus/raise the terminal window for the session under the cursor."""
        table = self.query_one(SessionTable)
        if table.row_count == 0:
            return
        cell_key = table.coordinate_to_cell_key(table.cursor_coordinate)
        row_key = cell_key.row_key.value

        # Use cached rows instead of re-scanning.
        row = next((r for r in self._all_rows if r["id"] == row_key), None)
        if row is None or row["status"] != EffectiveStatus.RUNNING:
            self.set_status("Focus: session is not running.")
            return

        # row["pid"] is the effective PID set during discovery -- it already
        # accounts for the terminal-launcher fallback, so no need to consult
        # state.pid separately.
        pid = row.get("pid")
        if pid is None:
            self.set_status("Focus: no PID available.")
            return

        # Delegate D-Bus and /proc work to a background thread.
        self._do_focus_window(row_key, pid)

    @work(thread=True, exclusive=True)
    def _do_focus_window(self, row_key: str, pid: int) -> None:
        """Background worker: find and activate the terminal window via D-Bus."""
        from claude_overview.compositor.gnome import GnomeCompositor
        from claude_overview.process.tree import find_terminal_ancestor

        compositor = GnomeCompositor()
        if not compositor.is_available():
            self.call_from_thread(self.set_status, "Focus: compositor not available.")
            return

        windows = compositor.list_windows()
        window_pids = {w["pid"] for w in windows}
        ancestor = find_terminal_ancestor(pid, window_pids)
        if ancestor is None:
            self.call_from_thread(
                self.set_status, f"Focus: window not found for {row_key[:8]}.",
            )
            return

        win = next((w for w in windows if w["pid"] == ancestor), None)
        if win:
            try:
                compositor.activate(win["id"])
            except Exception as exc:
                log.warning("Failed to activate window for %s: %s", row_key[:8], exc)
                self.call_from_thread(
                    self.set_status,
                    f"Focus: failed to activate window for {row_key[:8]}.",
                )
                return
            self.call_from_thread(self.set_status, f"Focused {row_key[:8]}.")
        else:
            self.call_from_thread(
                self.set_status, f"Focus: window not found for {row_key[:8]}.",
            )

    def action_detail(self) -> None:
        """Open detail overlay for the cursor row."""
        table = self.query_one(SessionTable)
        if table.row_count == 0:
            return
        cell_key = table.coordinate_to_cell_key(table.cursor_coordinate)
        row_key = cell_key.row_key.value

        # Use cached rows instead of re-scanning.
        row = next((r for r in self._all_rows if r["id"] == row_key), None)
        if row is None:
            self.set_status(f"Session {row_key[:8]} not found.")
            return

        from claude_overview.widgets.detail_overlay import DetailOverlay

        self.push_screen(
            DetailOverlay(
                session_id=row_key,
                effective_status=row["status"].value,
                pid=row.get("pid"),
            ),
            callback=lambda _: self.action_refresh_table(),
        )

    def action_log(self) -> None:
        """Open transcript overlay for the cursor row."""
        table = self.query_one(SessionTable)
        if table.row_count == 0:
            return
        cell_key = table.coordinate_to_cell_key(table.cursor_coordinate)
        row_key = cell_key.row_key.value

        # Use cached rows instead of re-scanning.
        row = next((r for r in self._all_rows if r["id"] == row_key), None)
        if row is None:
            self.set_status(f"Session {row_key[:8]} not found.")
            return

        state = row.get("state")
        transcript_path = state.claude.transcript_path if state else None

        from claude_overview.widgets.transcript_overlay import TranscriptOverlay

        self.push_screen(TranscriptOverlay(
            session_id=row_key, transcript_path=transcript_path
        ))

    def action_adopt(self) -> None:
        """Adopt an unmanaged Claude session by creating a BetterClaude state file."""
        table = self.query_one(SessionTable)
        if table.row_count == 0:
            return
        cell_key = table.coordinate_to_cell_key(table.cursor_coordinate)
        row_key = cell_key.row_key.value

        # Use cached rows instead of re-scanning.
        row = next((r for r in self._all_rows if r["id"] == row_key), None)
        if row is None or row["status"] != EffectiveStatus.UNMANAGED:
            self.set_status("Adopt: session is not unmanaged.")
            return

        from claude_overview.launch import _detect_git_branch, _detect_git_repo
        from claude_overview.state.schema import (
            ClaudeInfo, LauncherInfo, ProjectInfo, SessionState, StoredStatus,
        )
        from claude_overview.state.store import ensure_sessions_dir, write_state
        from claude_overview.transcript.reader import resolve_transcript_path

        cwd = Path(row.get("directory", ""))
        branch = _detect_git_branch(cwd) if cwd.is_dir() else None
        repo = _detect_git_repo(cwd) if cwd.is_dir() else None

        session_id = row["id"]

        # Find transcript for this session.
        transcript_path = resolve_transcript_path(session_id)

        ensure_sessions_dir()
        state = SessionState(
            id=session_id,
            status=StoredStatus.ACTIVE,
            pid=row.get("pid"),
            created_at=row.get("created_at", ""),
            launcher=LauncherInfo(tool="unknown"),
            project=ProjectInfo(
                cwd=str(cwd),
                git_branch=branch,
                git_repo=repo,
            ),
            claude=ClaudeInfo(
                name=f"{repo}/{branch}" if repo and branch else session_id[:8],
                transcript_path=str(transcript_path) if transcript_path else None,
            ),
        )
        write_state(state)
        self.set_status(f"Adopted session {session_id[:8]}.")
        self.action_refresh_table()

    def action_toggle_theme(self) -> None:
        """Switch between light and dark themes."""
        if self.theme == "textual-light":
            self.theme = "textual-dark"
        else:
            self.theme = "textual-light"

    def action_toggle_ended(self) -> None:
        """Toggle visibility of ENDED sessions in the table."""
        self._show_ended = not self._show_ended
        self.action_refresh_table()

    def action_invert_selection(self) -> None:
        table = self.query_one(SessionTable)
        table.invert_selection()

    def action_search(self) -> None:
        """Toggle the search bar. When shown, focus it; when hidden, clear filter."""
        search = self.query_one("#search-input", SearchBar)
        if search.display:
            # Hide and clear.
            search.display = False
            search.value = ""
            self._apply_filter("")
            self.query_one(SessionTable).focus()
        else:
            search.display = True
            search.focus()

    def action_quit(self) -> None:
        """Escape priority: close search bar first, then quit."""
        search = self.query_one("#search-input", SearchBar)
        if search.display:
            # Search bar is open -- close it instead of quitting.
            search.display = False
            search.value = ""
            self._apply_filter("")
            self.query_one(SessionTable).focus()
            return
        self.exit()

    def action_delete_sessions(self) -> None:
        """Delete selected sessions with confirmation."""
        table = self.query_one(SessionTable)
        selected = table.get_selected_ids()
        if not selected:
            self.set_status("No sessions selected.")
            return

        from claude_overview.widgets.confirm_modal import ConfirmModal

        count = len(selected)
        msg = f"Delete {count} session(s)? Running sessions will be killed."

        def on_confirm(confirmed: bool) -> None:
            if confirmed:
                self._do_delete(selected)

        self.push_screen(ConfirmModal(msg), callback=on_confirm)

    @work(thread=True, exclusive=True)
    def _do_delete(self, session_ids: set[str]) -> None:
        """Background worker: kill running sessions and remove state files."""
        import signal
        import time

        from claude_overview.process.tree import is_claude_process, is_pid_alive
        from claude_overview.state.store import delete_state

        rows, _, _ = discover_managed_sessions()
        deleted = 0

        for sid in session_ids:
            row = next((r for r in rows if r["id"] == sid), None)

            # Kill the process if it's running.
            pid = row.get("pid") if row else None
            if pid is not None and is_pid_alive(pid):
                try:
                    os.kill(pid, signal.SIGTERM)
                    for _ in range(30):  # 3 seconds in 100ms steps
                        time.sleep(0.1)
                        if not is_pid_alive(pid):
                            break
                    else:
                        # Guard: PID may have been reused after SIGTERM killed it.
                        if is_claude_process(pid):
                            os.kill(pid, signal.SIGKILL)
                        else:
                            log.warning("PID %d is no longer a claude process; skipping SIGKILL", pid)
                except ProcessLookupError:
                    pass

            # Remove state file.
            delete_state(sid)
            deleted += 1

        self.call_from_thread(self.set_status, f"Deleted {deleted} session(s).")
        self.call_from_thread(self.action_refresh_table)
