#!/usr/bin/env bash

servers=()

cleanup() {
    trap '' INT TERM
    local pid deadline=$((SECONDS + 10))
    for pid in "${servers[@]}"; do
        kill -TERM -- "-$pid" 2>/dev/null || true
    done
    for pid in "${servers[@]}"; do
        while ((SECONDS < deadline)) && kill -0 -- "-$pid" 2>/dev/null; do
            sleep 0.1
        done
        kill -KILL -- "-$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    done
}

# Give each server a process group so cleanup reaches its child processes.
set -m
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

for target in api-dev vite; do
    make --no-print-directory "$target" </dev/null &
    servers+=("$!")
done

# macOS Bash 3.2 does not provide wait -n.
while true; do
    for pid in "${servers[@]}"; do
        if ! kill -0 "$pid" 2>/dev/null; then
            wait "$pid"
            exit "$?"
        fi
    done
    sleep 0.2
done
