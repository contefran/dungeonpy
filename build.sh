#!/usr/bin/env bash
# Build DungeonPy into two self-contained folders:
#   dist/dungeonpy/         the full package, for the DM
#   dist/dungeonpy-player/  the player edition: the same program without maps
#                           and saves, which only connects to a DM's session
# Usage: ./build.sh
set -e

echo "[build] Installing PyInstaller if needed..."
pip install pyinstaller --quiet

echo "[build] Running PyInstaller..."
pyinstaller dungeonpy.spec --noconfirm

DIST=dist/dungeonpy
PLAYER=dist/dungeonpy-player

# The player edition starts from the bare program, before anything is added
# to it: it never holds a map or a save.  The marker file is what makes the
# program open on the connection form and refuse to host.
echo "[build] Staging the player edition..."
rm -rf "$PLAYER"
cp -r "$DIST" "$PLAYER"
cp -r Assets "$PLAYER/"
touch "$PLAYER/player_edition"

echo "[build] Copying external assets..."
cp -r Assets   "$DIST/"
cp -r Maps     "$DIST/"

# Savegames/ must be writable at runtime; ship the example sessions
mkdir -p "$DIST/Savegames"
cp Savegames/combat_tracker_example.json "$DIST/Savegames/"
cp Savegames/open_map.json "$DIST/Savegames/"

# Copy example data if present
[ -d Data ] && cp -r Data "$DIST/"

echo ""
echo "[build] Done."
echo "        Full package (DM):  $DIST/"
echo "        Player edition:     $PLAYER/   (no Maps/, no Savegames/)"
echo "        Launch (DM):     $DIST/dungeonpy --mode dm"
echo "        Launch (player): $PLAYER/dungeonpy"
echo "        API docs:        docs/api/index.html"
