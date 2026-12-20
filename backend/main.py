import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from fastapi.staticfiles import StaticFiles

from .audio_engine import (
    enqueue_uploaded_song,
    enqueue_url_song,
    ensure_pitched_mr,
    ensure_pitched_stems,
    ensure_pitched_vocals,
    extract_metadata_and_cover,
    get_audio_duration,
    is_vocals_cached,
    schedule_pitch_prewarm,
    upgrade_song_with_drum_split,
)
from .config import (
    ALLOWED_AUDIO_EXTENSIONS,
    AVAILABLE_MODELS,
    AVAILABLE_PITCH_ENGINES,
    DATA_DIR,
    DEFAULT_PITCH_ENGINE,
    FRONTEND_DIR,
    MAX_PITCH,
    MIN_PITCH,
)
from .lyrics_engine import (
    align_lyrics_to_vocals,
    fetch_and_save_auto_lyrics,
    load_lyrics,
    save_lyrics,
    update_lyrics_offset,
)
from .lyrics_providers import search_all_providers
from .models import (
    LyricsOffsetUpdate,
    LyricsPayload,
    LyricsSaveRequest,
    PitchRequest,
    SongMeta,
    SongSettingsUpdate,
    UrlImportRequest,
)
from .storage import (
    delete_song,
    get_song,
    list_songs,
    save_song,
    song_dir,
    update_song,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("ai-karaoke")


def _detect_network_urls(port: int) -> dict:
    ips: list[str] = []
    # Check macOS Wi-Fi / Ethernet interfaces first
    for iface in ("en0", "en1", "en2"):
        try:
            res = subprocess.run(
                ["ipconfig", "getifaddr", iface],
                capture_output=True,
                text=True,
                timeout=1,
            )
            ip = res.stdout.strip()
            if ip and ip not in ips and not ip.startswith("127."):
                ips.append(ip)
        except Exception:
            pass

    # Fallback via UDP socket
    if not ips:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                ip = s.getsockname()[0]
                if ip and not ip.startswith("127."):
                    ips.append(ip)
        except Exception:
            pass

    # Bonjour .local hostname on macOS
    local_host = None
    try:
        res = subprocess.run(
            ["scutil", "--get", "LocalHostName"],
            capture_output=True,
            text=True,
            timeout=1,
        )
        name = res.stdout.strip()
        if name:
            local_host = f"{name}.local"
    except Exception:
        pass

    if not local_host:
        h = socket.gethostname()
        local_host = h if h.endswith(".local") else f"{h}.local"

    urls: list[str] = []
    public_url = None
    pub_file = DATA_DIR / ".public_url"
    if pub_file.exists():
        raw_pub = pub_file.read_text(encoding="utf-8").strip()
        if raw_pub.startswith("https://") or raw_pub.startswith("http://"):
            public_url = raw_pub
            urls.append(raw_pub)

    urls.extend(f"http://{ip}:{port}" for ip in ips)
    urls.append(f"http://{local_host}:{port}")

    return {
        "hostname": local_host,
        "ips": ips,
        "port": port,
        "public_url": public_url,
        "urls": urls,
    }


AUTH_COOKIE_NAME = "mr_studio_auth"


def _configured_pin() -> str:
    return os.environ.get("KARAOKE_PIN", "").strip()


def _auth_secret() -> bytes:
    sf_path = DATA_DIR / ".auth_secret"
    if sf_path.exists():
        val = sf_path.read_text(encoding="utf-8").strip()
        if val:
            return val.encode("utf-8")
    val = secrets.token_hex(32)
    sf_path.write_text(val, encoding="utf-8")
    try:
        os.chmod(sf_path, 0o600)
    except Exception:
        pass
    return val.encode("utf-8")


def _expected_auth_token(pin: str) -> str:
    return hmac.new(_auth_secret(), f"mr_studio:{pin}".encode("utf-8"), hashlib.sha256).hexdigest()


def _is_authenticated(request: Request) -> bool:
    pin = _configured_pin()
    if not pin:
        return True
    cookie_val = request.cookies.get(AUTH_COOKIE_NAME, "")
    if not cookie_val:
        return False
    return hmac.compare_digest(cookie_val, _expected_auth_token(pin))


class PinLoginRequest(BaseModel):
    pin: str


class AfsSlotModel(BaseModel):
    freq: float
    gainDb: float
    q: float = 22.0
    hits: int = 1


class AfsProfilePayload(BaseModel):
    slots: list[AfsSlotModel] = []
    device_label: str = ""
    client_name: str = ""
    updated_at: Optional[str] = None


class HowlingLogEvent(BaseModel):
    freq: float
    gain_db: float
    q: float = 22.0
    prominence_db: float = 0.0
    peak_db: float = -60.0
    source: str = "live"
    device_key: str = ""
    client_name: str = ""
    device_label: str = ""
    sample_rate: int = 48000
    latency_ms: float = 0.0
    mic_gain: float = 100.0
    reverb: float = 0.0
    echo: float = 0.0
    presence: float = 0.0
    wet_only: bool = False


ROOM_AFS_PROFILE_PATH = DATA_DIR / "room_afs_profile.json"
HOWLING_LOG_PATH = DATA_DIR / "howling_log.jsonl"
MIC_DIAG_RAW_PATH = DATA_DIR / "mic_diag_raw.wav"
MIC_DIAG_OUT_PATH = DATA_DIR / "mic_diag_out.wav"
MIC_DIAG_REPORT_PATH = DATA_DIR / "mic_diag_report.json"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Mark any unfinished jobs from a previous crashed run cleanly as error
    for song in list_songs():
        if song.status in {"queued", "downloading", "separating", "encoding"}:
            update_song(
                song.id,
                status="error",
                status_message="이전 서버 종료로 처리가 중단되었습니다.",
                error_message="곡을 삭제 후 다시 추가해 주세요.",
            )
    yield


app = FastAPI(title="AI Studio Karaoke", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def pin_auth_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and not path.startswith("/api/auth/"):
        if not _is_authenticated(request):
            return JSONResponse({"detail": "접속 비밀번호(PIN) 인증이 필요합니다."}, status_code=401)
    return await call_next(request)


@app.get("/api/auth/status")
async def api_auth_status(request: Request):
    pin = _configured_pin()
    return {
        "auth_required": bool(pin),
        "authenticated": _is_authenticated(request),
    }


@app.post("/api/auth/login")
async def api_auth_login(req: PinLoginRequest, request: Request, response: Response):
    pin = _configured_pin()
    if not pin:
        return {"ok": True}
    if not hmac.compare_digest((req.pin or "").strip(), pin):
        await asyncio.sleep(0.35)
        raise HTTPException(status_code=401, detail="비밀번호가 일치하지 않습니다.")

    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").lower() == "https"
    )
    response.set_cookie(
        key=AUTH_COOKIE_NAME,
        value=_expected_auth_token(pin),
        max_age=30 * 24 * 3600,
        httponly=True,
        samesite="lax",
        secure=is_https,
    )
    return {"ok": True}


@app.post("/api/auth/logout")
async def api_auth_logout(response: Response):
    response.delete_cookie(AUTH_COOKIE_NAME)
    return {"ok": True}


@app.get("/api/system")
async def get_system_info():
    mps_available = False
    try:
        import torch

        mps_available = bool(torch.backends.mps.is_available())
    except Exception:
        pass

    port = int(os.environ.get("KARAOKE_PORT", "8000"))
    net = _detect_network_urls(port)
    return {
        "mps_available": mps_available,
        "device": "Apple Silicon MPS" if mps_available else "CPU",
        "models": AVAILABLE_MODELS,
        "pitch_engines": AVAILABLE_PITCH_ENGINES,
        "min_pitch": MIN_PITCH,
        "max_pitch": MAX_PITCH,
        "network": net,
    }


@app.get("/api/songs", response_model=list[SongMeta])
async def api_list_songs():
    return list_songs()


@app.get("/api/songs/{song_id}", response_model=SongMeta)
async def api_get_song(song_id: str):
    song = get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="곡을 찾을 수 없습니다.")
    return song


