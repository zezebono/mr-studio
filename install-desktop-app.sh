#!/usr/bin/env bash
# Generates a native macOS Desktop launcher app ("MR Studio.app") pointing to this repo directory.
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
TARGET_APP="${1:-${HOME}/Desktop/MR Studio.app}"
TMP_ICON_DIR="${APP_DIR}/data/_icon_build"

echo "🎤 Building macOS Desktop App at: ${TARGET_APP}"

mkdir -p "${TARGET_APP}/Contents/MacOS" "${TARGET_APP}/Contents/Resources" "${TMP_ICON_DIR}/AppIcon.iconset"

# 1. Generate high-resolution AppIcon.icns using project Python + numpy + sips
"${APP_DIR}/.venv/bin/python" - "${TMP_ICON_DIR}" "${TARGET_APP}/Contents/Resources/AppIcon.icns" <<'PY'
import shutil, struct, subprocess, sys, zlib
from pathlib import Path
import numpy as np

tmp_dir = Path(sys.argv[1])
icns_out = Path(sys.argv[2])
iconset = tmp_dir / "AppIcon.iconset"
iconset.mkdir(parents=True, exist_ok=True)

W = H = 1024
yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
cx, cy = 512.0, 512.0

dx = np.abs(xx - cx) - (432.0 - 196.0)
dy = np.abs(yy - cy) - (432.0 - 196.0)
d_bg = np.hypot(np.maximum(dx, 0.0), np.maximum(dy, 0.0)) + np.minimum(np.maximum(dx, dy), 0.0) - 196.0
alpha_bg = np.clip(0.5 - d_bg / 2.5, 0.0, 1.0)

t_diag = np.clip((xx + yy) / 2048.0, 0.0, 1.0)
r_bg = 12.0 + 14.0 * (1.0 - t_diag)
g_bg = 15.0 + 16.0 * t_diag
b_bg = 28.0 + 24.0 * (1.0 - t_diag * 0.5)

glow1 = np.exp(-((xx - 340.0)**2 + (yy - 280.0)**2) / (2.0 * 270.0**2))
glow2 = np.exp(-((xx - 700.0)**2 + (yy - 700.0)**2) / (2.0 * 260.0**2))
r_bg += glow1 * 55.0 + glow2 * 10.0
g_bg += glow1 * 32.0 + glow2 * 70.0
b_bg += glow1 * 125.0 + glow2 * 105.0

border_a = np.clip(1.0 - np.abs(d_bg + 5.0) / 4.5, 0.0, 1.0) * 0.28
r_bg = r_bg * (1.0 - border_a) + 210.0 * border_a
g_bg = g_bg * (1.0 - border_a) + 230.0 * border_a
b_bg = b_bg * (1.0 - border_a) + 255.0 * border_a

mg = np.clip(((xx - 340.0) + (yy - 240.0)) / 520.0, 0.0, 1.0)
r_grad = 132.0 * (1.0 - mg) + 34.0 * mg
g_grad = 92.0 * (1.0 - mg) + 215.0 * mg
b_grad = 255.0 * (1.0 - mg) + 238.0 * mg

cap_dy = np.clip(yy, 325.0, 495.0)
d_head = np.hypot(xx - 512.0, yy - cap_dy) - 102.0
a_head = np.clip(0.5 - d_head / 2.2, 0.0, 1.0)

grille = (
    (np.abs(yy - 365.0) < 5.0) | (np.abs(yy - 405.0) < 5.0) | (np.abs(yy - 445.0) < 5.0)
) & (np.abs(xx - 512.0) < 62.0)

adx, ady = xx - 512.0, yy - 488.0
d_arc_bot = np.abs(np.hypot(adx, ady) - 172.0) - 24.0
d_arc_end = np.minimum(np.hypot(adx + 172.0, ady), np.hypot(adx - 172.0, ady)) - 24.0
d_arc = np.where(ady >= 0, d_arc_bot, d_arc_end)
a_arc = np.clip(0.5 - d_arc / 2.2, 0.0, 1.0)

stem_dy = np.clip(yy, 660.0, 775.0)
a_stem = np.clip(0.5 - (np.hypot(xx - 512.0, yy - stem_dy) - 24.0) / 2.2, 0.0, 1.0)
base_dx = np.clip(xx, 405.0, 619.0)
a_base = np.clip(0.5 - (np.hypot(xx - base_dx, yy - 778.0) - 24.0) / 2.2, 0.0, 1.0)
a_stand = np.maximum(np.maximum(a_arc, a_stem), a_base)

R, G, B = r_bg.copy(), g_bg.copy(), b_bg.copy()
sh = np.clip(0.5 - (np.hypot(xx - 512.0, yy - np.clip(yy, 340.0, 515.0)) - 118.0) / 36.0, 0.0, 1.0) * 0.35
R *= (1.0 - sh); G *= (1.0 - sh); B *= (1.0 - sh)

