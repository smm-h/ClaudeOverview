"""Non-interactive session launcher (``claude-overview launch``).

Parses CLI flags, detects git info, writes the initial session state file,
launches a ptyxis terminal window, and prints the session UUID to stdout.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from claude_overview.state.profile import (
    Profile,
    get_default_profile,
    read_config,
    read_profile,
    resolve_gh_token,
)
from claude_overview.state.schema import (
    ClaudeInfo,
    ExternalLinks,
    LauncherInfo,
    ProjectInfo,
    SessionState,
    StoredStatus,
)
from claude_overview.state.store import delete_state, ensure_sessions_dir, write_state
from claude_overview.terminal.ptyxis import PtyxisAdapter


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------


def _detect_git_branch(cwd: Path) -> str | None:
    """Return the current git branch name, or None on failure."""
    try:
        result = subprocess.run(
            ["git", "-C", str(cwd), "branch", "--show-current"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        branch = result.stdout.strip()
        return branch if branch else None
    except Exception:
        return None


def _detect_git_repo(cwd: Path) -> str | None:
    """Derive a short repo name from the git remote URL.

    Falls back to the basename of *cwd* if git info is unavailable.
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(cwd), "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        url = result.stdout.strip()
        if url:
            # Extract last path segment and strip .git suffix
            name = url.rstrip("/").rsplit("/", 1)[-1]
            if name.endswith(".git"):
                name = name[:-4]
            return name
    except Exception:
        pass
    # Fallback: use the directory name
    return cwd.resolve().name


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