def _clean_filename_title(filename: str) -> str:
    stem = Path(filename).stem
    stem = re.sub(r"[_]+", " ", stem).strip()
    return stem or "Untitled"


@app.post("/api/songs/upload", response_model=SongMeta)
async def api_upload_song(
    file: UploadFile = File(...),
    model_key: str = Form("htdemucs"),
):
    if not file.filename:
        raise HTTPException(status_code=400, detail="파일 이름이 없습니다.")

    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_AUDIO_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"지원하지 않는 오디오 형식입니다 ({ext}). MP3, WAV, FLAC, M4A 등을 올려주세요.",
        )

    if model_key not in AVAILABLE_MODELS:
        model_key = "htdemucs"

    song_id = uuid.uuid4().hex[:12]
    sdir = song_dir(song_id)
    sdir.mkdir(parents=True, exist_ok=True)

    orig_path = sdir / f"original{ext}"
    with orig_path.open("wb") as out:
        while chunk := await file.read(1024 * 1024):
            out.write(chunk)

    cover_path = sdir / "cover.jpg"
    tag_title, tag_artist, has_cover = await asyncio.to_thread(
        extract_metadata_and_cover, orig_path, cover_path
    )
    duration = await asyncio.to_thread(get_audio_duration, orig_path)

    song = SongMeta(
        id=song_id,
        title=tag_title or _clean_filename_title(file.filename),
        artist=tag_artist or "Local Audio",
        duration=duration,
        source_type="upload",
        model_key=model_key,
        status="queued",
        progress=5,
        status_message="AI 분리 대기 중...",
        has_cover=has_cover,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    save_song(song)
    enqueue_uploaded_song(song_id, orig_path, model_key)
    return song


@app.post("/api/songs/import-url", response_model=SongMeta)
async def api_import_url(req: UrlImportRequest):
    url = req.url.strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        raise HTTPException(status_code=400, detail="올바른 http:// 또는 https:// URL을 입력해 주세요.")

    model_key = req.model_key if req.model_key in AVAILABLE_MODELS else "htdemucs"
    song_id = uuid.uuid4().hex[:12]

    song = SongMeta(
        id=song_id,
        title="URL에서 곡 정보 가져오는 중...",
        artist="URL Import",
        source_type="url",
        source_url=url,
        model_key=model_key,
        status="queued",
        progress=5,
        status_message="다운로드 대기 중...",
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    save_song(song)
    enqueue_url_song(song_id, url, model_key)
    return song


@app.post("/api/songs/{song_id}/pitch")
async def api_prepare_pitch(song_id: str, req: PitchRequest):
    song = get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="곡을 찾을 수 없습니다.")
    if song.status != "ready":
        raise HTTPException(status_code=409, detail="아직 음원 분리가 완료되지 않았습니다.")

    semitones = req.semitones
    engine = req.engine or DEFAULT_PITCH_ENGINE
    try:
        _mr_path, voc_path = await asyncio.to_thread(
            ensure_pitched_stems, song_id, semitones, engine, req.include_vocals
        )
    except Exception as exc:
        logger.exception("Pitch shift failed for %s (%+d, %s)", song_id, semitones, engine)
        raise HTTPException(status_code=500, detail=str(exc))

    updated = update_song(song_id, saved_pitch=semitones, pitch_engine=engine)
    # Speculatively pre-warm MR-only adjacent keys (±1) in background for instant next click!
    adjacent = [s for s in (semitones - 1, semitones + 1) if MIN_PITCH <= s <= MAX_PITCH and s != 0]
    if semitones == 0:
        adjacent = [-2, -1, -3]
    schedule_pitch_prewarm(song_id, adjacent, engine)

    d_flag = 1 if (updated and updated.has_drum_stem) else 0
    vocals_ready = voc_path is not None or is_vocals_cached(song_id, semitones, engine)
    return {
        "song_id": song_id,
        "semitones": semitones,
        "engine": engine,
        "has_drum_stem": bool(d_flag),
        "vocals_ready": vocals_ready,
        "mr_url": f"/api/songs/{song_id}/stems/mr?pitch={semitones}&engine={engine}&d={d_flag}&v=2",
        "vocals_url": (
            f"/api/songs/{song_id}/stems/vocals?pitch={semitones}&engine={engine}&d={d_flag}"
            if vocals_ready
            else None
        ),
        "cached_pitches": updated.cached_pitches if updated else [0, semitones],
    }


@app.post("/api/songs/{song_id}/pitch/vocals")
async def api_prepare_pitch_vocals(song_id: str, req: PitchRequest):
    song = get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="곡을 찾을 수 없습니다.")
    if song.status != "ready":
        raise HTTPException(status_code=409, detail="아직 음원 분리가 완료되지 않았습니다.")

    semitones = req.semitones
    engine = req.engine or DEFAULT_PITCH_ENGINE
    try:
        await asyncio.to_thread(ensure_pitched_vocals, song_id, semitones, engine)
    except Exception as exc:
        logger.exception("Vocals pitch shift failed for %s (%+d, %s)", song_id, semitones, engine)
        raise HTTPException(status_code=500, detail=str(exc))

    d_flag = 1 if song.has_drum_stem else 0
    return {
        "song_id": song_id,
        "semitones": semitones,
        "engine": engine,
        "vocals_ready": True,
        "vocals_url": f"/api/songs/{song_id}/stems/vocals?pitch={semitones}&engine={engine}&d={d_flag}",
    }


