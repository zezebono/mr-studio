import concurrent.futures
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import soundfile as sf
from mutagen import File as MutagenFile
from scipy.ndimage import uniform_filter1d

from . import cloud_storage
from .config import AVAILABLE_MODELS, DEFAULT_PITCH_ENGINE, MODELS_DIR
from .lyrics_engine import align_lyrics_to_vocals, fetch_and_save_auto_lyrics
from .storage import get_song, song_dir, stems_dir, update_song

logger = logging.getLogger("ai-karaoke.audio")

EXTRA_PATH = "/opt/homebrew/bin:/usr/local/bin"
if EXTRA_PATH not in os.environ.get("PATH", ""):
    os.environ["PATH"] = f"{EXTRA_PATH}:{os.environ.get('PATH', '')}"

# Global queue/lock for AI separation (one separation job at a time on M4 MPS)
_separation_executor = concurrent.futures.ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="ai-sep"
)
# Low-priority background executor for speculative pitch pre-warming
_prewarm_executor = concurrent.futures.ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="pitch-warm"
)
_separator_cache_lock = threading.Lock()
_cached_separator = None
_cached_model_filename: Optional[str] = None

# Per-(song_id, stem_type, engine, semitones) locks for pitch shifting
_pitch_locks_guard = threading.Lock()
_pitch_locks: dict[tuple[str, str, str, int], threading.Lock] = {}


def _get_pitch_lock(song_id: str, stem_type: str, engine: str, semitones: int) -> threading.Lock:
    key = (song_id, stem_type, engine, semitones)
    with _pitch_locks_guard:
        if key not in _pitch_locks:
            _pitch_locks[key] = threading.Lock()
        return _pitch_locks[key]


def _require_bin(name: str) -> str:
    venv_candidate = Path(sys.executable).parent / name
    if venv_candidate.exists() and os.access(venv_candidate, os.X_OK):
        return str(venv_candidate)
    path = shutil.which(name)
    if not path:
        raise RuntimeError(f"필수 프로그램 '{name}'을 찾을 수 없습니다. Homebrew로 설치해 주세요.")
    return path


def get_audio_duration(audio_path: Path) -> float:
    ffprobe = _require_bin("ffprobe")
    cmd = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode == 0 and res.stdout.strip():
        try:
            return float(res.stdout.strip())
        except ValueError:
            pass
    return 0.0


def extract_metadata_and_cover(audio_path: Path, cover_out: Path) -> tuple[Optional[str], Optional[str], bool]:
    """Extract embedded title, artist, and album cover from an audio file."""
    title: Optional[str] = None
    artist: Optional[str] = None
    has_cover = False

    try:
        mf = MutagenFile(str(audio_path))
        if mf is None:
            return None, None, False

        tags = getattr(mf, "tags", None)
        if tags:
            for key in ("TIT2", "\xa9nam", "title", "TITLE"):
                if key in tags:
                    val = tags[key]
                    title = str(val[0] if isinstance(val, list) else val).strip()
                    break
            for key in ("TPE1", "\xa9ART", "artist", "ARTIST"):
                if key in tags:
                    val = tags[key]
                    artist = str(val[0] if isinstance(val, list) else val).strip()
                    break

            cover_bytes: Optional[bytes] = None
            if hasattr(mf, "pictures") and mf.pictures:
                cover_bytes = mf.pictures[0].data
            elif "covr" in tags and tags["covr"]:
                cover_bytes = bytes(tags["covr"][0])
            else:
                for k in list(tags.keys()):
                    if str(k).startswith("APIC"):
                        apic = tags[k]
                        if hasattr(apic, "data"):
                            cover_bytes = apic.data
                            break

            if cover_bytes:
                cover_out.write_bytes(cover_bytes)
                has_cover = True
    except Exception as exc:
        logger.debug("Metadata extraction skipped: %s", exc)

    return title, artist, has_cover


