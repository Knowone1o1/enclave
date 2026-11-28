#!/bin/bash
# Enclave launcher for a Mac - runs entirely from the key (task 12, the Mac twin of start.ps1).
# Double-click "Start-Enclave-Mac.command" in the key's root folder (or this file in Enclave/).
# Everything (engine, models, temp files, memory vault) stays on the key; when you quit,
# the engine is stopped and temp files are deleted. Steps for the first run: docs/MAC.md.
#
# Rule for this file: it never writes outside the key folder ($ROOT). tests/test_mac_launcher.py
# checks every place it writes to.

# The whole script runs inside main(), so bash has read all of it before anything starts
# (bash otherwise reads a script bit by bit, and the key may be ejected at the end).
main() {
    ROOT="$(cd "$(dirname "$0")" && pwd -P)"          # .../Enclave on the key
    START=$(date +%s)

    # ---- pick the right engine for this Mac
    case "$(uname -m)" in
        arm64) ARCH="arm64" ;;                        # Apple silicon (M1, M2, ...)
        *)     ARCH="x64" ;;                          # older Intel Macs
    esac
    PY="$ROOT/runtime/python-mac-$ARCH/bin/python3"
    OLLAMA="$ROOT/runtime/ollama-mac/ollama"
    if [ ! -x "$PY" ] || [ ! -x "$OLLAMA" ]; then
        echo "This Enclave key isn't set up for this kind of Mac yet ($ARCH)."
        echo "Follow docs/MAC.md, step 1, to add the Mac engine to the key."
        exit 1
    fi

    TMP_DIR="$ROOT/tmp"
    KEY_HOME="$ROOT/home"
    PORT="${ENCLAVE_ENGINE_PORT:-11435}"   # not Ollama's usual 11434, so we never clash with an Ollama on this Mac

    # ---- already running from this key (window was closed)? Just show the window again.
    RUN_FILE="$TMP_DIR/enclave-running.json"
    if [ -f "$RUN_FILE" ]; then
        RUN_INFO="$("$PY" -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print(int(d["port"])); print(d["wake"])' "$RUN_FILE" 2>/dev/null)"
        RUN_PORT="$(echo "$RUN_INFO" | sed -n 1p)"
        RUN_WAKE="$(echo "$RUN_INFO" | sed -n 2p)"
        if [ -n "$RUN_PORT" ] && curl -s -f -m 5 -X POST -H "X-Enclave-Wake: $RUN_WAKE" \
                -H "Content-Type: application/json" -d "{}" "http://127.0.0.1:$RUN_PORT/api/wake" >/dev/null 2>&1; then
            exit 0
        fi
        rm -f "$TMP_DIR/enclave-running.json"   # left over from a crash: start fresh
    fi

    # ---- remember what the Mac looked like, to prove we left no traces
    REAL_HOME="$HOME"
    WATCH=("$REAL_HOME/.ollama" "$REAL_HOME/Library/Application Support/Ollama"
           "$REAL_HOME/Library/Caches/ollama" "$REAL_HOME/Library/Caches/com.apple.python")
    BEFORE="$(snapshot)"

    # ---- keep every file the engine and the app write on the key
    mkdir -p "$TMP_DIR" "$KEY_HOME"
    export OLLAMA_HOST="127.0.0.1:$PORT"
    export OLLAMA_MODELS="$ROOT/models"
    export OLLAMA_KEEP_ALIVE="24h"                    # stays loaded while Enclave runs in the background
    export OLLAMA_NUM_PARALLEL="$(ollama_parallel "$ROOT/config.json")"
    export TMPDIR="$TMP_DIR/"
    export HOME="$KEY_HOME"
    export XDG_CACHE_HOME="$KEY_HOME/.cache"
    export KEYSTONE_HOME="$ROOT/data"
    export KEYSTONE_ON_KEY="1"                        # the window offers "Eject key"
    export KEYSTONE_CONFIG="$ROOT/config.json"
    export KEYSTONE_OLLAMA_HOST="http://127.0.0.1:$PORT"
    export PYTHONPATH="$ROOT/runtime/lib-mac-$ARCH:$ROOT/app"
    export PYTHONDONTWRITEBYTECODE="1"
    export PYTHONNOUSERSITE="1"

    APP_EXIT=0
    ENGINE_PID=""
    trap cleanup EXIT
    trap 'exit 130' INT TERM HUP                      # Ctrl+C or closing Terminal still cleans up

    echo "Starting Enclave engine..."
    "$OLLAMA" serve >"$TMP_DIR/engine.out.log" 2>"$TMP_DIR/engine.err.log" &
    ENGINE_PID=$!

    READY=0
    for _ in $(seq 1 60); do
        if curl -s -f -m 2 "http://127.0.0.1:$PORT/api/tags" >/dev/null 2>&1; then READY=1; break; fi
        sleep 0.5
    done
    if [ "$READY" != 1 ]; then
        echo "The engine didn't start. Details:"
        tail -n 20 "$TMP_DIR/engine.err.log" 2>/dev/null
        exit 1
    fi
    echo "Engine ready after $(( $(date +%s) - START )) s."

    cd "$ROOT/app" || exit 1
    "$PY" -m keystone
    APP_EXIT=$?
    exit 0
}