@app.post("/api/songs/{song_id}/extract-drums", response_model=SongMeta)
async def api_extract_drums(song_id: str):
    song = get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="곡을 찾을 수 없습니다.")
    if song.status != "ready":
        raise HTTPException(status_code=409, detail="아직 음원 분리가 완료되지 않았습니다.")

    try:
        await asyncio.to_thread(upgrade_song_with_drum_split, song_id)
    except Exception as exc:
        logger.exception("Drum extraction failed for %s", song_id)
        raise HTTPException(status_code=500, detail=str(exc))

    updated = get_song(song_id)
    return updated


@app.patch("/api/songs/{song_id}/settings", response_model=SongMeta)
async def api_update_settings(song_id: str, req: SongSettingsUpdate):
    song = get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="곡을 찾을 수 없습니다.")

    updates = req.model_dump(exclude_none=True)
    if not updates:
        return song
    updated = update_song(song_id, **updates)
    return updated


@app.get("/api/songs/{song_id}/stems/{stem_type}")
async def api_get_stem(
    song_id: str,
    stem_type: str,
    pitch: int = Query(0, ge=MIN_PITCH, le=MAX_PITCH),
    engine: str = Query(DEFAULT_PITCH_ENGINE),
):
    if stem_type not in {"mr", "vocals"}:
        raise HTTPException(status_code=400, detail="stem_type must be 'mr' or 'vocals'")

    song = get_song(song_id)
    if not song or song.status != "ready":
        raise HTTPException(status_code=404, detail="재생 가능한 스템이 없습니다.")

    if stem_type == "mr":
        target = await asyncio.to_thread(ensure_pitched_mr, song_id, pitch, engine)
    else:
        target = await asyncio.to_thread(ensure_pitched_vocals, song_id, pitch, engine)
    if not target.exists():
        raise HTTPException(status_code=404, detail="오디오 파일을 찾을 수 없습니다.")

    return FileResponse(
        path=target,
        media_type="audio/mp4",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


@app.get("/api/songs/{song_id}/cover")
async def api_get_cover(song_id: str):
    cover = song_dir(song_id) / "cover.jpg"
    if not cover.exists():
        raise HTTPException(status_code=404, detail="커버 이미지가 없습니다.")
    return FileResponse(
        path=cover,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.delete("/api/songs/{song_id}")
async def api_delete_song(song_id: str):
    if not delete_song(song_id):
        raise HTTPException(status_code=404, detail="곡을 찾을 수 없습니다.")
    return {"deleted": True, "id": song_id}


@app.get("/api/lyrics/search")
async def api_search_lyrics(q: str = Query(..., min_length=1), artist: str = Query("")):
    results = await asyncio.to_thread(search_all_providers, q.strip(), artist.strip(), True, 20)
    return {"results": results}


@app.get("/api/songs/{song_id}/lyrics", response_model=LyricsPayload)
async def api_get_song_lyrics(song_id: str):
    song = get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="곡을 찾을 수 없습니다.")
    return await asyncio.to_thread(load_lyrics, song_id, song.lyrics_offset)


@app.post("/api/songs/{song_id}/lyrics/auto", response_model=LyricsPayload)
async def api_auto_song_lyrics(song_id: str):
    song = get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="곡을 찾을 수 없습니다.")
    return await asyncio.to_thread(
        fetch_and_save_auto_lyrics, song_id, song.title, song.artist, song.duration
    )


