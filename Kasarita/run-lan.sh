#!/usr/bin/env bash
set -e

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

if [ -n "${PYTHON:-}" ]; then
  PYTHON_BIN=$PYTHON
elif [ -x "$ROOT/backend/.venv/Scripts/python.exe" ]; then
  PYTHON_BIN="$ROOT/backend/.venv/Scripts/python.exe"
elif [ -x "$ROOT/backend/.venv/bin/python" ]; then
  PYTHON_BIN="$ROOT/backend/.venv/bin/python"
else
  PYTHON_BIN=python
fi

if [ -z "${LAN_IP:-}" ]; then
  LAN_IP=$("$PYTHON_BIN" -c 'import socket; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("1.1.1.1", 80)); print(s.getsockname()[0]); s.close()')
fi

if [ -z "$LAN_IP" ] || [ "$LAN_IP" = "127.0.0.1" ]; then
  echo "Could not determine a LAN IP. Set LAN_IP manually and retry."
  exit 1
fi

backend_pid=
cleanup() {
  if [ -n "$backend_pid" ]; then
    kill "$backend_pid" 2>/dev/null || true
    wait "$backend_pid" 2>/dev/null || true
  fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

(
  cd "$ROOT/backend"
  exec "$PYTHON_BIN" -m uvicorn app.main:app --host 0.0.0.0 --port 8000
) &
backend_pid=$!

echo "Phone URL: http://$LAN_IP:5173"
echo "Allow ports 5173 and 8000 through Windows Firewall on Private networks if prompted."
echo "Keep this window open. Press Ctrl+C to stop the app."

cd "$ROOT/frontend"
VITE_API_URL="http://$LAN_IP:8000" npm run dev -- --host 0.0.0.0 --port 5173 --strictPort
