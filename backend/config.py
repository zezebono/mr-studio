import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("MR_STUDIO_DATA_DIR", str(BASE_DIR / "data")))
LIBRARY_DIR = DATA_DIR / "library"
MODELS_DIR = Path(os.environ.get("MR_STUDIO_MODELS_DIR", str(DATA_DIR / "models")))
FRONTEND_DIR = BASE_DIR / "frontend"

# Ensure directories exist
LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
MODELS_DIR.mkdir(parents=True, exist_ok=True)

# Default AI separation models (ALL models now preserve original drums on pitch shift by default!)
DEFAULT_MODEL = "htdemucs.yaml"
AVAILABLE_MODELS = {
    "htdemucs": {
        "filename": "htdemucs.yaml",
        "label": "Demucs v4 · 초고속 + 드럼보존 (~45초 · 추천)",
        "four_stem": True,
    },
    "mdx_hq": {
        "filename": "UVR-MDX-NET-Inst_HQ_3.onnx",
        "label": "UVR-MDX HQ + 드럼보존 (~2.5분 · 고음질 균형)",
        "four_stem": True,
    },
    "bs_roformer": {
        "filename": "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        "label": "BS-RoFormer + 드럼보존 (~5분 · 최고 보컬제거)",
        "four_stem": True,
    },
}

DEFAULT_PITCH_ENGINE = "signalsmith"
AVAILABLE_PITCH_ENGINES = {
    "signalsmith": "Signalsmith Stretch (맑은 음색 · 초고속 · 추천)",
    "rubberband": "Rubber Band R2 Clean (포먼트 제거 · 고속)",
}

MIN_PITCH = -8
MAX_PITCH = 8

ALLOWED_AUDIO_EXTENSIONS = {
    ".mp3",
    ".wav",
    ".flac",
    ".m4a",
    ".aac",
    ".ogg",
    ".opus",
    ".webm",
    ".mp4",
}
