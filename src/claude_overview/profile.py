"""Profile management CLI (``claude-overview profile <subcommand>``).

Provides commands to list, add, remove, and configure profiles that map
to distinct Claude Code config directories.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from claude_overview.state.profile import (
    Profile,
    delete_profile,
    read_all_profiles,
    read_config,
    read_profile,
    write_config,
    write_profile,
)


# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="claude-overview profile",
        description="Manage Claude Code profiles.",
    )
    sub = p.add_subparsers(dest="subcommand")

    # list
    sub.add_parser("list", help="List all profiles")

    # add
    add_p = sub.add_parser("add", help="Register a new profile")
    add_p.add_argument("name", help="Profile name (e.g. 'personal', 'work')")
    add_p.add_argument(
        "--config-dir",
        required=True,
        type=Path,
        help="Path to the Claude config directory (e.g. ~/.claude-personal)",
    )
    add_p.add_argument("--gh-user", default=None, help="GitHub username for token resolution")

    # remove
    rm_p = sub.add_parser("remove", help="Unregister a profile (does not delete config dir)")
    rm_p.add_argument("name", help="Profile name to remove")

    # default
    def_p = sub.add_parser("default", help="Set the default profile")
    def_p.add_argument("name", help="Profile name to set as default")

    # sync
    sub.add_parser("sync", help="Sync shared resources to all profiles")

    return p


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------


def _cmd_list() -> None:
    """Print a table of all registered profiles."""
    profiles = read_all_profiles()
    if not profiles:
        print("No profiles registered. Use 'claude-overview profile add' to create one.")
        return

    config = read_config()
    default_name = config.default_profile

    # Compute column widths
    name_width = max(len(p.name) for p in profiles)
    dir_width = max(len(p.claude_config_dir) for p in profiles)
    # Minimum widths for readability
    name_width = max(name_width, 4)
    dir_width = max(dir_width, 10)

    # Header
    # The "  " prefix leaves room for the default marker column
    header = f"  {'NAME':<{name_width}}  {'CONFIG DIR':<{dir_width}}  GH USER"
    print(header)
    print("  " + "-" * (len(header) - 2))

    for p in sorted(profiles, key=lambda x: x.name):
        marker = "* " if p.name == default_name else "  "
        gh = p.gh_user or ""
        print(f"{marker}{p.name:<{name_width}}  {p.claude_config_dir:<{dir_width}}  {gh}")


def _cmd_add(name: str, config_dir: Path, gh_user: str | None) -> None:
    """Register a new profile."""
    resolved = config_dir.expanduser().resolve()
    if not resolved.is_dir():
        print(f"Error: config directory does not exist: {resolved}", file=sys.stderr)
        sys.exit(1)

    # Check if profile already exists
    existing = read_profile(name)
    if existing is not None:
        print(f"Error: profile '{name}' already exists.", file=sys.stderr)
        sys.exit(1)

    profile = Profile(name=name, claude_config_dir=str(resolved), gh_user=gh_user)
    write_profile(profile)

    # Auto-set as default if it's the first profile
    config = read_config()
    all_profiles = read_all_profiles()
    if len(all_profiles) == 1:
        config.default_profile = name
        write_config(config)
        print(f"Added profile '{name}' (set as default).")
    else:
        print(f"Added profile '{name}'.")


def _cmd_remove(name: str) -> None:
    """Unregister a profile."""
    if not delete_profile(name):
        print(f"Error: profile '{name}' not found.", file=sys.stderr)
        sys.exit(1)

    # Clear default if we just removed it
    config = read_config()
    if config.default_profile == name:
        config.default_profile = None
        write_config(config)

    print(f"Removed profile '{name}'.")


def _cmd_default(name: str) -> None:
    """Set the default profile."""
    profile = read_profile(name)
    if profile is None:
        print(f"Error: profile '{name}' not found.", file=sys.stderr)
        sys.exit(1)

    config = read_config()
    config.default_profile = name
    write_config(config)
    print(f"Default profile set to '{name}'.")


def _cmd_sync() -> None:
    """Sync shared resources to all profiles (placeholder)."""
    print("Syncing shared resources...")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def run_profile(args: list[str]) -> None:
    """Route to the appropriate profile subcommand."""
    parser = _build_parser()
    opts = parser.parse_args(args)

    if opts.subcommand is None:
        parser.print_help()
        sys.exit(1)

    if opts.subcommand == "list":
        _cmd_list()
    elif opts.subcommand == "add":
        _cmd_add(opts.name, opts.config_dir, opts.gh_user)
    elif opts.subcommand == "remove":
        _cmd_remove(opts.name)
    elif opts.subcommand == "default":
        _cmd_default(opts.name)
    elif opts.subcommand == "sync":
        _cmd_sync()
