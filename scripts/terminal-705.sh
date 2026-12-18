#!/bin/bash
# Install as a versioned release's "mesh", next to the extracted MeshDeck wheel.
# ~/.local/bin/mesh points here. Keep the pre-upgrade launcher as mesh-original.
set -eu
umask 077
export XDG_DATA_HOME="$HOME/.local/share" XDG_STATE_HOME="$HOME/.local/state"
release=$(dirname "$(readlink -f "$0")")
if (( $# == 0 )); then set -- live; fi
if (( $# == 1 )) && [[ $1 == live || $1 == ui ]]; then
    set -- --socket "$XDG_STATE_HOME/meshdeck/meshdeck.sock" "$1"
elif [[ $1 != --demo && ${!#} != ui && ${!#} != live ]]; then
    exec "$release/mesh-original" "$@"
fi
exec "$HOME/.local/opt/meshdeck/bin/python3" -I -B -c '
import sys
sys.path.insert(0, sys.argv.pop(1))
from meshdeck.cli import main
raise SystemExit(main())
' "$release" "$@"
