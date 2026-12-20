"""
MR Studio · Modal Serverless GPU Worker
=======================================
Runs heavy AI stem separation (Demucs v4 / UVR-MDX / BS-RoFormer), yt-dlp URL extraction,
Shazam audio fingerprinting, and stable-ts + faster-whisper AI vocal lyric alignment
on demand using NVIDIA GPU, syncing all outputs directly to Cloudflare R2.

Deploy:
    pip install modal
    modal setup
    modal secret create mr-studio-secrets \\
      R2_ACCOUNT_ID=... \\
      R2_BUCKET=mr-studio \\
      R2_ACCESS_KEY_ID=... \\
      R2_SECRET_ACCESS_KEY=... \\
      WORKER_SECRET=...
    modal deploy cloud/modal_worker.py
"""

import hmac
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import Optional

import modal

APP_NAME = "mr-studio-gpu-worker"
app = modal.App(APP_NAME)

# Persistent volume caches Demucs / UVR-MDX / BS-RoFormer / Whisper weights across cold starts
models_volume = modal.Volume.from_name("mr-studio-models", create_if_missing=True)
worker_secret = modal.Secret.from_name("mr-studio-secrets")

# GPU container image: full AI separation + Whisper + yt-dlp + Shazam stack
gpu_image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install(
        "ffmpeg",
        "rubberband-cli",
        "libsndfile1",
        "curl",
        "unzip",
        "git",
    )
    # Install Deno (required by yt-dlp for YouTube JS signature challenges)
    .run_commands(
        "curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh",
    )
    .pip_install(
        "fastapi>=0.115.0",
        "pydantic>=2.9.0",
        "torch>=2.4.0",
        "torchaudio>=2.4.0",
        "audio-separator[gpu]>=0.24.0",
        "audioread>=3.0.1",
        "mutagen>=1.47.0",
        "soundfile>=0.12.1",
        "soxr>=0.5.0",
        "scipy>=1.13.0",
        "numpy>=1.26.0",
        "python-stretch>=0.3.0",
        "yt-dlp[default,curl-cffi]>=2026.1.1",
        "shazamio>=0.7.0",
        "requests>=2.32.0",
        "curl_cffi>=0.7.0",
        "pykakasi>=2.3.0",
        "pypinyin>=0.55.0",
        "opencc-python-reimplemented>=0.1.7",
        "stable-ts>=2.17.0",
        "faster-whisper>=1.1.0",
        "boto3>=1.35.0",
        "httpx>=0.27.0",
    )
    .env(
        {
            "MR_STUDIO_WORKER": "1",
            "MR_STUDIO_DATA_DIR": "/tmp/mr-studio-data",
            "MR_STUDIO_MODELS_DIR": "/models",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "PATH": "/usr/local/bin:/usr/bin:/bin",
        }
    )
    .add_local_dir("backend", remote_path="/app/backend")
)

# Lightweight CPU image for the tiny HTTP dispatcher endpoint (near-$0 idle cost)
api_image = modal.Image.debian_slim(python_version="3.12").pip_install(
    "fastapi>=0.115.0",
    "pydantic>=2.9.0",
)


def _notify_callback(callback_url: str, secret: str, song_id: str, fields: Optional[dict] = None) -> None:
    if not callback_url:
        return
    try:
        import httpx

        with httpx.Client(timeout=15.0) as client:
            client.post(
                callback_url,
                json={"song_id": song_id, "fields": fields or {}},
                headers={"X-Worker-Secret": secret} if secret else {},
            )
    except Exception as exc:
        logging.getLogger("mr-studio.modal").warning("Callback failed for %s: %s", song_id, exc)


