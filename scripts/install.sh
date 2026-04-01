#!/usr/bin/env bash
# Install/reinstall Claude Overview GNOME Shell extension via symlink.
# Usage: ./scripts/install.sh
# After install, restart GNOME Shell (log out/in on Wayland) and enable:
#   gnome-extensions enable claude-overview@smmh.dev

set -euo pipefail

UUID="claude-overview@smmh.dev"
SRC_DIR="$(cd "$(dirname "$0")/../gnome-extension" && pwd)"
DEST_DIR="$HOME/.local/share/gnome-shell/extensions/$UUID"

# Create symlink (remove stale one if present)
if [ -L "$DEST_DIR" ]; then
    rm "$DEST_DIR"
elif [ -d "$DEST_DIR" ]; then
    echo "Error: $DEST_DIR exists and is not a symlink. Remove it manually."
    exit 1
fi

mkdir -p "$(dirname "$DEST_DIR")"
ln -s "$SRC_DIR" "$DEST_DIR"
echo "Symlinked $DEST_DIR -> $SRC_DIR"

echo ""
echo "Done. To activate:"
echo "  1. Log out and back in (required on Wayland)"
echo "  2. gnome-extensions enable $UUID"
