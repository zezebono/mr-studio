from typing import Literal, Optional
from pydantic import BaseModel, Field


SongStatus = Literal[
    "queued",
    "downloading",
    "separating",
    "encoding",
    "ready",
    "error",
]


class SongMeta(BaseModel):
    id: str
    title: str
    artist: str = "Unknown Artist"
    duration: float = 0.0
    source_type: Literal["upload", "url"] = "upload"
    source_url: Optional[str] = None
    model_key: str = "htdemucs"
    status: SongStatus = "queued"
    progress: int = 0
    status_message: str = "대기 중..."
    error_message: Optional[str] = None
    has_cover: bool = False
    has_drum_stem: bool = False
    saved_pitch: int = 0
    pitch_engine: Literal["signalsmith", "rubberband"] = "signalsmith"
    vocal_volume: float = 0.0
    mr_volume: float = 1.0
    lyrics_offset: float = 0.0
    has_lyrics: bool = False
    lyrics_synced: bool = False
    recognized_title: Optional[str] = None
    recognized_artist: Optional[str] = None
    recognized_album: Optional[str] = None
    owner_id: Optional[str] = None
    owner_name: Optional[str] = None
    cached_pitches: list[int] = Field(default_factory=list)
    created_at: str


class LyricWord(BaseModel):
    time: float
    end: Optional[float] = None
    text: str


class LyricLine(BaseModel):
    time: Optional[float] = None
    end: Optional[float] = None
    text: str
    reading: Optional[str] = None
    kana: Optional[str] = None
    words: Optional[list[LyricWord]] = None


class LyricsPayload(BaseModel):
    synced: bool = False
    word_synced: bool = False
    language: str = "unknown"
    source: str = "none"
    fingerprint_matched: bool = False
    recognized_title: Optional[str] = None
    recognized_artist: Optional[str] = None
    matched_title: Optional[str] = None
    matched_artist: Optional[str] = None
    offset: float = 0.0
    raw_lrc: str = ""
    lines: list[LyricLine] = Field(default_factory=list)


class LyricsSaveRequest(BaseModel):
    raw_text: str
    matched_title: Optional[str] = None
    matched_artist: Optional[str] = None
    source: str = "manual"


class LyricsOffsetUpdate(BaseModel):
    offset: float = Field(..., ge=-60.0, le=60.0)


class UrlImportRequest(BaseModel):
    url: str = Field(..., min_length=5)
    model_key: str = "htdemucs"


class PitchRequest(BaseModel):
    semitones: int = Field(..., ge=-8, le=8)
    engine: Literal["signalsmith", "rubberband"] = "signalsmith"
    include_vocals: bool = False


class SongSettingsUpdate(BaseModel):
    saved_pitch: Optional[int] = Field(default=None, ge=-8, le=8)
    pitch_engine: Optional[Literal["signalsmith", "rubberband"]] = None
    vocal_volume: Optional[float] = Field(default=None, ge=0.0, le=1.5)
    mr_volume: Optional[float] = Field(default=None, ge=0.0, le=1.5)
    lyrics_offset: Optional[float] = Field(default=None, ge=-60.0, le=60.0)
    title: Optional[str] = None
    artist: Optional[str] = None
