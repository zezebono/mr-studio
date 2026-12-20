import json
import shutil
import threading
from pathlib import Path
from typing import Optional

from .config import LIBRARY_DIR
from .models import SongMeta

_storage_lock = threading.RLock()


def song_dir(song_id: str) -> Path:
    return LIBRARY_DIR / song_id


def meta_path(song_id: str) -> Path:
    return song_dir(song_id) / "meta.json"


def stems_dir(song_id: str) -> Path:
    return song_dir(song_id) / "stems"


def save_song(song: SongMeta) -> SongMeta:
    with _storage_lock:
        sdir = song_dir(song.id)
        sdir.mkdir(parents=True, exist_ok=True)
        stems_dir(song.id).mkdir(parents=True, exist_ok=True)
        tmp = meta_path(song.id).with_suffix(".json.tmp")
        tmp.write_text(song.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(meta_path(song.id))
        return song


def get_song(song_id: str) -> Optional[SongMeta]:
    with _storage_lock:
        mp = meta_path(song_id)
        if not mp.exists():
            return None
        try:
            data = json.loads(mp.read_text(encoding="utf-8"))
            return SongMeta(**data)
        except Exception:
            return None


def update_song(song_id: str, **fields) -> Optional[SongMeta]:
    with _storage_lock:
        song = get_song(song_id)
        if not song:
            return None
        updated = song.model_copy(update=fields)
        return save_song(updated)


def list_songs() -> list[SongMeta]:
    with _storage_lock:
        songs: list[SongMeta] = []
        if not LIBRARY_DIR.exists():
            return songs
        for entry in LIBRARY_DIR.iterdir():
            if not entry.is_dir():
                continue
            mp = entry / "meta.json"
            if not mp.exists():
                continue
            try:
                data = json.loads(mp.read_text(encoding="utf-8"))
                songs.append(SongMeta(**data))
            except Exception:
                continue
        songs.sort(key=lambda s: s.created_at, reverse=True)
        return songs


def delete_song(song_id: str) -> bool:
    with _storage_lock:
        sdir = song_dir(song_id)
        if not sdir.exists():
            return False
        shutil.rmtree(sdir, ignore_errors=True)
        return True
