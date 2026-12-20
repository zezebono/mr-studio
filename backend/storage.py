import json
import shutil
import threading
import time
from pathlib import Path
from typing import Optional

from . import cloud_storage
from .config import LIBRARY_DIR
from .models import SongMeta

_storage_lock = threading.RLock()
_r2_index_cache: Optional[dict[str, dict]] = None
_r2_index_ts: float = 0.0
_R2_INDEX_KEY = "library/index.json"


def song_dir(song_id: str) -> Path:
    return LIBRARY_DIR / song_id


def meta_path(song_id: str) -> Path:
    return song_dir(song_id) / "meta.json"


def stems_dir(song_id: str) -> Path:
    return song_dir(song_id) / "stems"


def _load_r2_index(force: bool = False) -> dict[str, dict]:
    global _r2_index_cache, _r2_index_ts
    with _storage_lock:
        if not force and _r2_index_cache is not None and (time.time() - _r2_index_ts) < 3.0:
            return _r2_index_cache
        data = cloud_storage.get_json(_R2_INDEX_KEY)
        if isinstance(data, dict) and isinstance(data.get("songs"), dict):
            idx = data["songs"]
        else:
            # First-time bootstrap: discover any meta.json objects in R2
            idx = {}
            for key in cloud_storage.list_keys("library/"):
                if key.endswith("/meta.json"):
                    meta = cloud_storage.get_json(key)
                    if isinstance(meta, dict) and meta.get("id"):
                        idx[meta["id"]] = meta
            if idx:
                cloud_storage.put_json(_R2_INDEX_KEY, {"songs": idx})
        _r2_index_cache = idx
        _r2_index_ts = time.time()
        return idx


def _save_r2_index(idx: dict[str, dict]) -> None:
    global _r2_index_cache, _r2_index_ts
    with _storage_lock:
        cloud_storage.put_json(_R2_INDEX_KEY, {"songs": idx})
        _r2_index_cache = idx
        _r2_index_ts = time.time()


def invalidate_r2_cache() -> None:
    global _r2_index_ts
    with _storage_lock:
        _r2_index_ts = 0.0


def save_song(song: SongMeta) -> SongMeta:
    with _storage_lock:
        sdir = song_dir(song.id)
        sdir.mkdir(parents=True, exist_ok=True)
        stems_dir(song.id).mkdir(parents=True, exist_ok=True)
        tmp = meta_path(song.id).with_suffix(".json.tmp")
        tmp.write_text(song.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(meta_path(song.id))

        if cloud_storage.is_r2_enabled():
            song_dict = song.model_dump()
            cloud_storage.put_json(f"library/{song.id}/meta.json", song_dict)
            idx = dict(_load_r2_index(force=False))
            idx[song.id] = song_dict
            _save_r2_index(idx)
        return song


def get_song(song_id: str) -> Optional[SongMeta]:
    with _storage_lock:
        if cloud_storage.is_r2_enabled():
            data = cloud_storage.get_json(f"library/{song_id}/meta.json")
            if isinstance(data, dict):
                try:
                    return SongMeta(**data)
                except Exception:
                    pass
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
        if cloud_storage.is_r2_enabled():
            idx = _load_r2_index(force=False)
            for data in idx.values():
                try:
                    songs.append(SongMeta(**data))
                except Exception:
                    continue
            songs.sort(key=lambda s: s.created_at, reverse=True)
            return songs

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
        existed = False
        sdir = song_dir(song_id)
        if sdir.exists():
            shutil.rmtree(sdir, ignore_errors=True)
            existed = True
        if cloud_storage.is_r2_enabled():
            removed = cloud_storage.delete_prefix(f"library/{song_id}/")
            idx = dict(_load_r2_index(force=True))
            if song_id in idx:
                del idx[song_id]
                _save_r2_index(idx)
                existed = True
            if removed > 0:
                existed = True
        return existed