def _encode_m4a(src: Path, dst: Path) -> None:
    """Encode audio file to 256k AAC using Apple CoreAudio (aac_at) with software fallback."""
    ffmpeg = _require_bin("ffmpeg")
    tmp = dst.with_suffix(".tmp.m4a")
    for codec in ("aac_at", "aac"):
        cmd = [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-i",
            str(src),
            "-c:a",
            codec,
            "-b:a",
            "256k",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            str(tmp),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0 and tmp.exists():
            tmp.replace(dst)
            return
    raise RuntimeError(f"오디오 인코딩 실패: {res.stderr.strip()}")


def _encode_array_to_m4a(audio_2d: np.ndarray, sr: int, dst: Path) -> None:
    """Pipe float32 stereo PCM directly to macOS CoreAudio aac_at (zero temp WAV I/O, 2x faster)."""
    ffmpeg = _require_bin("ffmpeg")
    tmp = dst.with_suffix(".tmp.m4a")
    pcm_bytes = np.ascontiguousarray(audio_2d, dtype=np.float32).tobytes()
    channels = audio_2d.shape[1] if audio_2d.ndim == 2 else 1

    last_err = ""
    for codec in ("aac_at", "aac"):
        cmd = [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-f",
            "f32le",
            "-ar",
            str(sr),
            "-ac",
            str(channels),
            "-i",
            "pipe:0",
            "-c:a",
            codec,
            "-b:a",
            "256k",
            "-movflags",
            "+faststart",
            str(tmp),
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            _, err = proc.communicate(pcm_bytes)
        except BrokenPipeError:
            err = proc.stderr.read() if proc.stderr else b""
            proc.wait()
        if proc.returncode == 0 and tmp.exists():
            tmp.replace(dst)
            return
        last_err = err.decode("utf-8", errors="ignore").strip()
    raise RuntimeError(f"파이프 오디오 인코딩 실패: {last_err}")


def _normalize_to_flac(src: Path, dst: Path) -> None:
    ffmpeg = _require_bin("ffmpeg")
    tmp = dst.with_suffix(".tmp.flac")
    cmd = [
        ffmpeg,
        "-y",
        "-v",
        "error",
        "-i",
        str(src),
        "-c:a",
        "flac",
        "-ar",
        "44100",
        "-ac",
        "2",
        str(tmp),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FLAC 변환 실패: {res.stderr.strip()}")
    tmp.replace(dst)


def _de_duck_mr(mr_2d: np.ndarray, vocals_path: Path, sr: int, strength: float = 0.72) -> np.ndarray:
    """
    Inverse mastering-limiter compensation (Vocal De-Ducking, ~0.15s):
    Smoothly restores MR loudness ONLY where loud vocals in a heavily limited master
    ducked the accompaniment, eliminating 4–6dB volume pumping when vocals enter/pause.
    """
    if not vocals_path.exists() or mr_2d.size == 0:
        return mr_2d
    try:
        voc_2d, _ = sf.read(str(vocals_path), dtype="float32", always_2d=True)
    except Exception:
        return mr_2d

    n = min(len(mr_2d), len(voc_2d))
    hop = int(sr * 0.05)  # 50ms frames
    nf = n // hop
    if nf < 10:
        return mr_2d

    mr_m = mr_2d[: nf * hop].mean(axis=1).reshape(nf, hop)
    vc_m = voc_2d[: nf * hop].mean(axis=1).reshape(nf, hop)
    tot_m = (mr_2d[: nf * hop] + voc_2d[: nf * hop]).mean(axis=1).reshape(nf, hop)

    mr_rms = np.sqrt(np.mean(mr_m * mr_m, axis=1) + 1e-10)
    vc_rms = np.sqrt(np.mean(vc_m * vc_m, axis=1) + 1e-10)
    tot_rms = np.sqrt(np.mean(tot_m * tot_m, axis=1) + 1e-10)

    mr_env = uniform_filter1d(mr_rms, size=5)
    vc_env = uniform_filter1d(vc_rms, size=5)
    tot_env = uniform_filter1d(tot_rms, size=5)

    loud_ref = float(np.percentile(tot_env, 90)) or 0.2
    limiter_activity = np.clip((tot_env - loud_ref * 0.30) / (loud_ref * 0.45), 0.0, 1.0)
    voc_share = vc_env / (mr_env + vc_env + 1e-6)
    mr_present = np.clip((mr_env - loud_ref * 0.08) / (loud_ref * 0.12), 0.0, 1.0)

    gain_f = 1.0 + strength * limiter_activity * mr_present * np.clip(voc_share, 0.0, 0.72)
    gain_f = uniform_filter1d(gain_f, size=7)
    gain_f = np.clip(gain_f, 1.0, 1.50)

    x_frames = (np.arange(nf) + 0.5) * hop
    x_samples = np.arange(len(mr_2d))
    gain_s = np.interp(x_samples, x_frames, gain_f).astype(np.float32)[:, np.newaxis]
    return mr_2d * gain_s


def _encode_de_ducked_mr(mr_raw: Path, vocals_raw: Path, dst_m4a: Path) -> None:
    mr_data, sr = sf.read(str(mr_raw), dtype="float32", always_2d=True)
    mr_data = _de_duck_mr(mr_data, vocals_raw, sr)
    mr_data = _soft_limit(mr_data)
    _encode_array_to_m4a(mr_data, sr, dst_m4a)


def _soft_limit(audio: np.ndarray, ceiling: float = 0.98, knee: float = 0.90) -> np.ndarray:
    """Softly limit only transient peaks above `knee` so track loudness stays 100% consistent."""
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak <= ceiling:
        return audio
    headroom = ceiling - knee
    abs_x = np.abs(audio)
    over = np.maximum(0.0, abs_x - knee)
    limited = np.where(
        abs_x > knee,
        np.sign(audio) * (knee + headroom * np.tanh(over / headroom)),
        audio,
    )
    return limited.astype(np.float32, copy=False)


def _mix_stems_to_flac(stem_paths: list[Path], out_path: Path) -> None:
    """Sum multiple equal-length stems losslessly in float32 and write 24-bit FLAC."""
    arrays: list[np.ndarray] = []
    sr = 44100
    for p in stem_paths:
        data, sr = sf.read(str(p), dtype="float32", always_2d=True)
        arrays.append(data)
    min_len = min(a.shape[0] for a in arrays)
    mixed = np.zeros((min_len, arrays[0].shape[1]), dtype=np.float32)
    for a in arrays:
        mixed += a[:min_len]
    mixed = _soft_limit(mixed)
    tmp = out_path.with_suffix(".tmp.flac")
    sf.write(str(tmp), mixed, sr, format="FLAC", subtype="PCM_24")
    tmp.replace(out_path)


def _get_separator(model_key: str, model_filename: str, output_dir: Path):
    """Lazily initialize and reuse Separator with M4-optimized precision & speed settings."""
    global _cached_separator, _cached_model_filename

    from audio_separator.separator import Separator

    with _separator_cache_lock:
        if _cached_separator is not None and _cached_model_filename == model_filename:
            _cached_separator.output_dir = str(output_dir)
            if getattr(_cached_separator, "model_instance", None) is not None:
                _cached_separator.model_instance.output_dir = str(output_dir)
            return _cached_separator

        logger.info("Loading separation model: %s (%s)", model_key, model_filename)
        use_autocast = model_key == "bs_roformer"
        sep = Separator(
            log_level=logging.WARNING,
            model_file_dir=str(MODELS_DIR),
            output_dir=str(output_dir),
            output_format="FLAC",
            sample_rate=44100,
            use_autocast=use_autocast,
            mdx_params={
                "hop_length": 1024,
                "segment_size": 256,
                "overlap": 0.25,
                "batch_size": 1,
                "enable_denoise": False,
            },
            demucs_params={
                "segment_size": "Default",
                "shifts": 1,
                "overlap": 0.25,
                "segments_enabled": True,
            },
            mdxc_params={
                "segment_size": 256,
                "override_model_segment_size": False,
                "batch_size": 4,
                "overlap": 2,
                "pitch_shift": 0,
            },
        )
        sep.load_model(model_filename=model_filename)
        _cached_separator = sep
        _cached_model_filename = model_filename
        return sep


def _resolve_sep_outputs(output_files: list[str], sep_tmp: Path) -> list[Path]:
    resolved: list[Path] = []
    for f in output_files:
        p = Path(f)
        if not p.is_absolute():
            p = sep_tmp / p
        if p.exists():
            resolved.append(p)
    return resolved


def _extract_drums_from_mr(mr_raw: Path, target_song_dir: Path) -> tuple[Path, Path]:
    """
    Use fast Demucs v4 (~45s on M4) on an already-clean MR to isolate `drums_raw.flac`
    and compute phase-exact `harmonic_raw.flac = mr_raw - drums_raw`.
    That way drums stay 100% untouched during pitch shifting while losing ZERO MR detail!
    """
    sep_tmp = target_song_dir / "_drum_tmp"
    if sep_tmp.exists():
        shutil.rmtree(sep_tmp, ignore_errors=True)
    sep_tmp.mkdir(parents=True, exist_ok=True)

    try:
        sep = _get_separator("htdemucs", "htdemucs.yaml", sep_tmp)
        resolved = _resolve_sep_outputs(sep.separate(str(mr_raw)), sep_tmp)

        drums_src: Optional[Path] = None
        for p in resolved:
            if "(drums)" in p.name.lower() or "_drums" in p.name.lower():
                drums_src = p
                break
        if not drums_src:
            raise RuntimeError("드럼 스템을 추출하지 못했습니다.")

        mr_data, sr = sf.read(str(mr_raw), dtype="float32", always_2d=True)
        drums_data, _ = sf.read(str(drums_src), dtype="float32", always_2d=True)
        min_len = min(mr_data.shape[0], drums_data.shape[0])
        drums_aligned = drums_data[:min_len]
        harmonic_data = mr_data[:min_len] - drums_aligned

        drums_raw = target_song_dir / "drums_raw.flac"
        harmonic_raw = target_song_dir / "harmonic_raw.flac"

        d_tmp = drums_raw.with_suffix(".tmp.flac")
        h_tmp = harmonic_raw.with_suffix(".tmp.flac")
        sf.write(str(d_tmp), drums_aligned, sr, format="FLAC", subtype="PCM_24")
        sf.write(str(h_tmp), harmonic_data, sr, format="FLAC", subtype="PCM_24")
        d_tmp.replace(drums_raw)
        h_tmp.replace(harmonic_raw)
        return drums_raw, harmonic_raw
    finally:
        shutil.rmtree(sep_tmp, ignore_errors=True)


def _separate_audio_file(
    input_audio: Path,
    target_song_dir: Path,
    model_key: str,
    on_progress: Optional[Callable[[int, str], None]] = None,
) -> tuple[Path, Path, bool]:
    """Run AI separation; produce mr_raw, vocals_raw, and (for 4-stem/hybrid) drums_raw + harmonic_raw."""
    model_info = AVAILABLE_MODELS.get(model_key, AVAILABLE_MODELS["htdemucs"])
    model_filename = model_info["filename"]

    sep_tmp = target_song_dir / "_sep_tmp"
    if sep_tmp.exists():
        shutil.rmtree(sep_tmp, ignore_errors=True)
    sep_tmp.mkdir(parents=True, exist_ok=True)

    try:
        if on_progress:
            on_progress(35, f"AI 모델 로드 중 ({model_info['label']})...")
        sep = _get_separator(model_key, model_filename, sep_tmp)

        if on_progress:
            on_progress(50, "Apple M4 GPU로 보컬·악기 분리 중...")

        resolved_files = _resolve_sep_outputs(sep.separate(str(input_audio)), sep_tmp)

        vocals_src: Optional[Path] = None
        mr_src: Optional[Path] = None
        drums_src: Optional[Path] = None
        bass_src: Optional[Path] = None
        other_src: Optional[Path] = None

        for p in resolved_files:
            lower = p.name.lower()
            if "(vocals)" in lower or "_vocals" in lower:
                vocals_src = p
            elif "(drums)" in lower or "_drums" in lower:
                drums_src = p
            elif "(bass)" in lower or "_bass" in lower:
                bass_src = p
            elif "(other)" in lower or "_other" in lower:
                other_src = p
            elif "(instrumental)" in lower or "(no_vocals)" in lower or "instrumental" in lower:
                mr_src = p

        mr_raw = target_song_dir / "mr_raw.flac"
        vocals_raw = target_song_dir / "vocals_raw.flac"
        has_drum_stem = False

        # Case 1: Native 4-stem output (htdemucs -> vocals + drums + bass + other)
        if vocals_src and drums_src and (bass_src or other_src):
            harmonic_parts = [p for p in (bass_src, other_src) if p is not None]
            drums_raw = target_song_dir / "drums_raw.flac"
            harmonic_raw = target_song_dir / "harmonic_raw.flac"

            shutil.move(str(vocals_src), str(vocals_raw))
            shutil.move(str(drums_src), str(drums_raw))
            _mix_stems_to_flac(harmonic_parts, harmonic_raw)
            _mix_stems_to_flac([drums_raw, harmonic_raw], mr_raw)
            has_drum_stem = True
            return mr_raw, vocals_raw, has_drum_stem

        # Case 2: 2-stem output (UVR-MDX HQ / BS-RoFormer)
        if not vocals_src or not mr_src:
            raise RuntimeError(
                f"AI 분리 결과를 식별할 수 없습니다. 생성 파일: {[p.name for p in resolved_files]}"
            )

        shutil.move(str(mr_src), str(mr_raw))
        shutil.move(str(vocals_src), str(vocals_raw))

        # Always extract drums from 2-stem MR (UVR-MDX HQ / BS-RoFormer) so ALL models preserve drums!
        if on_progress:
            on_progress(72, "드럼 스템 분리 중 (키 조절 시 드럼 원음 100% 보존)...")
        _extract_drums_from_mr(mr_raw, target_song_dir)
        has_drum_stem = True

        return mr_raw, vocals_raw, has_drum_stem
    finally:
        shutil.rmtree(sep_tmp, ignore_errors=True)


def _download_url_audio(url: str, target_song_dir: Path) -> tuple[Path, str, str, float, bool]:
    """Download audio + metadata + cover via yt-dlp with resilient YouTube 403 fallbacks."""
    yt_dlp = _require_bin("yt-dlp")
    deno_path = shutil.which("deno")
    dl_tmp = target_song_dir / "_dl_tmp"

    out_tpl = str(dl_tmp / "source.%(ext)s")
    base_cmd = [
        yt_dlp,
        "--no-playlist",
        "--no-warnings",
        "--no-cache-dir",
        "--force-ipv4",
        "--retries",
        "3",
        "--fragment-retries",
        "3",
        "-f",
        "bestaudio/best",
        "--extract-audio",
        "--audio-format",
        "flac",
        "--audio-quality",
        "0",
        "--write-info-json",
        "--write-thumbnail",
        "--convert-thumbnails",
        "jpg",
        "-o",
        out_tpl,
    ]
    if deno_path:
        base_cmd.extend(["--js-runtimes", f"deno:{deno_path}"])

    attempts: list[list[str]] = [
        base_cmd + [url],
        base_cmd + ["--extractor-args", "youtube:player_client=android_vr,tv,web", url],
        base_cmd + ["--extractor-args", "youtube:player_client=ios,mweb", url],
    ]

    last_err = "URL 다운로드 실패"
    succeeded = False
    for idx, cmd in enumerate(attempts):
        if dl_tmp.exists():
            shutil.rmtree(dl_tmp, ignore_errors=True)
        dl_tmp.mkdir(parents=True, exist_ok=True)

        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            succeeded = True
            break

        stderr_lines = [ln.strip() for ln in res.stderr.splitlines() if ln.strip()]
        last_err = stderr_lines[-1] if stderr_lines else last_err
        logger.warning("yt-dlp attempt %d failed: %s", idx + 1, last_err)

    if not succeeded:
        shutil.rmtree(dl_tmp, ignore_errors=True)
        raise RuntimeError(f"URL 가져오기 실패: {last_err}")

    audio_candidates = [
        p
        for p in dl_tmp.iterdir()
        if p.suffix.lower() in {".flac", ".wav", ".m4a", ".mp3", ".opus", ".webm"}
    ]
    if not audio_candidates:
        shutil.rmtree(dl_tmp, ignore_errors=True)
        raise RuntimeError("URL에서 오디오 파일을 추출하지 못했습니다.")

    audio_file = target_song_dir / f"original{audio_candidates[0].suffix.lower()}"
    shutil.move(str(audio_candidates[0]), str(audio_file))

    title = "Untitled"
    artist = "Unknown Artist"
    duration = 0.0
    info_files = list(dl_tmp.glob("*.info.json"))
    if info_files:
        try:
            info = json.loads(info_files[0].read_text(encoding="utf-8"))
            title = (info.get("track") or info.get("title") or title).strip()
            artist = (
                info.get("artist")
                or info.get("creator")
                or info.get("uploader")
                or info.get("channel")
                or artist
            ).strip()
            if info.get("duration"):
                duration = float(info["duration"])
        except Exception:
            pass

    if duration <= 0:
        duration = get_audio_duration(audio_file)

    has_cover = False
    for img in dl_tmp.glob("*.jpg"):
        shutil.move(str(img), str(target_song_dir / "cover.jpg"))
        has_cover = True
        break

    shutil.rmtree(dl_tmp, ignore_errors=True)
    return audio_file, title, artist, duration, has_cover


def _upload_song_artifacts_to_r2(song_id: str) -> None:
    """Sync generated raw stems, cover art, and initial M4A tracks to Cloudflare R2."""
    if not cloud_storage.is_r2_enabled():
        return
    sdir = song_dir(song_id)
    stdir = stems_dir(song_id)
    uploads: list[tuple[str, Path, str]] = [
        (f"library/{song_id}/cover.jpg", sdir / "cover.jpg", "image/jpeg"),
        (f"library/{song_id}/mr_raw.flac", sdir / "mr_raw.flac", "audio/flac"),
        (f"library/{song_id}/vocals_raw.flac", sdir / "vocals_raw.flac", "audio/flac"),
        (f"library/{song_id}/drums_raw.flac", sdir / "drums_raw.flac", "audio/flac"),
        (f"library/{song_id}/harmonic_raw.flac", sdir / "harmonic_raw.flac", "audio/flac"),
        (f"library/{song_id}/stems/mr_p0.m4a", stdir / "mr_p0.m4a", "audio/mp4"),
        (f"library/{song_id}/stems/vocals_p0.m4a", stdir / "vocals_p0.m4a", "audio/mp4"),
    ]
    existing = [(k, p, ct) for k, p, ct in uploads if p.exists()]
    if not existing:
        return
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(cloud_storage.put_file, k, p, ct) for k, p, ct in existing]
        for f in futs:
            f.result()


def _finish_initial_encoding(song_id: str, mr_raw: Path, vocals_raw: Path) -> None:
    sdir = stems_dir(song_id)
    sdir.mkdir(parents=True, exist_ok=True)
    mr_p0 = sdir / "mr_p0.m4a"
    vocals_p0 = sdir / "vocals_p0.m4a"

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_encode_de_ducked_mr, mr_raw, vocals_raw, mr_p0)
        f2 = pool.submit(_encode_m4a, vocals_raw, vocals_p0)
        f1.result()
        f2.result()

    _upload_song_artifacts_to_r2(song_id)


def _process_uploaded_song(song_id: str, input_audio: Path, model_key: str) -> None:
    try:
        sdir = song_dir(song_id)
        update_song(
            song_id,
            status="separating",
            progress=20,
            status_message="오디오 전처리 중...",
        )

        norm_input = sdir / "input_44k.flac"
        _normalize_to_flac(input_audio, norm_input)

        duration = get_audio_duration(norm_input)
        update_song(song_id, duration=duration)

        def on_prog(pct: int, msg: str):
            update_song(song_id, status="separating", progress=pct, status_message=msg)

        mr_raw, vocals_raw, has_drum_stem = _separate_audio_file(norm_input, sdir, model_key, on_prog)
        norm_input.unlink(missing_ok=True)

        update_song(
            song_id,
            status="encoding",
            progress=88,
            has_drum_stem=has_drum_stem,
            status_message="고음질 스트리밍 트랙 생성 중...",
        )
        _finish_initial_encoding(song_id, mr_raw, vocals_raw)

        song_now = get_song(song_id)
        if song_now:
            try:
                update_song(
                    song_id,
                    status="encoding",
                    progress=95,
                    status_message="오디오 핑거프린트 인식 및 가사 매칭 중...",
                )
                lyr_payload = fetch_and_save_auto_lyrics(song_id, song_now.title, song_now.artist, duration)
                if lyr_payload.lines and lyr_payload.source != "ai-vocal-align":
                    update_song(
                        song_id,
                        status="encoding",
                        progress=97,
                        status_message="AI 보컬 음성 기준 가사 정밀 싱크 중...",
                    )
                    align_lyrics_to_vocals(song_id)
            except Exception as exc:
                logger.warning("Auto lyrics skipped for %s: %s", song_id, exc)

        update_song(
            song_id,
            status="ready",
            progress=100,
            has_drum_stem=has_drum_stem,
            status_message="준비 완료",
            cached_pitches=[0],
        )
        # Pre-warm commonly used keys (-2, -1, -3) in the background on local machines;
        # ephemeral cloud GPU workers skip background threads and let the web server shift on demand (~2s).
        if os.environ.get("MR_STUDIO_WORKER") != "1":
            schedule_pitch_prewarm(song_id, [-2, -1, -3], DEFAULT_PITCH_ENGINE)
    except Exception as exc:
        logger.exception("Failed processing uploaded song %s", song_id)
        update_song(
            song_id,
            status="error",
            status_message="처리 중 오류가 발생했습니다.",
            error_message=str(exc),
        )


def _process_url_song(song_id: str, url: str, model_key: str) -> None:
    try:
        sdir = song_dir(song_id)
        update_song(
            song_id,
            status="downloading",
            progress=10,
            status_message="URL에서 오디오 추출 중...",
        )

        audio_file, title, artist, duration, has_cover = _download_url_audio(url, sdir)
        update_song(
            song_id,
            title=title,
            artist=artist,
            duration=duration,
            has_cover=has_cover,
            status="separating",
            progress=25,
            status_message="오디오 전처리 중...",
        )

        norm_input = sdir / "input_44k.flac"
        _normalize_to_flac(audio_file, norm_input)

        def on_prog(pct: int, msg: str):
            update_song(song_id, status="separating", progress=pct, status_message=msg)

        mr_raw, vocals_raw, has_drum_stem = _separate_audio_file(norm_input, sdir, model_key, on_prog)
        norm_input.unlink(missing_ok=True)

        update_song(
            song_id,
            status="encoding",
            progress=88,
            has_drum_stem=has_drum_stem,
            status_message="고음질 스트리밍 트랙 생성 중...",
        )
        _finish_initial_encoding(song_id, mr_raw, vocals_raw)

        song_now = get_song(song_id)
        if song_now:
            try:
                update_song(
                    song_id,
                    status="encoding",
                    progress=95,
                    status_message="오디오 핑거프린트 인식 및 가사 매칭 중...",
                )
                lyr_payload = fetch_and_save_auto_lyrics(song_id, song_now.title, song_now.artist, duration)
                if lyr_payload.lines and lyr_payload.source != "ai-vocal-align":
                    update_song(
                        song_id,
                        status="encoding",
                        progress=97,
                        status_message="AI 보컬 음성 기준 가사 정밀 싱크 중...",
                    )
                    align_lyrics_to_vocals(song_id)
            except Exception as exc:
                logger.warning("Auto lyrics skipped for %s: %s", song_id, exc)

        update_song(
            song_id,
            status="ready",
            progress=100,
            has_drum_stem=has_drum_stem,
            status_message="준비 완료",
            cached_pitches=[0],
        )
        if os.environ.get("MR_STUDIO_WORKER") != "1":
            schedule_pitch_prewarm(song_id, [-2, -1, -3], DEFAULT_PITCH_ENGINE)
    except Exception as exc:
        logger.exception("Failed processing URL song %s", song_id)
        update_song(
            song_id,
            status="error",
            status_message="URL 처리 중 오류가 발생했습니다.",
            error_message=str(exc),
        )


def modal_worker_url() -> str:
    return os.environ.get("MODAL_WORKER_URL", "").strip().rstrip("/")


def _worker_secret() -> str:
    return os.environ.get("WORKER_SECRET", "").strip()


def _public_api_base() -> str:
    return os.environ.get("PUBLIC_API_BASE_URL", "").strip().rstrip("/")


def _dispatch_modal_separate(
    song_id: str,
    source_type: str,
    model_key: str,
    source_url: Optional[str] = None,
    orig_r2_key: Optional[str] = None,
) -> None:
    """Dispatch heavy GPU separation job to Modal Serverless GPU asynchronously."""
    import httpx

    worker = modal_worker_url()
    payload = {
        "song_id": song_id,
        "source_type": source_type,
        "source_url": source_url,
        "orig_r2_key": orig_r2_key,
        "model_key": model_key,
        "callback_url": f"{_public_api_base()}/api/internal/job-status" if _public_api_base() else "",
        "worker_secret": _worker_secret(),
    }
    try:
        update_song(song_id, status="separating", progress=12, status_message="☁️ Modal GPU 워커 시작 중...")
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(
                f"{worker}/separate",
                json=payload,
                headers={"X-Worker-Secret": _worker_secret()} if _worker_secret() else {},
            )
            resp.raise_for_status()
        logger.info("Dispatched Modal GPU job for %s (%s)", song_id, model_key)
    except Exception as exc:
        logger.exception("Modal GPU dispatch failed for %s", song_id)
        update_song(
            song_id,
            status="error",
            status_message="클라우드 GPU 워커 호출에 실패했습니다.",
            error_message=str(exc),
        )


def enqueue_uploaded_song(song_id: str, input_audio: Path, model_key: str) -> None:
    if modal_worker_url() and cloud_storage.is_r2_enabled():
        orig_key = f"library/{song_id}/{input_audio.name}"
        cloud_storage.put_file(orig_key, input_audio)
        cover_path = song_dir(song_id) / "cover.jpg"
        if cover_path.exists():
            cloud_storage.put_file(f"library/{song_id}/cover.jpg", cover_path, "image/jpeg")
        _separation_executor.submit(_dispatch_modal_separate, song_id, "upload", model_key, None, orig_key)
        return
    _separation_executor.submit(_process_uploaded_song, song_id, input_audio, model_key)


def enqueue_url_song(song_id: str, url: str, model_key: str) -> None:
    if modal_worker_url() and cloud_storage.is_r2_enabled():
        _separation_executor.submit(_dispatch_modal_separate, song_id, "url", model_key, url, None)
        return
    _separation_executor.submit(_process_url_song, song_id, url, model_key)


def upgrade_song_with_drum_split(song_id: str) -> bool:
    """
    Upgrade an existing 2-stem song in-place (~45s on M4) by splitting drums from mr_raw.flac,
    then clearing old pitched MR caches so future pitch shifts keep drums 100% untouched!
    """
    sdir = song_dir(song_id)
    mr_raw = sdir / "mr_raw.flac"
    if not mr_raw.exists():
        raise FileNotFoundError("MR 원본 파일이 없습니다.")

    # Run inside the single-worker separation executor so MPS isn't contended
    fut = _separation_executor.submit(_extract_drums_from_mr, mr_raw, sdir)
    fut.result()

    # Clear cached non-zero pitched stems so they regenerate with untouched drums
    stdir = stems_dir(song_id)
    if stdir.exists():
        for f in stdir.glob("*.m4a"):
            if f.name not in {"mr_p0.m4a", "vocals_p0.m4a"}:
                f.unlink(missing_ok=True)

    update_song(song_id, has_drum_stem=True, cached_pitches=[0])
    return True


# ---------------- Studio Multi-Engine Pitch Shifting ----------------

def _signalsmith_shift_array(audio_2d: np.ndarray, sr: int, semitones: int) -> np.ndarray:
    """Zero-latency, crystal-clear polyphonic pitch shift via Signalsmith Stretch (C++)."""
    import python_stretch as ps

    # audio_2d is (samples, channels) -> transpose to (channels, samples)
    data_ch = np.ascontiguousarray(audio_2d.T, dtype=np.float32)
    stretch = ps.Signalsmith.Stretch()
    stretch.preset(data_ch.shape[0], int(sr))
    stretch.setTransposeSemitones(float(semitones))
    shifted_ch = stretch.process(data_ch)
    return np.ascontiguousarray(shifted_ch.T, dtype=np.float32)


def _rubberband_shift_to_wav(src: Path, dst_wav: Path, semitones: int, preserve_formants: bool) -> None:
    """
    Run Rubber Band R2 (-2): ~16x faster than R3 (-3) on M4 (2.8s vs 44s on 4m48s tracks!).
    - preserve_formants=False for MR/instruments (prevents muddy/muffled sound)
    - preserve_formants=True ONLY for solo guide vocals
    """
    rubberband = _require_bin("rubberband")
    cmd = [rubberband, "-q", "-2"]
    if preserve_formants:
        cmd.append("-F")
    cmd.extend(["-p", str(semitones), str(src), str(dst_wav)])
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"피치 변환 실패: {res.stderr.strip()}")


