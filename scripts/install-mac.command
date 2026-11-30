#!/bin/bash
# Double-clickable macOS installer for Comcon custom node.
# This wrapper runs install.sh from the same directory.

cd "$(dirname "$0")"
bash ./install.sh
echo
echo "You can close this window now."
read -p "Press Enter to exit..."
