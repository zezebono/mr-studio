#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
PORT="${KARAOKE_PORT:-8000}"

echo "=========================================="
echo "  AI Studio Karaoke (Mac mini M4 Engine)"
echo "=========================================="
echo "  Local:  http://localhost:${PORT}"
LAN_IP=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)
if [ -n "${LAN_IP}" ]; then
  echo "  Wi-Fi:  http://${LAN_IP}:${PORT}"
fi
LOCAL_HOST=$(scutil --get LocalHostName 2>/dev/null || hostname)
echo "  Mac/iOS: http://${LOCAL_HOST}.local:${PORT}"
echo "=========================================="

exec .venv/bin/uvicorn backend.main:app --host 0.0.0.0 --port "${PORT}"
