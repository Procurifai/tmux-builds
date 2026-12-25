#!/usr/bin/env bash
set -euo pipefail

if [[ -z "${PREFIX:-}" ]]; then
    echo "Error: PREFIX must be set"
    exit 1
fi

file "$PREFIX/bin/tmux"

if [[ "$(uname)" == "Darwin" ]]; then
    otool -L "$PREFIX/bin/tmux"
else
    ldd "$PREFIX/bin/tmux" || true
fi

echo "Starting a test tmux session..."
"$PREFIX/bin/tmux" new-session -d -s test

echo "Checking Sixel support..."
SIXEL="$("$PREFIX/bin/tmux" display-message -p '#{sixel_support}')"
echo "sixel_support=$SIXEL"
if [[ "$SIXEL" != "1" ]]; then
    echo "Error: this tmux was built without Sixel" >&2
    exit 1
fi

echo "Listing tmux sessions..."
"$PREFIX/bin/tmux" ls

echo "Killing test tmux session..."
"$PREFIX/bin/tmux" kill-session -t test
