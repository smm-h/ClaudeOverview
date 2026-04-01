"""Session state schema (v1) -- dataclass definitions for JSON serialization.

Each managed session is stored as one JSON file at
~/.betterclaude/sessions/<uuid>.json. These dataclasses mirror that schema
exactly: `to_dict()` produces the JSON structure, `from_dict()` reconstructs
from it (leniently, filling missing optional fields with defaults).
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class StoredStatus(enum.Enum):
    """Status values persisted in the JSON file."""

    ACTIVE = "active"
    PAUSED = "paused"
    ENDED = "ended"


class EffectiveStatus(enum.Enum):
    """Derived display status -- never stored, computed at read time.

    Mapping:
        stored=active  + PID alive  -> running
        stored=active  + PID dead   -> stale
        stored=paused               -> paused
        stored=ended                -> ended
        (no state file) + PID alive -> unmanaged
    """

    RUNNING = "running"
    STALE = "stale"
    PAUSED = "paused"
    ENDED = "ended"
    UNMANAGED = "unmanaged"


# ---------------------------------------------------------------------------
# Sub-objects
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class WindowGeometry:
    """Saved window position/size for pause-resume."""

    x: int
    y: int
    width: int
    height: int
    monitor_connector: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "monitor_connector": self.monitor_connector,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WindowGeometry:
        return cls(
            x=data.get("x", 0),
            y=data.get("y", 0),
            width=data.get("width", 0),
            height=data.get("height", 0),
            monitor_connector=data.get("monitor_connector", ""),
        )


@dataclass(slots=True)
class LauncherInfo:
    """Which tool launched this session and how."""

    tool: str = "unknown"  # "claude-overview", "super", "unknown"
    version: str | None = None
    command: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "version": self.version,
            "command": self.command,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LauncherInfo:
        return cls(
            tool=data.get("tool", "unknown"),
            version=data.get("version"),
            command=data.get("command"),
        )


@dataclass(slots=True)
class ProjectInfo:
    """Working directory and git context for the session."""

    cwd: str = ""
    git_branch: str | None = None
    git_repo: str | None = None
    repo_shorthand: str | None = None
    worktree_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "cwd": self.cwd,
            "git_branch": self.git_branch,
            "git_repo": self.git_repo,
            "repo_shorthand": self.repo_shorthand,
            "worktree_path": self.worktree_path,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ProjectInfo:
        return cls(
            cwd=data.get("cwd", ""),
            git_branch=data.get("git_branch"),
            git_repo=data.get("git_repo"),
            repo_shorthand=data.get("repo_shorthand"),
            worktree_path=data.get("worktree_path"),
        )


@dataclass(slots=True)
class ExternalLinks:
    """Optional links to Linear issues, PRs, etc."""

    linear_issue_id: str | None = None
    linear_issue_url: str | None = None
    pr_url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "linear_issue_id": self.linear_issue_id,
            "linear_issue_url": self.linear_issue_url,
            "pr_url": self.pr_url,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExternalLinks:
        return cls(
            linear_issue_id=data.get("linear_issue_id"),
            linear_issue_url=data.get("linear_issue_url"),
            pr_url=data.get("pr_url"),
        )


@dataclass(slots=True)
class PauseResumeInfo:
    """State captured when a session is paused (geometry, terminal, etc.)."""

    paused_at: str | None = None
    terminal: str | None = None
    geometry: WindowGeometry | None = None
    geometry_scale: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "paused_at": self.paused_at,
            "terminal": self.terminal,
            "geometry": self.geometry.to_dict() if self.geometry else None,
            "geometry_scale": self.geometry_scale,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PauseResumeInfo:
        raw_geo = data.get("geometry")
        return cls(
            paused_at=data.get("paused_at"),
            terminal=data.get("terminal"),
            geometry=WindowGeometry.from_dict(raw_geo) if raw_geo else None,
            geometry_scale=data.get("geometry_scale"),
        )


@dataclass(slots=True)
class ClaudeInfo:
    """Claude CLI configuration for this session."""

    profile: str | None = None
    resume_flag: str | None = None
    cli_flags: list[str] = field(default_factory=list)
    name: str | None = None
    system_prompt_file: str | None = None
    transcript_path: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "resume_flag": self.resume_flag,
            "cli_flags": self.cli_flags,
            "name": self.name,
            "system_prompt_file": self.system_prompt_file,
            "transcript_path": self.transcript_path,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ClaudeInfo:
        return cls(
            profile=data.get("profile"),
            resume_flag=data.get("resume_flag"),
            cli_flags=data.get("cli_flags", []),
            name=data.get("name"),
            system_prompt_file=data.get("system_prompt_file"),
            transcript_path=data.get("transcript_path"),
        )


# ---------------------------------------------------------------------------
# Root session object
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class SessionState:
    """Root dataclass representing one session's persisted state.

    Mirrors the JSON schema at ~/.betterclaude/sessions/<uuid>.json exactly.
    """

    version: int = 1
    id: str = ""
    status: StoredStatus = StoredStatus.ACTIVE
    pid: int | None = None
    window_id: int | None = None  # compositor's stable sequence ID for the session's window
    created_at: str = ""
    ended_at: str | None = None
    launcher: LauncherInfo = field(default_factory=LauncherInfo)
    project: ProjectInfo = field(default_factory=ProjectInfo)
    external_links: ExternalLinks = field(default_factory=ExternalLinks)
    pause_resume: PauseResumeInfo = field(default_factory=PauseResumeInfo)
    claude: ClaudeInfo = field(default_factory=ClaudeInfo)
    tags: dict[str, str] = field(default_factory=dict)
    notes: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to the canonical JSON-ready dict (matches the spec schema)."""
        return {
            "version": self.version,
            "id": self.id,
            "status": self.status.value,
            "pid": self.pid,
            "window_id": self.window_id,
            "created_at": self.created_at,
            "ended_at": self.ended_at,
            "launcher": self.launcher.to_dict(),
            "project": self.project.to_dict(),
            "external_links": self.external_links.to_dict(),
            "pause_resume": self.pause_resume.to_dict(),
            "claude": self.claude.to_dict(),
            "tags": self.tags,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SessionState:
        """Deserialize from a JSON-loaded dict.

        Lenient: missing optional sections default to empty sub-objects.
        The `status` string is mapped back to `StoredStatus`; unknown values
        fall back to ENDED (the safest terminal state) and log a warning.
        """
        # Parse status leniently -- unknown values default to ENDED (the
        # safest terminal state).  Defaulting to ACTIVE would resurrect
        # sessions that may actually be finished, causing stale-session
        # warnings and incorrect UI state.
        raw_status = data.get("status", "active")
        try:
            status = StoredStatus(raw_status)
        except ValueError:
            log.warning(
                "Unknown stored status %r for session %s; defaulting to ENDED",
                raw_status,
                data.get("id", "<no-id>"),
            )
            status = StoredStatus.ENDED

        return cls(
            version=data.get("version", 1),
            id=data.get("id", ""),
            status=status,
            pid=data.get("pid"),
            window_id=data.get("window_id"),
            created_at=data.get("created_at", ""),
            ended_at=data.get("ended_at"),
            launcher=LauncherInfo.from_dict(data.get("launcher", {})),
            project=ProjectInfo.from_dict(data.get("project", {})),
            external_links=ExternalLinks.from_dict(data.get("external_links", {})),
            pause_resume=PauseResumeInfo.from_dict(data.get("pause_resume", {})),
            claude=ClaudeInfo.from_dict(data.get("claude", {})),
            tags=data.get("tags", {}),
            notes=data.get("notes"),
        )