@app.function(
    image=gpu_image,
    gpu="T4",
    timeout=900,
    volumes={"/models": models_volume},
    secrets=[worker_secret],
)
def run_separation_job(
    song_id: str,
    source_type: str,
    model_key: str,
    source_url: Optional[str] = None,
    orig_r2_key: Optional[str] = None,
    callback_url: str = "",
) -> dict:
    """Download/separate audio on NVIDIA GPU, fetch & AI-sync lyrics, upload all stems to R2."""
    # Ensure worker never re-dispatches recursively to itself
    os.environ.pop("MODAL_WORKER_URL", None)
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")

    from backend import cloud_storage
    from backend.audio_engine import _process_uploaded_song, _process_url_song
    from backend.storage import get_song, song_dir

    secret = os.environ.get("WORKER_SECRET", "").strip()
    sdir = song_dir(song_id)
    sdir.mkdir(parents=True, exist_ok=True)

    try:
        if source_type == "url":
            if not source_url:
                raise ValueError("source_url is required for URL jobs")
            _process_url_song(song_id, source_url, model_key)
        else:
            if not orig_r2_key:
                raise ValueError("orig_r2_key is required for upload jobs")
            local_orig = sdir / Path(orig_r2_key).name
            if not cloud_storage.ensure_local(orig_r2_key, local_orig):
                raise FileNotFoundError(f"R2에서 원본 오디오를 찾을 수 없습니다: {orig_r2_key}")
            _process_uploaded_song(song_id, local_orig, model_key)
            # Clean up raw uploaded source in R2 after separation succeeds to save storage
            try:
                cloud_storage.delete_key(orig_r2_key)
            except Exception:
                pass

        # Persist newly downloaded model weights in the Modal Volume
        models_volume.commit()

        final_song = get_song(song_id)
        _notify_callback(callback_url, secret, song_id)
        return {
            "ok": True,
            "song_id": song_id,
            "status": final_song.status if final_song else "unknown",
        }
    finally:
        shutil.rmtree(sdir, ignore_errors=True)


@app.function(
    image=gpu_image,
    gpu="T4",
    timeout=300,
    volumes={"/models": models_volume},
    secrets=[worker_secret],
)
def run_align_job(song_id: str) -> dict:
    """Run stable-ts + faster-whisper AI vocal lyric alignment on GPU and save lyrics.json to R2."""
    os.environ.pop("MODAL_WORKER_URL", None)
    if "/app" not in sys.path:
        sys.path.insert(0, "/app")

    from backend.lyrics_engine import align_lyrics_to_vocals
    from backend.storage import song_dir

    sdir = song_dir(song_id)
    try:
        payload = align_lyrics_to_vocals(song_id)
        models_volume.commit()
        return {"ok": True, "song_id": song_id, "lines": len(payload.lines)}
    finally:
        shutil.rmtree(sdir, ignore_errors=True)


@app.function(image=api_image, secrets=[worker_secret])
@modal.asgi_app()
def web_api():
    """Lightweight HTTP gateway called by the Cloud Run / Render web server."""
    from fastapi import FastAPI, HTTPException, Request

    gateway = FastAPI(title="MR Studio Modal GPU Gateway")

    def _check_secret(header_secret: Optional[str], body_secret: str) -> None:
        expected = os.environ.get("WORKER_SECRET", "").strip()
        if not expected:
            return
        provided = (header_secret or body_secret or "").strip()
        if not hmac.compare_digest(provided, expected):
            raise HTTPException(status_code=403, detail="Invalid worker secret")

    @gateway.get("/health")
    def health():
        return {"ok": True, "service": APP_NAME}

    @gateway.post("/separate", status_code=202)
    async def separate(request: Request):
        body = await request.json()
        if not isinstance(body, dict) or not body.get("song_id"):
            raise HTTPException(status_code=400, detail="song_id is required")
        _check_secret(request.headers.get("x-worker-secret"), str(body.get("worker_secret") or ""))
        call = run_separation_job.spawn(
            song_id=str(body["song_id"]),
            source_type=str(body.get("source_type") or "upload"),
            model_key=str(body.get("model_key") or "htdemucs"),
            source_url=body.get("source_url"),
            orig_r2_key=body.get("orig_r2_key"),
            callback_url=str(body.get("callback_url") or ""),
        )
        return {"ok": True, "call_id": call.object_id, "song_id": str(body["song_id"])}

    @gateway.post("/align-lyrics")
    async def align_lyrics(request: Request):
        body = await request.json()
        if not isinstance(body, dict) or not body.get("song_id"):
            raise HTTPException(status_code=400, detail="song_id is required")
        _check_secret(request.headers.get("x-worker-secret"), str(body.get("worker_secret") or ""))
        return run_align_job.remote(str(body["song_id"]))

    return gateway
