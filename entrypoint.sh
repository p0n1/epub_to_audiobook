#!/bin/sh

# Arbitrary NAS UIDs may have no passwd entry or writable home.
if [ ! -d "$TMPDIR" ] || [ ! -w "$TMPDIR" ]; then
    export TMPDIR=/tmp
fi
if [ ! -d "$HOME" ] || [ ! -w "$HOME" ]; then
    HOME=$(mktemp -d "$TMPDIR/eta-home.XXXXXXXX") || exit 1
    export HOME
fi

if [ $# -eq 0 ] || { [ "$1" = "--host" ] || [ "$1" = "--port" ]; }; then
    echo "Starting Web UI"
    exec python3 /app_src/main_ui.py "$@"
elif [ "$1" = "python3" ] || [ "$1" = "python" ] || [ "$1" = "epub-to-audiobook" ] || [ "$1" = "epub-to-audiobook-ui" ]; then
    echo "Starting Python command"
    exec "$@"
else
    echo "Starting CLI conversion"
    exec python3 /app_src/main.py "$@"
fi
