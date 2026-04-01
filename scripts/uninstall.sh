#!/usr/bin/env bash
# Disable and remove the Claude Overview GNOME Shell extension symlink.
# Usage: ./scripts/uninstall.sh

set -euo pipefail

UUID="claude-overview@smmh.dev"
DEST_DIR="$HOME/.local/share/gnome-shell/extensions/$UUID"

# Disable the extension (ignore errors if already disabled or shell not running)
gnome-extensions disable "$UUID" 2>/dev/null || true

# Remove the symlink
if [ -L "$DEST_DIR" ]; then
    rm "$DEST_DIR"
    echo "Removed symlink $DEST_DIR"
elif [ -d "$DEST_DIR" ]; then
    echo "Warning: $DEST_DIR is a directory, not a symlink. Remove it manually."
    exit 1
else
    echo "Nothing to remove: $DEST_DIR does not exist."
fi

echo ""
echo "Done. Log out and back in to complete removal."
