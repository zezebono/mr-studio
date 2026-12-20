#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"
PORT="${KARAOKE_PORT:-8000}"
DATA_DIR="$(pwd)/data"
PIN_FILE="${DATA_DIR}/.pin"
PUBLIC_URL_FILE="${DATA_DIR}/.public_url"
CF_LOG="${DATA_DIR}/.cloudflared.log"

mkdir -p "${DATA_DIR}"

# 1. Configure PIN (argument > env var > saved data/.pin > auto-generate 6-digit PIN)
if [ "${1:-}" != "" ]; then
  PIN="$1"
  printf "%s\n" "${PIN}" > "${PIN_FILE}"
  chmod 600 "${PIN_FILE}"
elif [ "${KARAOKE_PIN:-}" != "" ]; then
  PIN="${KARAOKE_PIN}"
elif [ -f "${PIN_FILE}" ]; then
  PIN="$(cat "${PIN_FILE}" | tr -d '[:space:]')"
else
  PIN="$(python3 -c 'import secrets; print(f"{secrets.randbelow(900000)+100000}")')"
  printf "%s\n" "${PIN}" > "${PIN_FILE}"
  chmod 600 "${PIN_FILE}"
fi

if ! command -v cloudflared >/dev/null 2>&1; then
  echo "❌ cloudflared가 설치되어 있지 않습니다. 먼저 설치해 주세요: brew install cloudflared"
  exit 1
fi

rm -f "${PUBLIC_URL_FILE}" "${CF_LOG}"

UVICORN_PID=""
CF_PID=""
CAFF_PID=""

cleanup() {
  echo ""
  echo "🛑 MR Studio 외부 접속 서버를 종료하는 중..."
  rm -f "${PUBLIC_URL_FILE}"
  [ -n "${CF_PID}" ] && kill "${CF_PID}" 2>/dev/null || true
  [ -n "${UVICORN_PID}" ] && kill "${UVICORN_PID}" 2>/dev/null || true
  [ -n "${CAFF_PID}" ] && kill "${CAFF_PID}" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT

# Keep Mac mini awake while remote karaoke server is running
if command -v caffeinate >/dev/null 2>&1; then
  caffeinate -i -w $$ >/dev/null 2>&1 &
  CAFF_PID=$!
fi

echo "🚀 MR Studio 로컬 서버 시작 중 (포트 ${PORT})..."
KARAOKE_PIN="${PIN}" KARAOKE_PORT="${PORT}" \
  .venv/bin/uvicorn backend.main:app --host 0.0.0.0 --port "${PORT}" &
UVICORN_PID=$!

# Wait until FastAPI is ready
for _ in $(seq 1 40); do
  if curl -s "http://127.0.0.1:${PORT}/api/auth/status" >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

echo "🌐 Cloudflare HTTPS 터널 연결 중..."
cloudflared tunnel --url "http://127.0.0.1:${PORT}" --no-autoupdate > "${CF_LOG}" 2>&1 &
CF_PID=$!

PUBLIC_URL=""
for _ in $(seq 1 60); do
  if [ -f "${CF_LOG}" ]; then
    PUBLIC_URL="$(grep -Eo 'https://[a-zA-Z0-9-]+\.trycloudflare\.com' "${CF_LOG}" | head -n 1 || true)"
    if [ -n "${PUBLIC_URL}" ]; then
      break
    fi
  fi
  sleep 0.5
done

echo ""
echo "=========================================================="
echo "  🎤 MR Studio · 외부 접속 모드 실행 완료 (Mac mini M4)"
echo "=========================================================="
if [ -n "${PUBLIC_URL}" ]; then
  printf "%s\n" "${PUBLIC_URL}" > "${PUBLIC_URL_FILE}"
  echo "  🌐 외부 접속 주소 (아이폰 · 안드로이드 · PC 어디서나):"
  echo "     ${PUBLIC_URL}"
else
  echo "  ⚠️ 터널 주소를 아직 가져오지 못했습니다. 로그 확인: ${CF_LOG}"
fi
echo ""
echo "  🔑 접속 비밀번호 (PIN): ${PIN}"
echo "     (변경하려면: ./run-remote.sh 새비밀번호)"
echo ""
echo "  🏠 집 Wi-Fi 로컬 주소:  http://localhost:${PORT}"
echo "  💤 절전 방지(caffeinate) 활성화됨 · 종료: Ctrl+C"
echo "=========================================================="
echo ""

wait "${UVICORN_PID}"