def _shift_mr_to_m4a(
    sdir: Path,
    dst_m4a: Path,
    semitones: int,
    engine: str,
) -> None:
    """
    Shift MR with maximum clarity and speed:
    - Keeps drums 100% untouched (0 shift) when `drums_raw.flac` & `harmonic_raw.flac` exist.
    - Pipes mixed float32 PCM directly into macOS CoreAudio `aac_at` (no temp WAV write!).
    """
    drums_raw = sdir / "drums_raw.flac"
    harmonic_raw = sdir / "harmonic_raw.flac"
    mr_raw = sdir / "mr_raw.flac"
    use_drums = drums_raw.exists() and harmonic_raw.exists()
    source_to_shift = harmonic_raw if use_drums else mr_raw

    rb_tmp = dst_m4a.with_suffix(".rb.wav")
    try:
        if engine == "signalsmith":
            harm_data, sr = sf.read(str(source_to_shift), dtype="float32", always_2d=True)
            shifted_harm = _signalsmith_shift_array(harm_data, sr, semitones)
        else:
            _rubberband_shift_to_wav(source_to_shift, rb_tmp, semitones, preserve_formants=False)
            shifted_harm, sr = sf.read(str(rb_tmp), dtype="float32", always_2d=True)

        if use_drums:
            drums_data, _ = sf.read(str(drums_raw), dtype="float32", always_2d=True)
            min_len = min(drums_data.shape[0], shifted_harm.shape[0])
            final_mix = drums_data[:min_len] + shifted_harm[:min_len]
        else:
            final_mix = shifted_harm

        final_mix = _de_duck_mr(final_mix, sdir / "vocals_raw.flac", sr)
        final_mix = _soft_limit(final_mix)
        _encode_array_to_m4a(final_mix, sr, dst_m4a)
    finally:
        rb_tmp.unlink(missing_ok=True)