@app.put("/api/songs/{song_id}/lyrics", response_model=LyricsPayload)
async def api_save_song_lyrics(song_id: str, req: LyricsSaveRequest):
    song = get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="곡을 찾을 수 없습니다.")
    return await asyncio.to_thread(
        save_lyrics,
        song_id,
        req.raw_text,
        req.source,
        req.matched_title,
        req.matched_artist,
        0.0 if req.source != "manual" else None,
    )


@app.post("/api/songs/{song_id}/lyrics/align", response_model=LyricsPayload)
async def api_align_song_lyrics(song_id: str):
    song = get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="곡을 찾을 수 없습니다.")
    if song.status != "ready":
        raise HTTPException(status_code=409, detail="아직 음원 분리가 완료되지 않았습니다.")
    try:
        return await asyncio.to_thread(align_lyrics_to_vocals, song_id)
    except Exception as exc:
        logger.exception("AI vocal alignment failed for %s", song_id)
        raise HTTPException(status_code=500, detail=str(exc))


@app.patch("/api/songs/{song_id}/lyrics/offset", response_model=LyricsPayload)
async def api_update_lyrics_offset(song_id: str, req: LyricsOffsetUpdate):
    song = get_song(song_id)
    if not song:
        raise HTTPException(status_code=404, detail="곡을 찾을 수 없습니다.")
    return await asyncio.to_thread(update_lyrics_offset, song_id, req.offset)


