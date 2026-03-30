"""Detail overlay -- modal screen showing full session state with editable fields.

Opened via the Enter key on a selected session row. Displays all session
state fields in a formatted, scrollable view. Some fields (external links,
tags, notes) are editable and saved atomically on "Save & Close".
"""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, ScrollableContainer
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static, TextArea


class DetailOverlay(ModalScreen[None]):
    """Modal showing full session details with editable fields."""

    CSS = """
    DetailOverlay {
        align: center middle;
    }
    #detail-container {
        width: 80%;
        height: 80%;
        border: thick $background;
        background: $surface;
        padding: 1 2;
    }
    .section-header {
        color: $text;
        text-style: bold;
        margin-top: 1;
    }
    .field-row {
        margin-left: 2;
    }
    .editable-input {
        margin-left: 2;
        width: 60;
    }
    #notes-area {
        margin-left: 2;
        height: 5;
        width: 60;
    }
    #close-btn {
        margin-top: 1;
        align: center middle;
    }
    """

    def __init__(
        self,
        session_id: str,
        effective_status: str,
        pid: int | None,
    ) -> None:
        super().__init__()
        self._session_id = session_id
        self._effective_status = effective_status
        self._pid = pid

    def compose(self) -> ComposeResult:
        from claude_overview.state.store import read_state

        state = read_state(self._session_id)

        with ScrollableContainer(id="detail-container"):
            # Title and status
            yield Static(f"Session {self._session_id}", classes="section-header")
            status_str = self._effective_status
            if self._pid is not None:
                status_str += f" (PID {self._pid})"
            yield Static(f"Status: {status_str}", classes="field-row")

            if state:
                # Created timestamp with relative age
                if state.created_at:
                    from claude_overview.widgets.session_table import format_age

                    yield Static(
                        f"Created: {state.created_at} ({format_age(state.created_at)} ago)",
                        classes="field-row",
                    )

                # -- Project section --
                yield Static("Project:", classes="section-header")
                yield Static(
                    f"  Directory:  {state.project.cwd}",
                    classes="field-row",
                )
                yield Static(
                    f"  Branch:     {state.project.git_branch or '--'}",
                    classes="field-row",
                )
                yield Static(
                    f"  Repository: {state.project.git_repo or '--'}",
                    classes="field-row",
                )
                if state.project.worktree_path:
                    yield Static(
                        f"  Worktree:   {state.project.worktree_path}",
                        classes="field-row",
                    )

                # -- Launcher section --
                launcher_str = state.launcher.tool
                if state.launcher.version:
                    launcher_str += f" (v{state.launcher.version})"
                yield Static(f"Launcher: {launcher_str}", classes="section-header")
                if state.launcher.command:
                    yield Static(
                        f"  Command: {state.launcher.command}",
                        classes="field-row",
                    )

                # -- External links (editable) --
                yield Static("External Links:", classes="section-header")
                yield Label("  Linear ID:")
                yield Input(
                    value=state.external_links.linear_issue_id or "",
                    id="linear-id",
                    classes="editable-input",
                    placeholder="e.g. PDC-142",
                )
                yield Label("  Linear URL:")
                yield Input(
                    value=state.external_links.linear_issue_url or "",
                    id="linear-url",
                    classes="editable-input",
                    placeholder="https://linear.app/...",
                )
                yield Label("  PR URL:")
                yield Input(
                    value=state.external_links.pr_url or "",
                    id="pr-url",
                    classes="editable-input",
                    placeholder="https://github.com/...",
                )

                # -- Pause/Resume section (only if relevant data exists) --
                if state.pause_resume.geometry or state.pause_resume.paused_at:
                    yield Static("Pause/Resume:", classes="section-header")
                    if state.pause_resume.paused_at:
                        yield Static(
                            f"  Paused at: {state.pause_resume.paused_at}",
                            classes="field-row",
                        )
                    if state.pause_resume.geometry:
                        g = state.pause_resume.geometry
                        yield Static(
                            f"  Geometry: {g.x}, {g.y}  {g.width}x{g.height}"
                            f"  monitor {g.monitor_connector}",
                            classes="field-row",
                        )
                    if state.pause_resume.geometry_scale:
                        yield Static(
                            f"  Scale: {state.pause_resume.geometry_scale}",
                            classes="field-row",
                        )

                # -- Claude section --
                yield Static("Claude:", classes="section-header")
                yield Static(
                    f"  Profile:    {state.claude.profile or '--'}",
                    classes="field-row",
                )
                yield Static(
                    f"  Name:       {state.claude.name or '--'}",
                    classes="field-row",
                )
                if state.claude.cli_flags:
                    yield Static(
                        f"  CLI flags:  {' '.join(state.claude.cli_flags)}",
                        classes="field-row",
                    )
                if state.claude.transcript_path:
                    yield Static(
                        f"  Transcript: {state.claude.transcript_path}",
                        classes="field-row",
                    )

                # -- Tags (editable) --
                yield Static("Tags:", classes="section-header")
                tags_str = (
                    ", ".join(f"{k}={v}" for k, v in state.tags.items())
                    if state.tags
                    else ""
                )
                yield Input(
                    value=tags_str,
                    id="tags-input",
                    classes="editable-input",
                    placeholder="key=value (comma-separated)",
                )

                # -- Notes (editable) --
                yield Static("Notes:", classes="section-header")
                yield TextArea(state.notes or "", id="notes-area")
            else:
                yield Static(
                    "(No state file -- unmanaged session)", classes="field-row"
                )

            # Action buttons -- only show Save for managed sessions that
            # actually have editable Input/TextArea widgets in the DOM.
            with Horizontal(id="close-btn"):
                if state:
                    yield Button("Save & Close", variant="primary", id="save-btn")
                yield Button("Close", id="cancel-btn")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "save-btn":
            self._save_edits()
        self.dismiss(None)

    def key_escape(self) -> None:
        self.dismiss(None)

    def _save_edits(self) -> None:
        """Save editable fields atomically back to the session state file."""
        from claude_overview.state.store import read_state, write_state

        state = read_state(self._session_id)
        if state is None:
            return

        # External links
        state.external_links.linear_issue_id = (
            self.query_one("#linear-id", Input).value.strip() or None
        )
        state.external_links.linear_issue_url = (
            self.query_one("#linear-url", Input).value.strip() or None
        )
        state.external_links.pr_url = (
            self.query_one("#pr-url", Input).value.strip() or None
        )

        # Parse comma-separated key=value tags
        tags_raw = self.query_one("#tags-input", Input).value.strip()
        tags: dict[str, str] = {}
        if tags_raw:
            for part in tags_raw.split(","):
                part = part.strip()
                if "=" in part:
                    k, v = part.split("=", 1)
                    tags[k.strip()] = v.strip()
        state.tags = tags

        # Notes
        state.notes = self.query_one("#notes-area", TextArea).text.strip() or None

        write_state(state)