_CWD_DEFAULT = object()  # sentinel to detect whether --cwd was explicitly given


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="claude-overview launch",
        description="Launch a new Claude Code session in a terminal window.",
    )
    p.add_argument("--cwd", default=_CWD_DEFAULT, type=Path, help="Working directory for Claude")
    p.add_argument("--branch", default=None, help="Git branch (auto-detected if omitted)")
    p.add_argument("--repo", default=None, help="Repo name (auto-detected if omitted)")
    p.add_argument("--name", default=None, help="Display name for the session")
    p.add_argument("--linear", default=None, dest="linear_issue_id", help="Linear issue ID")
    p.add_argument("--linear-url", default=None, help="Linear issue URL")
    p.add_argument("--pr-url", default=None, help="PR URL")
    p.add_argument(
        "--system-prompt-file",
        default=None,
        type=Path,
        help="Path to a context / system-prompt file",
    )
    p.add_argument("--flags", default=None, help="Additional Claude CLI flags (space-separated)")
    p.add_argument("--profile", default=None, help="Profile name (e.g. 'personal', 'work'); uses default from config if omitted")
    p.add_argument("--no-mcp", action="store_true", default=False, help="Omit --strict-mcp-config from default flags")
    p.add_argument("--launcher", default="claude-overview", help="What launched this (default: claude-overview)")
    p.add_argument("--launcher-version", default=None, help="Launcher version string")
    p.add_argument(
        "--env",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Extra environment variables (repeatable)",
    )
    p.add_argument("--session-id", default=None, help="Specific UUID (generated if omitted)")
    p.add_argument(
        "--pre-launch-cmd",
        default=None,
        metavar="CMD",
        help=(
            "Shell command to run before launching. Stdout key=value lines "
            "can set defaults: worktree (->cwd), context (->system-prompt-file), "
            "linear (->linear issue ID)"
        ),
    )
    return p


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def launch_session(
    cwd: Path,
    profile: Profile | None = None,
    flags: str | None = None,
    no_mcp: bool = False,
    name: str | None = None,
    session_id: str | None = None,
    launcher: str = "claude-overview",
    launcher_version: str | None = None,
    branch: str | None = None,
    repo: str | None = None,
    linear_issue_id: str | None = None,
    linear_issue_url: str | None = None,
    pr_url: str | None = None,
    system_prompt_file: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> str:
    """Create and launch a Claude session. Returns the session UUID.

    This is the shared core used by both ``run_launch`` (CLI) and the TUI's
    new-session modal.  All git detection, state writing, and terminal
    spawning happens here.
    """
    sid = session_id or str(uuid.uuid4())

    # Resolve and validate working directory
    resolved_cwd = cwd.resolve()
    if not resolved_cwd.is_dir():
        raise FileNotFoundError(f"Working directory does not exist: {resolved_cwd}")

    # Git detection (only when caller didn't supply overrides)
    detected_branch = branch or _detect_git_branch(resolved_cwd)
    detected_repo = repo or _detect_git_repo(resolved_cwd)

    # Display name falls back to repo/branch or just the short session id
    display_name = name or (
        f"{detected_repo}/{detected_branch}"
        if detected_repo and detected_branch
        else sid[:8]
    )

    # Use the provided Profile object, or fall back to default
    resolved_profile = profile if profile is not None else get_default_profile()

    # Build extra env dict (inherits current env + overrides)
    env: dict[str, str] | None = None
    if extra_env:
        env = dict(os.environ)
        env.update(extra_env)

    # Generate a unique process ID for this launch and inject it as an env var.
    # This is distinct from the session ID -- it identifies a single Claude
    # process invocation (a session can be resumed, but each run gets its own).
    process_id = str(uuid.uuid4())
    if env is None:
        env = dict(os.environ)
    env["CLAUDE_PROCESS_ID"] = process_id

    # Apply profile: set CLAUDE_CONFIG_DIR and GH_TOKEN.
    # env is guaranteed non-None here (initialized for CLAUDE_PROCESS_ID above).
    profile_config_dir: str | None = None
    if resolved_profile:
        profile_config_dir = resolved_profile.claude_config_dir
        default_config_dir = str(Path.home() / ".claude")
        if profile_config_dir and profile_config_dir != default_config_dir:
            env["CLAUDE_CONFIG_DIR"] = profile_config_dir
        token = resolve_gh_token(resolved_profile)
        if token:
            env["GH_TOKEN"] = token

    # Read default flags from config, apply --no-mcp filter
    config = read_config()
    default_flags = list(config.default_flags)
    if no_mcp:
        default_flags = [f for f in default_flags if f != "--strict-mcp-config"]

    # Build the claude command: default flags first, then user flags
    claude_cmd: list[str] = ["claude", "--session-id", sid]
    claude_cmd.extend(default_flags)
    cli_flags: list[str] = []
    if flags:
        cli_flags = flags.split()
        claude_cmd.extend(cli_flags)

    # Append system prompt file if provided and exists
    if system_prompt_file:
        spf = system_prompt_file.resolve()
        if spf.is_file():
            claude_cmd.extend(["--append-system-prompt-file", str(spf)])

    # Write initial state file
    ensure_sessions_dir()
    now = datetime.now(timezone.utc).isoformat()

    state = SessionState(
        id=sid,
        status=StoredStatus.ACTIVE,
        pid=None,  # filled after launch
        created_at=now,
        launcher=LauncherInfo(
            tool=launcher,
            version=launcher_version,
        ),
        project=ProjectInfo(
            cwd=str(resolved_cwd),
            git_branch=detected_branch,
            git_repo=detected_repo,
        ),
        external_links=ExternalLinks(
            linear_issue_id=linear_issue_id,
            linear_issue_url=linear_issue_url,
            pr_url=pr_url,
        ),
        claude=ClaudeInfo(
            profile=profile_config_dir,
            cli_flags=default_flags + cli_flags,
            name=display_name,
            system_prompt_file=str(system_prompt_file) if system_prompt_file else None,
        ),
        tags={"process_id": process_id},
    )
    write_state(state)

    # Launch terminal -- clean up the state file if the launch fails
    adapter = PtyxisAdapter()
    try:
        pid = adapter.launch(
            session_id=sid,
            name=display_name,
            cwd=resolved_cwd,
            claude_command=claude_cmd,
            env=env,
        )
    except BaseException:
        delete_state(sid)
        raise

    # Update state with the terminal PID
    state.pid = pid
    write_state(state)

    return sid


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def run_launch(args: list[str]) -> None:
    """Launch a new Claude Code session without the TUI (CLI wrapper)."""
    parser = _build_parser()
    opts = parser.parse_args(args)

    # Track whether --cwd was explicitly provided so --pre-launch-cmd can
    # fill it in only when the caller didn't set it.
    cwd_was_explicit = opts.cwd is not _CWD_DEFAULT
    if not cwd_was_explicit:
        opts.cwd = Path(os.getcwd())

    # Validate --env pairs before handing off
    extra_env: dict[str, str] | None = None
    if opts.env:
        extra_env = {}
        for pair in opts.env:
            if "=" not in pair:
                print(f"Error: --env value must be KEY=VALUE, got: {pair}", file=sys.stderr)
                sys.exit(1)
            key, value = pair.split("=", 1)
            extra_env[key] = value

    # Run pre-launch command if provided. Parse stdout for key=value defaults
    # that fill in any CLI flags the caller didn't set explicitly.
    if opts.pre_launch_cmd:
        try:
            pre = subprocess.run(
                opts.pre_launch_cmd, shell=True, capture_output=True, text=True,
                timeout=30,
            )
        except subprocess.TimeoutExpired:
            print(
                "Error: --pre-launch-cmd timed out after 30 seconds",
                file=sys.stderr,
            )
            sys.exit(1)
        if pre.returncode != 0:
            if pre.stderr.strip():
                print(pre.stderr.strip(), file=sys.stderr)
            print(
                f"Error: --pre-launch-cmd exited with code {pre.returncode}",
                file=sys.stderr,
            )
            sys.exit(pre.returncode)

        # Parse key=value lines from stdout to fill in unset parameters
        for line in pre.stdout.splitlines():
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if key == "worktree" and not cwd_was_explicit:
                opts.cwd = Path(value)
            elif key == "context" and opts.system_prompt_file is None and value:
                opts.system_prompt_file = Path(value)
            elif key == "linear" and opts.linear_issue_id is None and value:
                opts.linear_issue_id = value

    # Validate cwd (may have been set by --pre-launch-cmd) before proceeding
    cwd = opts.cwd.resolve()
    if not cwd.is_dir():
        print(f"Error: --cwd path does not exist or is not a directory: {cwd}", file=sys.stderr)
        sys.exit(1)

    # Warn about missing system prompt file (launch_session silently skips it)
    if opts.system_prompt_file and not opts.system_prompt_file.resolve().is_file():
        print(
            f"Warning: --system-prompt-file does not exist: {opts.system_prompt_file.resolve()}",
            file=sys.stderr,
        )

    # Resolve profile name string to a Profile object for launch_session
    resolved_profile = None
    if opts.profile:
        resolved_profile = read_profile(opts.profile)
    else:
        resolved_profile = get_default_profile()

    session_id = launch_session(
        cwd=opts.cwd,
        profile=resolved_profile,
        flags=opts.flags,
        no_mcp=opts.no_mcp,
        name=opts.name,
        session_id=opts.session_id,
        launcher=opts.launcher,
        launcher_version=opts.launcher_version,
        branch=opts.branch,
        repo=opts.repo,
        linear_issue_id=opts.linear_issue_id,
        linear_issue_url=opts.linear_url,
        pr_url=opts.pr_url,
        system_prompt_file=opts.system_prompt_file,
        extra_env=extra_env,
    )

    # Print the session UUID so callers can capture it
    print(session_id)