# ---------------- Room Anti-Howling Profile & Telemetry (Per-Device) ----------------


def _sanitize_device_key(raw_key: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "", (raw_key or "").strip())[:48]
    return cleaned or "mac-mini-desk"


def _load_all_afs_profiles() -> dict[str, dict]:
    if not ROOM_AFS_PROFILE_PATH.exists():
        return {}
    try:
        data = json.loads(ROOM_AFS_PROFILE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("profiles"), dict):
            return data["profiles"]
        # Seamless migration from legacy flat single-profile format
        if isinstance(data, dict) and isinstance(data.get("slots"), list):
            return {
                "mac-mini-desk": {
                    "slots": data.get("slots", []),
                    "device_label": data.get("device_label", ""),
                    "client_name": "Mac (로컬)",
                    "updated_at": data.get("updated_at"),
                }
            }
    except Exception:
        pass
    return {}


def _write_all_afs_profiles(profiles: dict[str, dict]) -> None:
    tmp = ROOM_AFS_PROFILE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"profiles": profiles}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(ROOM_AFS_PROFILE_PATH)


@app.get("/api/mic/afs-profile")
async def api_get_afs_profile(device_key: str = Query("mac-mini-desk")):
    key = _sanitize_device_key(device_key)
    profiles = _load_all_afs_profiles()
    prof = profiles.get(key)
    if not prof:
        return {"device_key": key, "slots": [], "device_label": "", "client_name": "", "updated_at": None}
    return {"device_key": key, **prof}


