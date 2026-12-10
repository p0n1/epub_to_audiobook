#!/bin/sh

if [ $# -eq 0 ] || { [ "$1" = "--host" ] || [ "$1" = "--port" ]; }; then
    echo "Starting Web UI"
    exec python3 /app_src/main_ui.py "$@"
elif [ "$1" = "python3" ] || [ "$1" = "python" ]; then
    echo "Starting Python command"
    exec "$@"
else
    echo "Starting CLI conversion"
    exec python3 /app_src/main.py "$@"
fi
