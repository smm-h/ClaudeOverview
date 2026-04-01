#!/usr/bin/env python3
"""Retroactively set the Claude profile on all existing session state files.

Usage:
    uv run scripts/set_profile.py ~/.claude-personal

Only updates sessions where claude.profile is currently None.
"""

import sys
from pathlib import Path

from claude_overview.state.store import read_all_states, write_state


def main() -> None:
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <profile-path>", file=sys.stderr)
        print(f"Example: uv run {sys.argv[0]} ~/.claude-personal", file=sys.stderr)
        sys.exit(1)

    profile = str(Path(sys.argv[1]).expanduser())
    states = read_all_states()
    total = len(states)
    updated = 0

    for state in states:
        if state.claude.profile is None:
            state.claude.profile = profile
            write_state(state)
            print(f"Updated session {state.id[:8]}: profile set to {profile}")
            updated += 1

    print(f"Updated {updated} of {total} sessions")


if __name__ == "__main__":
    main()