@app.put("/api/mic/afs-profile")
async def api_save_afs_profile(req: AfsProfilePayload, device_key: str = Query("mac-mini-desk")):
    key = _sanitize_device_key(device_key)
    profiles = _load_all_afs_profiles()
    entry = {
        "slots": [s.model_dump() for s in req.slots[:6]],
        "device_label": req.device_label,
        "client_name": req.client_name or key,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    profiles[key] = entry
    _write_all_afs_profiles(profiles)
    freqs_str = ", ".join(f"{s['freq']:.0f}Hz({s['gainDb']:.0f}dB)" for s in entry["slots"]) or "none"
    logger.info("Room AFS profile saved [%s / %s]: %s", key, req.device_label or "default", freqs_str)
    return {"device_key": key, **entry}


@app.delete("/api/mic/afs-profile")
async def api_delete_afs_profile(device_key: str = Query("mac-mini-desk")):
    key = _sanitize_device_key(device_key)
    profiles = _load_all_afs_profiles()
    if key in profiles:
        del profiles[key]
        _write_all_afs_profiles(profiles)
    logger.info("Room AFS profile cleared [%s]", key)
    return {"ok": True, "device_key": key, "slots": []}


@app.post("/api/mic/howling-log")
async def api_log_howling_event(ev: HowlingLogEvent):
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(),
        **ev.model_dump(),
    }
    with HOWLING_LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    logger.info(
        "[HOWLING %s][%s] %.1fHz -> %.0fdB (Q=%.0f, prom=+%.1fdB, peak=%.1fdB, mic=%s, lat=%.0fms, gain=%.0f%%)",
        ev.source.upper(),
        ev.device_key or "unknown",
        ev.freq,
        ev.gain_db,
        ev.q,
        ev.prominence_db,
        ev.peak_db,
        ev.device_label or "default",
        ev.latency_ms,
        ev.mic_gain,
    )
    return {"ok": True}


def _analyze_diag_signal(arr, sr: int) -> dict:
    import numpy as np

    n = len(arr)
    if n == 0:
        return {"samples": 0}
    abs_a = np.abs(arr)
    peak = float(np.max(abs_a))
    rms = float(np.sqrt(np.mean(arr * arr)))
    peak_db = float(20.0 * np.log10(max(peak, 1e-9)))
    rms_db = float(20.0 * np.log10(max(rms, 1e-9)))
    clipped_99 = int(np.sum(abs_a >= 0.985))
    over_100 = int(np.sum(abs_a > 1.0))
    tanh_zone = int(np.sum(abs_a >= 0.78))
    dc_offset = float(np.mean(arr))

    # Detect sudden zero-dropouts (buffer underruns: >=64 consecutive exact zeros inside active audio)
    zero_runs = 0
    in_zero = 0
    active_mask = abs_a > 0.005
    if np.any(active_mask):
        first_act = int(np.argmax(active_mask))
        last_act = int(n - 1 - np.argmax(active_mask[::-1]))
        sub = abs_a[first_act:last_act + 1]
        for v in sub:
            if v < 1e-6:
                in_zero += 1
            else:
                if in_zero >= 64:
                    zero_runs += 1
                in_zero = 0

    # Detect sharp step glitches (|x[i] - x[i-1]| > 0.35 while surrounding samples are quiet)
    diffs = np.abs(np.diff(arr))
    sharp_jumps = int(np.sum(diffs > 0.35))

    # Spectral energy by band (only over active frames so silence doesn't skew averages)
    bands = [
        ("sub_20_100", 20, 100),
        ("low_100_250", 100, 250),
        ("mud_250_500", 250, 500),
        ("mid_500_1k", 500, 1000),
        ("umid_1k_2.5k", 1000, 2500),
        ("pres_2.5k_5k", 2500, 5000),
        ("sibil_5k_8k", 5000, 8000),
        ("air_8k_16k", 8000, 16000),
    ]
    win = np.hanning(4096)
    spec_acc = np.zeros(2049, dtype=np.float64)
    n_frames = 0
    for start in range(0, n - 4096, 2048):
        seg = arr[start:start + 4096]
        if float(np.sqrt(np.mean(seg * seg))) > 0.008:
            mag2 = np.abs(np.fft.rfft(seg * win)) ** 2
            spec_acc += mag2
            n_frames += 1
    if n_frames == 0 and n >= 4096:
        spec_acc = np.abs(np.fft.rfft(arr[:4096] * win)) ** 2
        n_frames = 1
    spec_avg = spec_acc / max(n_frames, 1)
    freqs = np.fft.rfftfreq(4096, d=1.0 / sr)
    band_db = {}
    for name, f0, f1 in bands:
        mask = (freqs >= f0) & (freqs < f1)
        pwr = float(np.mean(spec_avg[mask])) if np.any(mask) else 1e-18
        band_db[name] = round(10.0 * float(np.log10(max(pwr, 1e-18))), 1)

    return {
        "samples": n,
        "duration_s": round(n / sr, 2),
        "active_frames": n_frames,
        "peak": round(peak, 4),
        "peak_dbfs": round(peak_db, 1),
        "rms_dbfs": round(rms_db, 1),
        "clipped_99_samples": clipped_99,
        "over_0db_samples": over_100,
        "tanh_zone_samples": tanh_zone,
        "tanh_zone_pct": round(100.0 * tanh_zone / max(n, 1), 2),
        "dc_offset": round(dc_offset, 5),
        "zero_dropouts": zero_runs,
        "sharp_jumps": sharp_jumps,
        "band_db": band_db,
    }