R = R * (1.0 - a_stand) + 236.0 * a_stand
G = G * (1.0 - a_stand) + 244.0 * a_stand
B = B * (1.0 - a_stand) + 255.0 * a_stand

R = R * (1.0 - a_head) + r_grad * a_head
G = G * (1.0 - a_head) + g_grad * a_head
B = B * (1.0 - a_head) + b_grad * a_head

g_mask = grille.astype(np.float32) * a_head * 0.25
R = R * (1.0 - g_mask) + 12.0 * g_mask
G = G * (1.0 - g_mask) + 16.0 * g_mask
B = B * (1.0 - g_mask) + 32.0 * g_mask

rgba = np.stack([
    np.clip(R, 0, 255).astype(np.uint8),
    np.clip(G, 0, 255).astype(np.uint8),
    np.clip(B, 0, 255).astype(np.uint8),
    np.clip(alpha_bg * 255.0, 0, 255).astype(np.uint8),
], axis=-1)

def write_png(path, img):
    h, w, _ = img.shape
    raw = b"".join(b"\x00" + img[y].tobytes() for y in range(h))
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))

src_png = tmp_dir / "icon_1024.png"
write_png(src_png, rgba)
for sz in [16, 32, 128, 256, 512]:
    subprocess.run(["sips", "-z", str(sz), str(sz), str(src_png), "--out", str(iconset / f"icon_{sz}x{sz}.png")], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["sips", "-z", str(sz*2), str(sz*2), str(src_png), "--out", str(iconset / f"icon_{sz}x{sz}@2x.png")], check=True, stdout=subprocess.DEVNULL)

mapping = [
    (b"icp4", "icon_16x16.png"), (b"ic11", "icon_16x16@2x.png"),
    (b"icp5", "icon_32x32.png"), (b"ic12", "icon_32x32@2x.png"),
    (b"ic07", "icon_128x128.png"), (b"ic13", "icon_128x128@2x.png"),
    (b"ic08", "icon_256x256.png"), (b"ic14", "icon_256x256@2x.png"),
    (b"ic09", "icon_512x512.png"), (b"ic10", "icon_512x512@2x.png"),
]
chunks = bytearray()
for tag, fname in mapping:
    d = (iconset / fname).read_bytes()
    chunks += tag + struct.pack(">I", len(d) + 8) + d
icns_out.write_bytes(b"icns" + struct.pack(">I", len(chunks) + 8) + chunks)
shutil.rmtree(tmp_dir, ignore_errors=True)
PY

# 2. Write Info.plist
cat > "${TARGET_APP}/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>
  <string>MR Studio</string>
  <key>CFBundleDisplayName</key>
  <string>MR Studio</string>
  <key>CFBundleIdentifier</key>
  <string>local.mrstudio.karaoke</string>
  <key>CFBundleVersion</key>
  <string>1.0</string>
  <key>CFBundleShortVersionString</key>
  <string>1.0</string>
  <key>CFBundleExecutable</key>
  <string>MRStudio</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>LSMinimumSystemVersion</key>
  <string>12.0</string>
  <key>LSUIElement</key>
  <true/>
</dict>
</plist>
PLIST

# 3. Write portable launcher pointing to APP_DIR
cat > "${TARGET_APP}/Contents/MacOS/MRStudio" <<LAUNCHER
#!/usr/bin/env bash
set -u

export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

APP_DIR="${APP_DIR}"
DATA_DIR="\${APP_DIR}/data"
LOG_FILE="\${DATA_DIR}/server.log"
PUBLIC_URL_FILE="\${DATA_DIR}/.public_url"
PIN_FILE="\${DATA_DIR}/.pin"
PORT="\${KARAOKE_PORT:-8000}"
LOCAL_URL="http://localhost:\${PORT}"

mkdir -p "\${DATA_DIR}"

is_server_running() {
  curl -sf --max-time 1 "http://127.0.0.1:\${PORT}/api/auth/status" >/dev/null 2>&1
}

stop_server() {
  pkill -TERM -f "\${APP_DIR}/run-remote.sh" 2>/dev/null || true
  pkill -TERM -f "cloudflared tunnel --url http://127.0.0.1:\${PORT}" 2>/dev/null || true
  pkill -TERM -f "uvicorn backend.main:app" 2>/dev/null || true
  sleep 0.6
  pkill -KILL -f "uvicorn backend.main:app" 2>/dev/null || true
  rm -f "\${PUBLIC_URL_FILE}"
}

notify() {
  osascript -e "display notification \"\$1\" with title \"MR Studio\"" >/dev/null 2>&1 || true
}

