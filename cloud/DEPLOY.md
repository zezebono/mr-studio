# ☁️ MR Studio 클라우드 웹서비스 배포 가이드 (친구 공유용)

내 맥미니를 끄고 있어도 친구들이 24시간 웹 주소로 접속해 함께 MR을 만들고 노래할 수 있는 **최저비용 하이브리드 클라우드 구성**입니다.

## 🏗️ 아키텍처 & 예상 비용

| 구성 요소 | 역할 | 무료 구간 / 예상 월 비용 |
|---|---|---|
| **Cloudflare R2** | 분리된 MR/보컬 음원 · 가사 · 유저 데이터 저장 | **10 GB 무료 · 트래픽(Egress) 영구 \$0** |
| **Modal Serverless GPU** | 새 곡 추가 시에만 NVIDIA T4 GPU 켜서 AI 분리 (1곡 약 15~30초) | **매월 \$30 무료 크레딧** (친구 10~20명이 써도 사실상 **\$0**) |
| **Render** 또는 **Google Cloud Run** | 경량 CPU 웹 서버 (화면, 인증, 실시간 피치 변환) | **무료 티어** (상시 빠른 응답 원하면 월 \$5~7) |

> 💡 **공용 보관함 캐싱**: 한 친구가 분리해 둔 곡은 `전체` 보관함에서 다른 친구들이 GPU 비용 **0원**으로 바로 키 조절해서 부를 수 있습니다. 삭제는 **곡을 올린 본인** 또는 **관리자**만 가능합니다.

---

## 1단계: Cloudflare R2 버킷 & API 키 만들기 (약 3분)

