# 🎤 MR Studio — Local AI Real-MR Karaoke

**내 로컬 PC(Apple Silicon Mac / GPU)에서 원곡을 스튜디오급 리얼 MR로 분리하고, 드럼 원음 보존 피치 조절 · AI 보컬 싱크 가사 · 저지연 마이크 이펙터까지 브라우저 하나로 즐기는 셀프 호스팅 AI 노래방 웹 앱**

> Self-hosted AI karaoke web studio powered by local stem separation (Demucs v4 / UVR-MDX / BS-RoFormer), drum-preserving pitch shifting (Signalsmith Stretch & Rubber Band), audio-fingerprinted & AI vocal-aligned lyrics (Korean / Japanese / Chinese / English), and a zero-latency Web Audio microphone console with automatic feedback suppression.

---

## ✨ 주요 기능 (Key Features)

### 1. 🎸 원곡 기반 리얼 MR 생성 (AI Stem Separation)
- **URL 가져오기** (YouTube, SoundCloud 등 `yt-dlp`) 또는 **로컬 오디오 파일 업로드** (MP3, WAV, FLAC, M4A, OGG)
- **3가지 AI 분리 모델** 지원 (Apple Silicon MPS GPU 가속):
  - `Demucs v4 (4-Stem)` — 기본 추천 (~45초, 드럼·베이스·악기·보컬 4트랙 분리)
  - `UVR-MDX-NET Inst HQ 3` (~2.5분)
  - `BS-RoFormer` (~5분, 최고 품질)
- **보컬 제거 후 반주 출렁임 방지(Vocal De-Ducking)** 및 투명 리미터 내장

### 2. 🎹 음질 손실 없는 초고속 키 조절 (Drum-Preserving Pitch Shift)
- **드럼 원음 100% 보존**: 드럼 스템은 피치를 바꾸지 않고 멜로디·화성 악기만 변환해 `-2키` 등 키 조절 시 타격감과 고음이 먹먹해지지 않습니다.
- **Signalsmith Stretch** (기본 · ~2초 초고속) 및 **Rubber Band R2 Clean** 엔진 지원
- 자주 쓰는 키(`-2, -1, -3, +1`) 백그라운드 사전 캐싱 및 온디맨드 가이드 보컬 믹싱

### 3. 📝 정확한 멀티언어 싱크 가사 & 노래방 뷰
- **오디오 핑거프린트(Shazam) 곡 인식**: 유튜브 제목이 제멋대로여도 실제 음원을 인식해 정확한 곡명·아티스트·가사를 가져옵니다.
- **통합 다국어 가사 검색**: LRCLIB · NetEase(YRC 음절 싱크) · Kugou(KRC 음절 싱크) · Genie(한국) · Genius + 웹 검색 폴백
- **AI 보컬 강제 정렬 (`stable-ts` + `faster-whisper`)**: 싱크가 없는 가사나 박자가 안 맞는 가사를 실제 분리된 보컬 트랙에 1:1로 자동 정렬
- **일본어(로마자/히라가나) · 중국어(병음) 발음 표기**, **노래방 2줄 대형 자막 뷰**, **가사 크기 전환(`보통/크게/특대`)**, 전주/간주 카운트다운

### 4. 🎙️ 0-레이턴시 라이브 마이크 콘솔 & 하울링 킬러
- **AudioWorklet 기반 0ms 선행 지연 DSP**: 소프트 노이즈 게이트, 발라드용 2.4:1 보컬 컴프레서, 투명 피크 리미터, 스튜디오 홀 리버브, 에코, 보컬 선명도 EQ
- **6밴드 자동 하울링 킬러 (AFS) + 3초 방 측정(Ring-Out)**: 모니터 스피커 환경에서도 노래 배음을 보호하며 하울링 주파수만 정밀 차단
- **기기별 독립 프로파일**: 맥미니 책상, 아이폰, 맥북 등 접속 기기마다 방 하울링 프로파일과 마이크 설정이 독립 저장 (아이폰 전용 기본 세팅 자동 적용)
- **5초 원음/출력음 듀얼 탭 음질 진단** 도구 내장

### 5. 📱 멀티 디바이스 · 외부 접속 · 클라우드 친구 공유 (PWA)
- **로컬 개인 모드**: 집 Wi-Fi는 물론 **Cloudflare Quick Tunnel + PIN 비밀번호 잠금**(`./run-remote.sh`)으로 외부 5G/LTE에서도 아이폰 · 안드로이드 · 윈도우 · 맥 브라우저로 바로 접속 가능
- **클라우드 웹서비스 모드**: **Render / Google Cloud Run + Modal Serverless GPU + Cloudflare R2** 조합으로 친구들과 24시간 공유 가능 (초대코드 회원가입, `전체 / 내 보관함` 필터, 본인/관리자 삭제 권한, 사용자별 기기 방 하울링 프로파일 지원 — 상세 가이드: [cloud/DEPLOY.md](cloud/DEPLOY.md))
- **macOS 바탕화면 앱 생성기**(`./install-desktop-app.sh`) 제공

---

## 🛠️ 요구 사항 (Prerequisites)