if is_server_running; then
  PUB_URL=""
  PIN=""
  if [ -f "\${PUBLIC_URL_FILE}" ] && pgrep -f "cloudflared tunnel --url http://127.0.0.1:\${PORT}" >/dev/null 2>&1; then
    PUB_URL="\$(cat "\${PUBLIC_URL_FILE}" | tr -d '[:space:]')"
    [ -f "\${PIN_FILE}" ] && PIN="\$(cat "\${PIN_FILE}" | tr -d '[:space:]')"
  fi
  if [ -n "\${PUB_URL}" ]; then
    CHOICE=\$(osascript -e "set res to display dialog \"MR Studio 외부 접속 서버가 실행 중입니다.\n\n🌐 외부 주소: \${PUB_URL}\n🔑 비밀번호(PIN): \${PIN}\n🏠 로컬 주소: \${LOCAL_URL}\" with title \"MR Studio\" buttons {\"🛑 서버 종료\", \"📋 주소 복사\", \"🎤 브라우저 열기\"} default button \"🎤 브라우저 열기\"
      return button returned of res" 2>/dev/null || echo "")
  else
    CHOICE=\$(osascript -e "set res to display dialog \"MR Studio 로컬 서버가 실행 중입니다.\n\n🏠 주소: \${LOCAL_URL}\" with title \"MR Studio\" buttons {\"🛑 서버 종료\", \"취소\", \"🎤 브라우저 열기\"} default button \"🎤 브라우저 열기\"
      return button returned of res" 2>/dev/null || echo "")
  fi
  case "\${CHOICE}" in
    "🎤 브라우저 열기") open "\${LOCAL_URL}" ;;
    "📋 주소 복사") printf "%s" "\${PUB_URL}" | pbcopy; notify "외부 접속 주소를 클립보드에 복사했습니다." ;;
    "🛑 서버 종료") stop_server; notify "MR Studio 서버를 종료했습니다." ;;
  esac
  exit 0
fi

MODE=\$(osascript -e 'set res to display dialog "MR Studio AI 노래방 서버를 시작할까요?" with title "MR Studio" buttons {"취소", "🌐 외부 접속 (5G/아이폰)", "🏠 집에서 시작"} default button "🏠 집에서 시작"
  return button returned of res' 2>/dev/null || echo "")

if [ "\${MODE}" = "🏠 집에서 시작" ]; then
  rm -f "\${PUBLIC_URL_FILE}"
  cd "\${APP_DIR}" || exit 1
  nohup "\${APP_DIR}/.venv/bin/uvicorn" backend.main:app --host 0.0.0.0 --port "\${PORT}" </dev/null >> "\${LOG_FILE}" 2>&1 &
  for _ in \$(seq 1 32); do is_server_running && break; sleep 0.25; done
  if is_server_running; then open "\${LOCAL_URL}"; notify "MR Studio 로컬 서버를 시작했습니다."; fi
elif [ "\${MODE}" = "🌐 외부 접속 (5G/아이폰)" ]; then
  rm -f "\${PUBLIC_URL_FILE}"
  cd "\${APP_DIR}" || exit 1
  nohup "\${APP_DIR}/run-remote.sh" </dev/null >> "\${LOG_FILE}" 2>&1 &
  PUB_URL=""
  for _ in \$(seq 1 40); do
    if [ -f "\${PUBLIC_URL_FILE}" ] && is_server_running; then
      PUB_URL="\$(cat "\${PUBLIC_URL_FILE}" | tr -d '[:space:]')"
      [ -n "\${PUB_URL}" ] && break
    fi
    sleep 0.5
  done
  PIN=""
  [ -f "\${PIN_FILE}" ] && PIN="\$(cat "\${PIN_FILE}" | tr -d '[:space:]')"
  if [ -n "\${PUB_URL}" ]; then
    printf "%s" "\${PUB_URL}" | pbcopy
    ACTION=\$(osascript -e "set res to display dialog \"MR Studio 외부 접속 준비 완료!\n(외부 주소가 클립보드에 자동 복사되었습니다)\n\n🌐 외부 주소:\n\${PUB_URL}\n\n🔑 비밀번호(PIN): \${PIN}\" with title \"MR Studio · 외부 접속\" buttons {\"확인\", \"📋 주소 다시 복사\", \"🎤 브라우저 열기\"} default button \"🎤 브라우저 열기\"
      return button returned of res" 2>/dev/null || echo "")
    if [ "\${ACTION}" = "🎤 브라우저 열기" ]; then open "\${LOCAL_URL}"; fi
    if [ "\${ACTION}" = "📋 주소 다시 복사" ]; then printf "%s" "\${PUB_URL}" | pbcopy; fi
  fi
fi
LAUNCHER

chmod +x "${TARGET_APP}/Contents/MacOS/MRStudio"
echo "✅ Done! Double-click '${TARGET_APP}' to launch MR Studio."
