"""CLI entry point for the `claude-overview` command.

Routes subcommands to their handlers using lazy imports so that
non-interactive commands (launch, check) never pull in GTK or Textual.
"""

from __future__ import annotations


def _print_help() -> None:
    print(
        "claude-overview -- Claude Code Session Manager\n"
        "\n"
        "Usage:\n"
        "  claude-overview              Interactive GUI (default)\n"
        "  claude-overview gui          Interactive GUI (explicit)\n"
        "  claude-overview tui          Interactive TUI\n"
        "  claude-overview launch       Launch a new session (non-interactive)\n"
        "  claude-overview check        Health diagnostics\n"
        "  claude-overview profile      Manage profiles\n"
        "  claude-overview help         Show this help\n"
        "\n"
        "See the README for keybindings and features."
    )


def main() -> None:
    import sys

    if len(sys.argv) > 1:
        cmd = sys.argv[1]

        if cmd == "gui":
            from claude_overview.gui.app import run_gui

            run_gui()
            return

        if cmd == "tui":
            from claude_overview.tui import OverviewApp

            OverviewApp().run()
            return

        if cmd == "launch":
            # Lazy import: avoids pulling in Textual/GTK for non-interactive use.
            from claude_overview.launch import run_launch

            run_launch(sys.argv[2:])
            return

        if cmd == "check":
            from claude_overview.check import run_check

            run_check()
            return

        if cmd == "profile":
            from claude_overview.profile import run_profile

            run_profile(sys.argv[2:])
            return

        if cmd in ("help", "--help", "-h"):
            _print_help()
            return

        # Unknown subcommand -- show help and exit with error.
        print(f"Unknown command: {cmd}\n")
        _print_help()
        sys.exit(1)

    # No arguments: launch the interactive GUI.
    from claude_overview.gui.app import run_gui

    run_gui()
