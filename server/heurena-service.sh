#!/usr/bin/env bash
# Control the local Heurena service and its sandbox.
#
#   ./heurena.sh start     start the server (and the sandbox in WSL)
#   ./heurena.sh stop      stop both
#   ./heurena.sh restart   stop, then start
#   ./heurena.sh status    what is running, and the last few log lines
#   ./heurena.sh logs      follow the server log
#
# The server runs in this Git Bash, not as a Windows service: closing this
# terminal stops it. `nohup` keeps it alive between commands in one session,
# which is what "in the background" means here.

set -u

SERVER_DIR="/d/Fatalis/Projects/Heurena/server"
DATA_DIR="/c/Users/robot/heurena-data"
DB="$DATA_DIR/heurena.db"
# 后端让位给本地 Caddy：Caddy 占 8443（穿透指向它），后端退到 8081。
# 想改回来就设 HEURENA_BACKEND_PORT 覆盖。
PORT=${HEURENA_BACKEND_PORT:-8081}
PY="$SERVER_DIR/.venv-win/Scripts/python.exe"
WEB_DIST="/d/Fatalis/Projects/Heurena/web/dist"
SERVER_LOG="$DATA_DIR/server.log"
PIDFILE="$DATA_DIR/server.pid"
WSL_DISTRO="Ubuntu-24.04"
# The address WSL uses to reach this machine. Not 127.0.0.1: WSL has its own.
HOST_IP="192.168.1.107"

server_pid() {
    # The pidfile can go stale (a crash, a reboot); the listening socket is
    # the truth, so it is checked first.
    netstat -ano 2>/dev/null | grep ":$PORT " | grep LISTENING \
        | awk '{print $5}' | head -1
}

sandbox_running() {
    wsl -d "$WSL_DISTRO" --user root -- bash -c \
        'systemctl is-active --quiet heurena-sandbox' 2>/dev/null
}

start_server() {
    local pid
    pid=$(server_pid)
    if [ -n "$pid" ]; then
        echo "server already running on :$PORT (pid $pid)"
        return 0
    fi
    mkdir -p "$DATA_DIR"
    echo "starting the server on :$PORT"
    # Every stream is redirected, and the whole thing runs in a subshell that
    # exits immediately. Without `</dev/null` and the explicit `>/dev/null`,
    # the daemon inherits this script's stdout -- so a caller piping the
    # script's output (`| tail`) never sees EOF, because the pipe stays open
    # in a process that lives forever.
    #
    # `--static-dir` is not optional in practice: without it the server
    # answers the API but serves no frontend, and every page load returns a
    # 404. It was missing here for a while, so a restart through this script
    # took the site down while the API looked healthy.
    (
        cd "$SERVER_DIR" || exit 1
        export PYTHONPATH=src PYTHONUNBUFFERED=1
        "$PY" -m heurena_server \
            --db "$DB" \
            --problems-dir problems \
            --static-dir "$WEB_DIST" \
            --host 0.0.0.0 --port "$PORT" \
            --log-level info \
            < /dev/null >> "$SERVER_LOG" 2>&1 &
        echo $! > "$PIDFILE"
    ) > /dev/null 2>&1

    local waited=0
    until [ -n "$(server_pid)" ]; do
        sleep 0.5
        waited=$((waited + 1))
        if [ "$waited" -gt 40 ]; then
            echo "server did not come up; last lines:" >&2
            tail -20 "$SERVER_LOG" >&2
            return 1
        fi
    done
    echo "server up (pid $(server_pid))"
}

start_sandbox() {
    if sandbox_running; then
        echo "sandbox already running (systemd)"
        return 0
    fi
    echo "starting the sandbox (systemd)"
    # Run under systemd rather than as a child of `wsl bash -c`. WSL tears the
    # distro down when the last wsl.exe session ends, so a process started
    # with `nohup ... &` inside a one-shot command does not survive -- it
    # vanishes and takes its log with it. systemd is PID 1 here and keeps it.
    wsl -d "$WSL_DISTRO" --user root -- bash -c \
        'systemctl start heurena-sandbox' < /dev/null > /dev/null 2>&1

    local waited=0
    until sandbox_running; do
        sleep 1
        waited=$((waited + 1))
        if [ "$waited" -gt 20 ]; then
            echo "sandbox did not start; check:" >&2
            echo "  wsl -d $WSL_DISTRO --user root -- journalctl -u heurena-sandbox -n 30" >&2
            return 1
        fi
    done
    echo "sandbox up"
}

stop_server() {
    local pid
    pid=$(server_pid)
    if [ -z "$pid" ]; then
        echo "server not running"
        rm -f "$PIDFILE"
        return 0
    fi
    echo "stopping the server (pid $pid)"
    taskkill //F //PID "$pid" > /dev/null 2>&1 || true
    rm -f "$PIDFILE"
    local waited=0
    until [ -z "$(server_pid)" ]; do
        sleep 0.5
        waited=$((waited + 1))
        [ "$waited" -gt 20 ] && { echo "could not stop the server" >&2; return 1; }
    done
    echo "server stopped"
}

stop_sandbox() {
    if ! sandbox_running; then
        echo "sandbox not running"
        return 0
    fi
    echo "stopping the sandbox"
    wsl -d "$WSL_DISTRO" --user root -- bash -c \
        'systemctl stop heurena-sandbox' < /dev/null > /dev/null 2>&1
    echo "sandbox stopped"
}

status() {
    local pid
    pid=$(server_pid)
    if [ -n "$pid" ]; then
        echo "server    running on :$PORT (pid $pid)"
        local code
        code=$(curl -s -o /dev/null -w '%{http_code}' -m 3 \
               "http://127.0.0.1:$PORT/api/problems" 2>/dev/null)
        echo "health    GET /api/problems -> ${code:-no answer}"
    else
        echo "server    not running"
    fi
    if sandbox_running; then
        echo "sandbox   running (systemd, WSL)"
    else
        echo "sandbox   not running"
    fi
    echo "database  $DB"
    echo
    echo "last server activity:"
    tail -5 "$SERVER_LOG" 2>/dev/null | sed 's/^/  /' || echo "  (no log yet)"
}

case "${1:-status}" in
    start)   start_server && start_sandbox ;;
    stop)    stop_sandbox; stop_server ;;
    restart) stop_sandbox; stop_server; sleep 1; start_server && start_sandbox ;;
    status)  status ;;
    logs)    tail -f "$SERVER_LOG" ;;
    sandbox-logs)
             wsl -d "$WSL_DISTRO" --user root -- bash -c \
                 'tail -f /var/log/heurena-sandbox.log' ;;
    *)
        echo "usage: $0 {start|stop|restart|status|logs|sandbox-logs}" >&2
        exit 2
        ;;
esac