# Same rule as Get-OllamaParallel in start.ps1: "ollama_parallel" from config.json,
# missing or odd values -> 1, at most 4 (every slot needs its own memory).
ollama_parallel() {
    "$PY" -I -c '
import json, sys
try:
    n = json.load(open(sys.argv[1], encoding="utf-8")).get("ollama_parallel")
    n = int(n) if not isinstance(n, bool) and str(n).strip().isdigit() else 0
except Exception:
    n = 0
print(min(n, 4) if n >= 1 else 1)' "$1" 2>/dev/null || echo 1
}

snapshot() {
    for p in "${WATCH[@]}"; do
        [ -e "$p" ] || continue
        stat -c '%n|%Y' "$p" 2>/dev/null || stat -f '%N|%m' "$p" 2>/dev/null
    done
}

stop_engine() {
    # stop the engine and any helper processes it started from the key
    local pid cmd
    [ -n "$ENGINE_PID" ] && kill "$ENGINE_PID" 2>/dev/null
    while read -r pid cmd; do
        case "$cmd" in "$ROOT"/*) kill "$pid" 2>/dev/null ;; esac
    done < <(ps -A -o pid=,command= 2>/dev/null)
    sleep 0.5
    while read -r pid cmd; do
        case "$cmd" in "$ROOT"/*) kill -9 "$pid" 2>/dev/null ;; esac
    done < <(ps -A -o pid=,command= 2>/dev/null)
}

eject_key() {
    # Settings -> Eject key: let macOS finish writing and eject it, so nothing is lost.
    case "$ROOT" in
        /Volumes/*) local rest="${ROOT#/Volumes/}"; local vol="/Volumes/${rest%%/*}" ;;
        *) echo "This Enclave folder isn't on a USB key, nothing to eject."; return ;;
    esac
    cd / || return
    # a separate process from outside the key, so the key isn't busy while it ejects
    nohup /bin/bash -c '
        sleep 1
        if diskutil eject "$1" >/dev/null 2>&1; then
            osascript -e "display notification \"Safe to unplug your Enclave key.\" with title \"Enclave\""
        else
            osascript -e "display notification \"Couldn'"'"'t eject the key: close Finder windows showing it, then eject it in Finder.\" with title \"Enclave\""
        fi' _ "$vol" >/dev/null 2>&1 &
}

cleanup() {
    trap - EXIT INT TERM HUP
    echo
    echo "Shutting down..."
    stop_engine
    cd / || true
    rm -rf "$TMP_DIR"
    local after; after="$(snapshot)"
    if [ "$BEFORE" = "$after" ]; then
        echo "No traces left on this Mac. You can eject the key."
    else
        echo "Warning: Ollama-related folders on this Mac changed while Enclave ran:"
        echo "$after" | sed 's/^/  /'
    fi
    if [ "$APP_EXIT" != 0 ] && [ "$APP_EXIT" != 75 ]; then
        echo "Enclave stopped with an error (code $APP_EXIT). The lines above say why."
    fi
    if [ "$APP_EXIT" = 75 ]; then eject_key; fi       # Settings -> Eject key (EJECT_EXIT in web.py)
}

main "$@"
exit 0