def _shift_vocals_to_m4a(vocals_raw: Path, dst_m4a: Path, semitones: int) -> None:
    """Shift solo guide vocals with fast Rubber Band R2 + formant preservation (-F, ~2.8s)."""
    tmp_wav = dst_m4a.with_suffix(".voc.wav")
    try:
        _rubberband_shift_to_wav(vocals_raw, tmp_wav, semitones, preserve_formants=True)
        _encode_m4a(tmp_wav, dst_m4a)
    finally:
        tmp_wav.unlink(missing_ok=True)


def schedule_pitch_prewarm(
    song_id: str,
    semitones_list: list[int],
    engine: str = DEFAULT_PITCH_ENGINE,
) -> None:
    """Speculatively pre-render MR-only adjacent/common keys in background (fast & lightweight)."""
    def _warm_one(semi: int):
        try:
            song = get_song(song_id)
            if not song or song.status != "ready":
                return
            ensure_pitched_mr(song_id, semi, engine)
        except Exception as exc:
            logger.debug("Pre-warm skipped for %s (%+d): %s", song_id, semi, exc)

    for semi in semitones_list:
        if -8 <= semi <= 8 and semi != 0:
            _prewarm_executor.submit(_warm_one, semi)


def _stem_output_path(song_id: str, stem_type: str, semitones: int, engine: str) -> Path:
    stdir = stems_dir(song_id)
    if semitones == 0:
        return stdir / f"{stem_type}_p0.m4a"
    return stdir / f"{stem_type}_{engine}_p{semitones}.m4a"