1. [Cloudflare 대시보드](https://dash.cloudflare.com/) 로그인 → 좌측 **R2 Object Storage** → **Create bucket**
   - 버킷 이름 예: `mr-studio`
2. R2 개요 화면 우측 상단 **Account ID** 복사 → `R2_ACCOUNT_ID`
3. **Manage R2 API Tokens** → **Create API token**
   - 권한: **Object Read & Write** (`mr-studio` 버킷 지정)
   - 생성된 **Access Key ID** (`R2_ACCESS_KEY_ID`)와 **Secret Access Key** (`R2_SECRET_ACCESS_KEY`) 복사
4. *(선택 · 권장)* 버킷 → **Settings** → **Public access**에서 `r2.dev` 도메인 또는 개인 도메인을 켜면 브라우저가 음원을 R2 CDN에서 직접 초고속 스트리밍합니다. (`R2_PUBLIC_BASE_URL`, 안 켜도 Presigned URL로 자동 동작합니다!)

---

## 2단계: Modal Serverless GPU 워커 배포 (약 3분)

내 컴퓨터 터미널(프로젝트 루트 폴더)에서 아래 명령어를 한 번만 실행하면 됩니다.

```bash
# 1. Modal CLI 설치 및 로그인 (브라우저 자동 열림)
pip install modal
modal setup

# 2. 안전한 워커 시크릿 생성 (WORKER_SECRET은 아무 긴 랜덤 문자열 지정)
modal secret create mr-studio-secrets \
  R2_ACCOUNT_ID="여기에_Cloudflare_Account_ID" \
  R2_BUCKET="mr-studio" \
  R2_ACCESS_KEY_ID="여기에_R2_Access_Key" \
  R2_SECRET_ACCESS_KEY="여기에_R2_Secret_Key" \
  WORKER_SECRET="여기에_긴_랜덤_시크릿"

# 3. GPU 워커 배포!
modal deploy cloud/modal_worker.py
```

배포가 끝나면 터미널에 아래와 같은 URL이 출력됩니다:
```text
Created web function web_api => https://<내아이디>--mr-studio-gpu-worker-web-api.modal.run
```
이 주소를 복사해 두세요 (`MODAL_WORKER_URL`).

---

## 3단계: 웹 서버 배포 (Render 또는 Google Cloud Run 중 택 1)

### 방법 A: Render (가장 쉬움 · GitHub 연동 자동 배포)
1. [Render](https://render.com/) 로그인 → **New +** → **Blueprint**
2. GitHub 저장소 `zezebono/mr-studio` 선택 (`render.yaml` 자동 인식)
3. 아래 환경변수(Environment Variables) 입력 후 **Deploy**:

| 환경변수 | 설명 | 예시 |
|---|---|---|
| `INVITE_CODE` | 친구들에게 알려줄 가입 초대코드 | `friends2026` |
| `ADMIN_INVITE_CODE` | *(선택)* 관리자 가입용 별도 코드 (최초 가입 1명은 자동 관리자) | `my-admin-secret` |
| `AUTH_SECRET` | 로그인 쿠키 서명 비밀키 (Render Blueprint가 자동 생성) | *(자동 생성)* |
| `R2_ACCOUNT_ID` | Cloudflare Account ID | `a1b2c3...` |
| `R2_BUCKET` | R2 버킷 이름 | `mr-studio` |
| `R2_ACCESS_KEY_ID` | R2 Access Key ID | `...` |
| `R2_SECRET_ACCESS_KEY` | R2 Secret Access Key | `...` |
| `R2_PUBLIC_BASE_URL` | *(선택)* R2 Public URL (`https://pub-xxx.r2.dev`) | *(비워도 됨)* |
| `MODAL_WORKER_URL` | 2단계에서 받은 Modal URL | `https://...modal.run` |
| `WORKER_SECRET` | 2단계에서 설정한 것과 동일한 `WORKER_SECRET` | `...` |
| `PUBLIC_API_BASE_URL` | 배포된 내 웹서비스 주소 (완료 알림용) | `https://mr-studio.onrender.com` |

> ⚠️ Render 무료 플랜은 15분간 접속이 없으면 슬립 모드에 들어가 첫 접속 시 20~30초 대기할 수 있습니다. 바로바로 열리게 하려면 Starter 플랜(\$7/월) 또는 아래 Cloud Run을 추천합니다.

### 방법 B: Google Cloud Run (콜드스타트 빠름 · 트래픽 기반 초저가)
```bash
gcloud run deploy mr-studio \
  --source . \
  --region asia-northeast3 \
  --allow-unauthenticated \
  --memory 2Gi \
  --cpu 2 \
  --timeout 300 \
  --set-env-vars "INVITE_CODE=friends2026,AUTH_SECRET=랜덤긴문자열,R2_ACCOUNT_ID=...,R2_BUCKET=mr-studio,R2_ACCESS_KEY_ID=...,R2_SECRET_ACCESS_KEY=...,MODAL_WORKER_URL=https://...modal.run,WORKER_SECRET=..."
```
배포 후 발급된 `https://mr-studio-xxxx-du.a.run.app` 주소를 `PUBLIC_API_BASE_URL` 환경변수로 추가해 주세요.

---

## 4단계: 친구들에게 공유하기 🎉

1. **본인이 먼저 접속**해서 **초대코드 가입** 탭으로 회원가입합니다.
   - 첫 번째 가입 계정은 자동으로 **👑 관리자(admin)** 권한이 부여되어 모든 곡을 관리/삭제할 수 있습니다.
2. 친구들에게 **웹 주소(`https://...`)** 와 **`INVITE_CODE`** 만 카톡으로 공유하면 끝!
3. 아이폰(Safari)이나 안드로이드(Chrome)에서 **"홈 화면에 추가"** 하면 앱처럼 바로 실행되며, HTTPS 환경이므로 **마이크 이펙터 & 하울링 킬러**도 그대로 작동합니다.
4. 나중에 초대코드를 바꾸고 싶으면 Render/Cloud Run의 `INVITE_CODE`만 변경하면 기존 가입 친구들은 그대로 쓰면서 신규 가입만 차단/변경할 수 있습니다.
