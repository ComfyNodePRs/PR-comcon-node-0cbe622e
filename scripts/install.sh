#!/bin/bash
set -e

echo "============================================"
echo "  Comcon Custom Node Installer (Linux/macOS)"
echo "============================================"
echo

NODE_DIR="$(cd "$(dirname "$0")/.." && pwd)"

# Find the Python that RUNS ComfyUI (PRE-BETA A5): COMCON_PYTHON, then a venv
# next to ComfyUI (this file is <ComfyUI>/custom_nodes/comcon-node/scripts/install.sh),
# then the active virtualenv, then python3 / python on PATH.
PYTHON="${COMCON_PYTHON:-}"
COMFY_DIR="$(cd "$NODE_DIR/../.." && pwd)"
if [ -z "$PYTHON" ]; then
    for cand in "$COMFY_DIR/venv/bin/python" "$COMFY_DIR/.venv/bin/python" \
                "${VIRTUAL_ENV:+$VIRTUAL_ENV/bin/python}"; do
        if [ -n "$cand" ] && [ -x "$cand" ]; then
            PYTHON="$cand"
            break
        fi
    done
fi
if [ -z "$PYTHON" ]; then
    for cmd in python3 python; do
        if command -v "$cmd" &>/dev/null; then
            PYTHON="$cmd"
            break
        fi
    done
fi

if [ -z "$PYTHON" ]; then
    echo "ERROR: Python not found. Please install Python 3.10+ and add it to PATH."
    exit 1
fi

echo "Using: $PYTHON"
"$PYTHON" --version
echo

echo "Installing dependencies..."
"$PYTHON" -m pip install -r "$NODE_DIR/requirements.txt" --quiet --disable-pip-version-check

# Create data directory
if [ "$(uname)" = "Darwin" ]; then
    DATA_DIR="$HOME/Library/Application Support/Comcon"
else
    DATA_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/Comcon"
fi
mkdir -p "$DATA_DIR"

echo
echo "Done! Config location: $DATA_DIR/"
echo "Restart ComfyUI to activate Comcon live sync."