def is_vocals_cached(song_id: str, semitones: int, engine: str = DEFAULT_PITCH_ENGINE) -> bool:
    if engine not in {"signalsmith", "rubberband"}:
        engine = DEFAULT_PITCH_ENGINE
    local_p = _stem_output_path(song_id, "vocals", semitones, engine)
    if local_p.exists():
        return True
    if cloud_storage.is_r2_enabled():
        return cloud_storage.exists(f"library/{song_id}/stems/{local_p.name}")
    return False


def ensure_pitched_mr(
    song_id: str,
    semitones: int,
    engine: str = DEFAULT_PITCH_ENGINE,
) -> Path:
    """Generate (or return cached) MR track shifted by `semitones` without touching vocals."""
    if engine not in {"signalsmith", "rubberband"}:
        engine = DEFAULT_PITCH_ENGINE

    sdir = song_dir(song_id)
    stems_dir(song_id).mkdir(parents=True, exist_ok=True)
    mr_out = _stem_output_path(song_id, "mr", semitones, engine)
    r2_out_key = f"library/{song_id}/stems/{mr_out.name}"
    if mr_out.exists():
        return mr_out
    if cloud_storage.is_r2_enabled() and cloud_storage.exists(r2_out_key):
        cloud_storage.ensure_local(r2_out_key, mr_out)
        return mr_out

    lock = _get_pitch_lock(song_id, "mr", engine, semitones)
    with lock:
        if mr_out.exists():
            return mr_out
        mr_raw = sdir / "mr_raw.flac"
        vocals_raw = sdir / "vocals_raw.flac"
        drums_raw = sdir / "drums_raw.flac"
        harm_raw = sdir / "harmonic_raw.flac"
        if cloud_storage.is_r2_enabled():
            cloud_storage.ensure_local(f"library/{song_id}/mr_raw.flac", mr_raw)
            cloud_storage.ensure_local(f"library/{song_id}/vocals_raw.flac", vocals_raw)
            cloud_storage.ensure_local(f"library/{song_id}/drums_raw.flac", drums_raw)
            cloud_storage.ensure_local(f"library/{song_id}/harmonic_raw.flac", harm_raw)
        if not mr_raw.exists():
            raise FileNotFoundError("분리된 원본 MR 파일이 없습니다.")

        if semitones == 0:
            _encode_de_ducked_mr(mr_raw, vocals_raw, mr_out)
        else:
            _shift_mr_to_m4a(sdir, mr_out, semitones, engine)

        if cloud_storage.is_r2_enabled():
            cloud_storage.put_file(r2_out_key, mr_out, "audio/mp4")

        song = get_song(song_id)
        if song:
            has_drums = drums_raw.exists() and harm_raw.exists()
            updated_pitches = sorted(set(song.cached_pitches + [semitones]))
            update_song(song_id, cached_pitches=updated_pitches, has_drum_stem=has_drums)

        return mr_out