- **Python 3.12+** & [`uv`](https://docs.astral.sh/uv/)
- **macOS (Apple Silicon M1–M4 권장)** — Linux/CPU 환경에서도 실행 가능
- 시스템 CLI 도구 (macOS Homebrew 기준):

```bash
brew install uv ffmpeg deno rubberband cloudflared
```

> `cloudflared`는 외부 접속(`./run-remote.sh`) 사용 시에만 필요합니다.

---

## 🚀 설치 및 실행 (Quick Start)

### 1. 저장소 클론 및 패키지 설치
```bash
git clone https://github.com/zezebono/mr-studio.git
cd mr-studio
uv sync
```

### 2. 집에서 바로 실행 (로컬 Wi-Fi)
```bash
./run.sh
```
브라우저에서 `http://localhost:8000` (같은 Wi-Fi의 아이폰/맥북에서는 터미널에 표시되는 `http://<LAN_IP>:8000` 또는 `.local` 주소)으로 접속합니다.

### 3. 외부에서 아이폰/PC로 접속 (HTTPS + PIN 잠금)
```bash
./run-remote.sh
# 또는 직접 PIN 지정:
./run-remote.sh 123456
```
터미널에 표시되는 `https://*.trycloudflare.com` 주소와 6자리 PIN으로 어디서나 안전하게 접속할 수 있습니다. (HTTPS 환경이므로 아이폰 Safari에서도 마이크 모니터링이 정상 작동합니다.)

### 4. 친구 초대 서버 실행 (초대코드 가입 + Cloudflare Zero Trust 고정 터널)
내 PC(Mac mini 등)에서 친구들에게 초대코드와 고정 HTTPS 주소를 공유해 함께 쓰는 모드입니다.
```bash
./run-friends.sh
# 초대코드 변경:
./run-friends.sh 새초대코드
```
`data/.env.friends`에 `CLOUDFLARE_TUNNEL_TOKEN`과 `PUBLIC_URL`을 설정하면 Cloudflare Zero Trust 고정 주소로 연결됩니다.

### 5. macOS 바탕화면 아이콘 만들기 (선택)
터미널을 매번 열지 않고 더블클릭으로 **친구 초대 서버** 또는 **로컬 서버**를 켜고 끌 수 있는 `MR Studio.app`을 바탕화면에 생성합니다.
```bash
./install-desktop-app.sh
```

### 6. 클라우드 웹서비스 배포 (선택)
내 PC를 켜두지 않고 친구들에게 URL과 초대코드만 공유해 24시간 사용할 수 있습니다.
- **최저비용 하이브리드 구성**: Cloudflare R2 (무료 10GB · 트래픽 \$0) + Modal Serverless GPU (월 \$30 무료 크레딧) + Render / Google Cloud Run
- 자세한 단계별 배포 방법은 **[cloud/DEPLOY.md](cloud/DEPLOY.md)** 를 참고하세요.

---

## 📁 프로젝트 구조 (Project Structure)

```text
├── backend/
│   ├── main.py              # FastAPI 서버, 듀얼 인증(PIN/초대코드 계정), REST API, 기기별 AFS 프로파일
│   ├── auth.py              # 3모드 인증(로컬/PIN/초대코드 계정), scrypt 해싱, HMAC 세션 쿠키
│   ├── cloud_storage.py     # Cloudflare R2(S3 호환) 스토리지 & 스트리밍 URL 어댑터
│   ├── config.py            # 모델·피치 엔진·경로 설정
│   ├── models.py            # Pydantic 스키마
│   ├── storage.py           # 곡 라이브러리 원자적 JSON + R2 동기화 스토리지
│   ├── audio_engine.py      # yt-dlp 추출, 4-Stem 분리, 드럼 보존 피치 변환, Modal GPU 디스패치
│   ├── lyrics_providers.py  # 5개 가사 DB 병렬 검색 (한·일·중·영) + 웹 폴백
│   └── lyrics_engine.py     # Shazam 오디오 인식, 발음 변환, stable-ts AI 보컬 정렬
├── frontend/
│   ├── index.html           # 미니멀 스튜디오 PWA UI (로그인/초대코드 가입 · 전체/내 보관함)
│   ├── styles.css           # 다크 글래스모피즘 + 반응형 레이아웃
│   ├── app.js               # 듀얼 트랙 Web Audio 플레이어, AudioWorklet 마이크 DSP & AFS
│   ├── manifest.json        # PWA 매니페스트
│   └── icon.svg             # 앱 아이콘
├── cloud/
│   ├── modal_worker.py      # Modal Serverless GPU 워커 (AI 분리 + AI 보컬 싱크)
│   └── DEPLOY.md            # Cloudflare R2 + Modal + Render/Cloud Run 배포 가이드
├── Dockerfile               # 경량 CPU 웹 서버 컨테이너 (Render / Cloud Run 겸용)
├── render.yaml              # Render 원클릭 Blueprint 설정
├── requirements-web.txt     # 경량 웹 서버 전용 의존성
├── run.sh                   # 로컬 실행 스크립트
├── run-remote.sh            # 외부 HTTPS(Cloudflare Tunnel + PIN + caffeinate) 실행 스크립트
├── run-friends.sh           # 친구 초대 서버(초대코드 계정 + Zero Trust 고정 터널) 실행 스크립트
├── install-desktop-app.sh   # macOS 바탕화면 .app 런처 생성기
└── pyproject.toml           # Python 의존성 정의 (uv)
```

---

## ⚠️ 주의 및 저작권 안내 (Disclaimer)

- 이 프로젝트는 **개인 학습 및 비상업적 셀프 호스팅 용도**로 제작되었습니다.
- 본인이 적법한 이용 권한을 가진 음원만 사용하시고, 음원·가사 서비스의 이용약관 및 관련 저작권법을 준수해 주세요.
- 개인 음원 파일, AI 모델 가중치, PIN 비밀번호, 진단 녹음 파일은 모두 `data/`에 로컬 저장되며 `.gitignore`에 의해 Git 저장소에는 포함되지 않습니다.

## 📄 License

[PolyForm Noncommercial License 1.0.0](LICENSE) — **개인 · 비상업적 용도(Noncommercial Use Only)**로만 무료 사용, 수정, 재배포할 수 있습니다. 상업적 이용은 별도 허가가 필요합니다.

Required Notice: Copyright (c) 2026 zezebono (https://github.com/zezebono/mr-studio)