@app.post("/api/mic/diag-capture")
async def api_mic_diag_capture(
    raw_f32: UploadFile = File(...),
    out_f32: UploadFile = File(...),
    meta: str = Form("{}"),
):
    import numpy as np
    import soundfile as sf

    raw_bytes = await raw_f32.read()
    out_bytes = await out_f32.read()
    meta_obj = json.loads(meta or "{}")
    sr = int(meta_obj.get("sample_rate") or 48000)

    raw_arr = np.frombuffer(raw_bytes, dtype="<f4").copy()
    out_arr = np.frombuffer(out_bytes, dtype="<f4").copy()

    sf.write(str(MIC_DIAG_RAW_PATH), raw_arr, sr, subtype="FLOAT")
    sf.write(str(MIC_DIAG_OUT_PATH), out_arr, sr, subtype="FLOAT")

    raw_stats = _analyze_diag_signal(raw_arr, sr)
    out_stats = _analyze_diag_signal(out_arr, sr)

    diff_db = {}
    for k in raw_stats.get("band_db", {}):
        if k in out_stats.get("band_db", {}):
            diff_db[k] = round(out_stats["band_db"][k] - raw_stats["band_db"][k], 1)

    report = {
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "meta": meta_obj,
        "raw": raw_stats,
        "out": out_stats,
        "band_diff_db": diff_db,
    }
    MIC_DIAG_REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(
        "[MIC DIAG] raw peak=%.1fdB rms=%.1fdB clip=%d drop=%d | out peak=%.1fdB rms=%.1fdB over0dB=%d tanh=%d(%.1f%%) drop=%d",
        raw_stats.get("peak_dbfs", -99),
        raw_stats.get("rms_dbfs", -99),
        raw_stats.get("clipped_99_samples", 0),
        raw_stats.get("zero_dropouts", 0),
        out_stats.get("peak_dbfs", -99),
        out_stats.get("rms_dbfs", -99),
        out_stats.get("over_0db_samples", 0),
        out_stats.get("tanh_zone_samples", 0),
        out_stats.get("tanh_zone_pct", 0.0),
        out_stats.get("zero_dropouts", 0),
    )
    return report


# Frontend static & PWA routes
if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
async def serve_index():
    return FileResponse(
        FRONTEND_DIR / "index.html",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
    )


@app.get("/manifest.json")
async def serve_manifest():
    return FileResponse(FRONTEND_DIR / "manifest.json", media_type="application/manifest+json")


@app.get("/favicon.ico")
async def serve_favicon():
    return FileResponse(FRONTEND_DIR / "icon.svg", media_type="image/svg+xml")