def ensure_pitched_vocals(
    song_id: str,
    semitones: int,
    engine: str = DEFAULT_PITCH_ENGINE,
) -> Path:
    """Generate (or return cached) guide vocals track on-demand when user enables guide vocals."""
    if engine not in {"signalsmith", "rubberband"}:
        engine = DEFAULT_PITCH_ENGINE

    sdir = song_dir(song_id)
    stems_dir(song_id).mkdir(parents=True, exist_ok=True)
    voc_out = _stem_output_path(song_id, "vocals", semitones, engine)
    r2_out_key = f"library/{song_id}/stems/{voc_out.name}"
    if voc_out.exists():
        return voc_out
    if cloud_storage.is_r2_enabled() and cloud_storage.exists(r2_out_key):
        cloud_storage.ensure_local(r2_out_key, voc_out)
        return voc_out

    lock = _get_pitch_lock(song_id, "vocals", engine, semitones)
    with lock:
        if voc_out.exists():
            return voc_out
        vocals_raw = sdir / "vocals_raw.flac"
        if cloud_storage.is_r2_enabled():
            cloud_storage.ensure_local(f"library/{song_id}/vocals_raw.flac", vocals_raw)
        if not vocals_raw.exists():
            raise FileNotFoundError("분리된 원본 보컬 파일이 없습니다.")

        if semitones == 0:
            _encode_m4a(vocals_raw, voc_out)
        else:
            _shift_vocals_to_m4a(vocals_raw, voc_out, semitones)

        if cloud_storage.is_r2_enabled():
            cloud_storage.put_file(r2_out_key, voc_out, "audio/mp4")

        return voc_out


def ensure_pitched_stems(
    song_id: str,
    semitones: int,
    engine: str = DEFAULT_PITCH_ENGINE,
    include_vocals: bool = True,
) -> tuple[Path, Optional[Path]]:
    """Generate MR (and optionally Vocals in parallel if requested or already cached)."""
    if engine not in {"signalsmith", "rubberband"}:
        engine = DEFAULT_PITCH_ENGINE

    need_vocals = include_vocals or semitones == 0 or is_vocals_cached(song_id, semitones, engine)
    if not need_vocals:
        mr_out = ensure_pitched_mr(song_id, semitones, engine)
        return mr_out, None

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f_mr = pool.submit(ensure_pitched_mr, song_id, semitones, engine)
        f_voc = pool.submit(ensure_pitched_vocals, song_id, semitones, engine)
        return f_mr.result(), f_voc.result()
