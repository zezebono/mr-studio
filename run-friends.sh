#!/usr/bin/env bash
# MR Studio · Friends Invite-Code Mode (Local GPU + Cloudflare Zero Trust / Quick Tunnel)
set -euo pipefail

cd "$(dirname "$0")"
PORT="${KARAOKE_PORT:-8000}"
DATA_DIR="$(pwd)/data"
ENV_FILE="${DATA_DIR}/.env.friends"
PUBLIC_URL_FILE="${DATA_DIR}/.public_url"
MODE_FILE="${DATA_DIR}/.run_mode"
CF_LOG="${DATA_DIR}/.cloudflared.log"

mkdir -p "${DATA_DIR}"

# 1. Create starter data/.env.friends if missing
if [ ! -f "${ENV_FILE}" ]; then
  GEN_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
  cat > "${ENV_FILE}" <<EOF
# MR Studio 친구 초대 서버 설정 (이 파일은 .gitignore로 보호됩니다)
# 친구들에게 알려줄 가입 초대코드:
INVITE_CODE=friends2026

# 로그인 세션 서명 비밀키 (자동 생성 — 변경하지 마세요):
AUTH_SECRET=${GEN_SECRET}

# [선택] Cloudflare Zero Trust 고정 터널 설정 (아래 두 줄의 #을 지우고 값을 넣으면 주소가 영구 고정됩니다)
# CLOUDFLARE_TUNNEL_TOKEN=
# PUBLIC_URL=https://karaoke.yourdomain.com
EOF
  chmod 600 "${ENV_FILE}"
fi

# 2. Load data/.env.friends safely
set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a

# Optional CLI arg overrides and persists INVITE_CODE
if [ "${1:-}" != "" ]; then
  INVITE_CODE="$1"
  export INVITE_CODE
  python3 - "${ENV_FILE}" "${INVITE_CODE}" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1])
new_code = sys.argv[2]
lines = p.read_text(encoding="utf-8").splitlines()
replaced = False
out = []
for ln in lines:
    if ln.startswith("INVITE_CODE="):
        out.append(f"INVITE_CODE={new_code}")
        replaced = True
    else:
        out.append(ln)
if not replaced:
    out.insert(0, f"INVITE_CODE={new_code}")
p.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
fi

if [ -z "${INVITE_CODE:-}" ]; then
  INVITE_CODE="friends2026"
  export INVITE_CODE
fi

if [ -z "${AUTH_SECRET:-}" ]; then
  AUTH_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
  export AUTH_SECRET
fi

# Ensure PIN mode & cloud worker env vars do not interfere with local Friends Mode
unset KARAOKE_PIN MODAL_WORKER_URL R2_BUCKET || true

if ! command -v cloudflared >/dev/null 2>&1; then
  echo "❌ cloudflared가 설치되어 있지 않습니다. 먼저 설치해 주세요: brew install cloudflared"
  exit 1
fi

rm -f "${PUBLIC_URL_FILE}" "${CF_LOG}"
printf "friends\n" > "${MODE_FILE}"

UVICORN_PID=""
CF_PID=""
CAFF_PID=""

cleanup() {
  echo ""
  echo "🛑 MR Studio 친구 초대 서버를 종료하는 중..."
  rm -f "${PUBLIC_URL_FILE}" "${MODE_FILE}"
  [ -n "${CF_PID}" ] && kill "${CF_PID}" 2>/dev/null || true
  [ -n "${UVICORN_PID}" ] && kill "${UVICORN_PID}" 2>/dev/null || true
  [ -n "${CAFF_PID}" ] && kill "${CAFF_PID}" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT

# Keep Mac mini awake while serving friends
if command -v caffeinate >/dev/null 2>&1; then
  caffeinate -i -w $$ >/dev/null 2>&1 &
  CAFF_PID=$!
fi

echo "🚀 MR Studio 친구 초대 서버 시작 중 (포트 ${PORT})..."
INVITE_CODE="${INVITE_CODE}" AUTH_SECRET="${AUTH_SECRET}" ADMIN_INVITE_CODE="${ADMIN_INVITE_CODE:-}" KARAOKE_PORT="${PORT}" \
  .venv/bin/uvicorn backend.main:app --host 0.0.0.0 --port "${PORT}" &
UVICORN_PID=$!

# Wait until FastAPI is ready
for _ in $(seq 1 40); do
  if curl -s "http://127.0.0.1:${PORT}/api/auth/status" >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

FINAL_PUBLIC_URL=""
TUNNEL_MODE=""

if [ -n "${CLOUDFLARE_TUNNEL_TOKEN:-}" ]; then
  TUNNEL_MODE="Zero Trust 고정 터널"
  echo "🌐 Cloudflare Zero Trust 고정 터널 연결 중..."
  cloudflared tunnel --no-autoupdate run --token "${CLOUDFLARE_TUNNEL_TOKEN}" > "${CF_LOG}" 2>&1 &
  CF_PID=$!
  sleep 2
  FINAL_PUBLIC_URL="${PUBLIC_URL:-}"
else
  TUNNEL_MODE="Quick Tunnel (임시 HTTPS)"
  echo "🌐 Cloudflare Quick Tunnel 연결 중..."
  cloudflared tunnel --url "http://127.0.0.1:${PORT}" --no-autoupdate > "${CF_LOG}" 2>&1 &
  CF_PID=$!
  for _ in $(seq 1 60); do
    if [ -f "${CF_LOG}" ]; then
      FINAL_PUBLIC_URL="$(grep -Eo 'https://[a-zA-Z0-9-]+\.trycloudflare\.com' "${CF_LOG}" | head -n 1 || true)"
      if [ -n "${FINAL_PUBLIC_URL}" ]; then
        break
      fi
    fi
    sleep 0.5
  done
fi

if [ -n "${FINAL_PUBLIC_URL}" ]; then
  printf "%s\n" "${FINAL_PUBLIC_URL}" > "${PUBLIC_URL_FILE}"
fi

echo ""
echo "=========================================================="
echo "  🎤 MR Studio · 친구 초대 서버 실행 완료 (Mac mini M4)"
echo "=========================================================="
echo "  🔌 터널 방식: ${TUNNEL_MODE}"
if [ -n "${FINAL_PUBLIC_URL}" ]; then
  echo "  🌐 접속 주소: ${FINAL_PUBLIC_URL}"
elif [ -n "${CLOUDFLARE_TUNNEL_TOKEN:-}" ]; then
  echo "  🌐 접속 주소: Cloudflare Zero Trust에 연결한 도메인으로 접속하세요"
  echo "     (data/.env.friends에 PUBLIC_URL=https://... 를 적어두면 앱에도 표시됩니다)"
else
  echo "  ⚠️ 터널 주소를 아직 가져오지 못했습니다. 로그 확인: ${CF_LOG}"
fi
echo ""
echo "  🎟️ 친구 초대코드: ${INVITE_CODE}"
echo "     (변경하려면: ./run-friends.sh 새초대코드 또는 data/.env.friends 수정)"
echo ""
echo "  🏠 집 Wi-Fi 로컬 주소:  http://localhost:${PORT}"
echo "  💤 절전 방지(caffeinate) 활성화됨 · 종료: Ctrl+C"
echo "=========================================================="
echo ""

wait "${UVICORN_PID}"
