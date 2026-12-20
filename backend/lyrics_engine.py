import asyncio
import difflib
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unicodedata
import warnings
from pathlib import Path
from typing import Optional

import numpy as np
import requests
import soundfile as sf
import soxr

from . import cloud_storage
from .config import MODELS_DIR
from .lyrics_providers import (
    get_lrclib_exact,
    search_all_providers,
    search_lrclib,
    search_web_lyrics_fallback,
)
from .models import LyricLine, LyricWord, LyricsPayload
from .storage import song_dir, update_song

logger = logging.getLogger("ai-karaoke.lyrics")

EXTRA_PATH = "/opt/homebrew/bin:/usr/local/bin"
if EXTRA_PATH not in os.environ.get("PATH", ""):
    os.environ["PATH"] = f"{EXTRA_PATH}:{os.environ.get('PATH', '')}"

LRCLIB_BASE = "https://lrclib.net/api"
HTTP_HEADERS = {
    "User-Agent": "MRStudioKaraoke/0.1 (https://localhost)",
    "Accept": "application/json",
}

SHAZAM_LOCALES: list[tuple[str, str]] = [
    ("ko-KR", "KR"),
    ("en-US", "US"),
    ("ja-JP", "JP"),
    ("zh-CN", "CN"),
    ("zh-TW", "TW"),
]

# Script character detectors
HANGUL_RE = re.compile(r"[가-힣]")
KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff\u31f0-\u31ff]")
HANZI_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
LATIN_RE = re.compile(r"[A-Za-z]")

# Noisy tags commonly found in Korean, English, Japanese, and Chinese YouTube titles
NOISE_BRACKET_RE = re.compile(
    r"[\[\(【（]\s*(?:official\s*(?:music\s*)?video|official\s*audio|official\s*mv|mv|m/v|"
    r"lyrics?|가사|가사\s*포함|live|라이브|audio|hd|4k|hq|ver\.?|version|full\s*ver\.?|"
    r"color\s*coded|eng/rom/han|han/rom/eng|feat\.?[^\]\)】）]*|ft\.?[^\]\)】）]*|"
    r"prod\.?[^\]\)】）]*|teaser|clip|visualizer|performance|special\s*clip|"
    r"公式\s*(?:mv|動画|music\s*video)?|歌詞(?:付き?)?|和訳|フル|カバー|歌ってみた|ライブ|"
    r"官方\s*(?:mv|完整版|高清版|正式版|音檔|音频)?|完整版|動態歌詞|动态歌词|中文字幕|"
    r"純享版|纯享版|高音質|高音质|高清|現場|现场|主題歌|主题曲|插曲|片尾曲|片頭曲)\s*[\]\)】）]",
    re.IGNORECASE,
)
NOISE_WORDS_RE = re.compile(
    r"(?:\b(?:official\s+music\s+video|official\s+video|official\s+audio|m/v|mv|lyrics?)\b|"
    r"公式MV|官方MV|官方完整版|動態歌詞|动态歌词|中文字幕|歌詞付き|歌詞付)",
    re.IGNORECASE,
)
CJK_QUOTED_TITLE_RE = re.compile(r"[「『《]([^」』》]{1,80})[」』》]")
LRC_TIMESTAMP_RE = re.compile(r"\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]")
ENHANCED_WORD_TS_RE = re.compile(r"<(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?>")
LRC_CREDIT_LINE_RE = re.compile(
    r"^(?:(?:歌手|歌名|韩语译文|韓語譯文|中文译文|中文譯文|日文译文|英文译文|译文|譯文|翻译|翻譯|"
    r"歌词制作者?|歌詞製作者?|歌词格式|歌詞格式|词|詞|曲|編曲|编曲|作詞|作词|作曲|制作人|製作人|"
    r"制作|製作|混音|母带|母帶|录音|錄音|监制|監製|出品|发行|發行|统筹|統籌|lrc|qq)\s*[:：]|"
    r"\d+\s*contributors|\[(?:verse|chorus|pre-chorus|bridge|outro|intro|hook|instrumental)[^\]]*\]$)",
    re.IGNORECASE,
)
COVER_HINT_RE = re.compile(r"(?:原唱|翻唱|cover|karaoke|instrumental|伴奏|dj版|remix)", re.IGNORECASE)

# Lazily initialized converters
_opencc_t2s = None
_opencc_s2t = None
_kakasi = None
_whisper_lock = threading.Lock()
_whisper_model = None


def _get_opencc():
    global _opencc_t2s, _opencc_s2t
    if _opencc_t2s is None:
        try:
            from opencc import OpenCC

            _opencc_t2s = OpenCC("t2s")
            _opencc_s2t = OpenCC("s2t")
        except Exception:
            _opencc_t2s = False
            _opencc_s2t = False
    return (_opencc_t2s or None), (_opencc_s2t or None)


def _to_simplified(s: str) -> str:
    t2s, _ = _get_opencc()
    return t2s.convert(s) if t2s else s


def _to_traditional(s: str) -> str:
    _, s2t = _get_opencc()
    return s2t.convert(s) if s2t else s


def _get_kakasi():
    global _kakasi
    if _kakasi is None:
        try:
            import pykakasi

            _kakasi = pykakasi.kakasi()
        except Exception:
            _kakasi = False
    return _kakasi or None


def lyrics_path(song_id: str) -> Path:
    return song_dir(song_id) / "lyrics.json"


# ---------------- Language Detection & Pronunciation Guide ----------------

def detect_lyrics_language(lines: list[LyricLine]) -> str:
    joined = "\n".join(ln.text for ln in lines if ln.text and ln.text != "♪")
    if not joined:
        return "unknown"
    kana = len(KANA_RE.findall(joined))
    hangul = len(HANGUL_RE.findall(joined))
    hanzi = len(HANZI_RE.findall(joined))
    latin = len(LATIN_RE.findall(joined))

    if kana >= 3:
        return "ja"
    if hangul >= 3:
        return "ko"
    if hanzi >= 3:
        return "zh"
    if latin >= 8:
        return "en"
    return "unknown"


def _japanese_reading(text: str) -> tuple[Optional[str], Optional[str]]:
    if not (KANA_RE.search(text) or HANZI_RE.search(text)):
        return None, None
    kks = _get_kakasi()
    if not kks:
        return None, None
    try:
        tokens = kks.convert(text)
        romaji_parts: list[str] = []
        kana_parts: list[str] = []
        for tk in tokens:
            hep = (tk.get("hepburn") or "").strip()
            hira = (tk.get("hira") or "").strip()
            if hep:
                romaji_parts.append(hep)
            if hira:
                kana_parts.append(hira)
        romaji = re.sub(r"\s+", " ", " ".join(romaji_parts)).strip()
        kana = re.sub(r"\s+", " ", " ".join(kana_parts)).strip()
        # Clean spacing before punctuation
        romaji = re.sub(r"\s+([,\.\!\?\u3001\u3002])", r"\1", romaji)
        return (romaji or None), (kana or None)
    except Exception:
        return None, None


def _chinese_pinyin(text: str) -> Optional[str]:
    if not HANZI_RE.search(text):
        return None
    try:
        from pypinyin import Style, lazy_pinyin

        syllables = lazy_pinyin(text, style=Style.TONE, errors="default")
        # Join cleanly while avoiding awkward spaces around punctuation
        out = " ".join(s.strip() for s in syllables if s.strip())
        out = re.sub(r"\s+([,\.\!\?\uff0c\u3002\uff01\uff1f\u3001])", r"\1", out)
        return out.strip() or None
    except Exception:
        return None


def enrich_lyrics_readings(lines: list[LyricLine], language: Optional[str] = None) -> tuple[str, list[LyricLine]]:
    lang = language or detect_lyrics_language(lines)
    if lang not in {"ja", "zh"}:
        return lang, lines

    enriched: list[LyricLine] = []
    for ln in lines:
        if not ln.text or ln.text == "♪":
            enriched.append(ln)
            continue
        if lang == "ja":
            romaji, kana = _japanese_reading(ln.text)
            enriched.append(ln.model_copy(update={"reading": romaji, "kana": kana}))
        else:
            py = _chinese_pinyin(ln.text)
            enriched.append(ln.model_copy(update={"reading": py, "kana": None}))
    return lang, enriched


# ---------------- LRC Parsing & Text Normalization ----------------

def _parse_ts_groups(mins_s: str, secs_s: str, frac_s: Optional[str]) -> float:
    mins = int(mins_s)
    secs = int(secs_s)
    frac_str = frac_s or "0"
    if len(frac_str) == 2:
        frac = int(frac_str) / 100.0
    elif len(frac_str) == 3:
        frac = int(frac_str) / 1000.0
    else:
        frac = int(frac_str) / (10 ** len(frac_str))
    return round(mins * 60.0 + secs + frac, 3)


def _extract_enhanced_words(
    raw_line_body: str, line_start: float
) -> tuple[str, Optional[float], Optional[list[LyricWord]]]:
    """Parse Enhanced LRC inline `<mm:ss.xxx>` tags including explicit end-pause markers."""
    matches = list(ENHANCED_WORD_TS_RE.finditer(raw_line_body))
    if not matches:
        return raw_line_body.strip(), None, None

    words: list[LyricWord] = []
    prefix = raw_line_body[: matches[0].start()]
    if prefix.strip():
        t0 = _parse_ts_groups(matches[0].group(1), matches[0].group(2), matches[0].group(3))
        words.append(LyricWord(time=line_start, end=max(line_start + 0.05, t0), text=prefix))

    line_end: Optional[float] = None
    for i, m in enumerate(matches):
        w_time = _parse_ts_groups(m.group(1), m.group(2), m.group(3))
        seg_start = m.end()
        seg_end = matches[i + 1].start() if i + 1 < len(matches) else len(raw_line_body)
        seg_text = raw_line_body[seg_start:seg_end]

        if not seg_text:
            # Explicit end timestamp marker for the previous word (preserves mid-line pauses!)
            if words and words[-1].end is None:
                words[-1].end = max(words[-1].time + 0.04, w_time)
            line_end = max(line_end or 0.0, w_time)
            continue

        # Close previous word if it didn't have an explicit end marker
        if words and words[-1].end is None:
            words[-1].end = max(words[-1].time + 0.04, w_time)

        words.append(LyricWord(time=w_time, end=None, text=seg_text))

    # Ensure last word has a sensible end if no trailing end marker was present
    if words and words[-1].end is None:
        words[-1].end = round(words[-1].time + 0.45, 3)
    if words:
        line_end = max(line_end or 0.0, words[-1].end or words[-1].time)

    clean_text = ENHANCED_WORD_TS_RE.sub("", raw_line_body).strip()
    return clean_text, line_end, (words if len(words) >= 2 else None)


def _is_foreign_translation_junk(text: str, primary_lang: str) -> bool:
    """Detect stray Chinese translation/subtitle lines injected into Korean/English songs by CN DBs."""
    if primary_lang == "ko":
        if HANZI_RE.search(text) and not HANGUL_RE.search(text) and not KANA_RE.search(text):
            return True
    elif primary_lang == "en":
        if HANZI_RE.search(text) and not LATIN_RE.search(text):
            return True
    return False


def _strip_junk_lines(lines: list[LyricLine], primary_lang: str) -> list[LyricLine]:
    cleaned: list[LyricLine] = []
    for ln in lines:
        txt = (ln.text or "").strip()
        if not txt:
            continue
        if LRC_CREDIT_LINE_RE.match(txt):
            continue
        if _is_foreign_translation_junk(txt, primary_lang):
            continue
        cleaned.append(ln)
    return cleaned


def parse_lrc_or_plain(raw_text: str) -> tuple[bool, bool, str, list[LyricLine]]:
    """Parse LRC/Enhanced-LRC lyrics, strip metadata/translation junk, and attach readings."""
    raw_text = (raw_text or "").replace("\r\n", "\n").strip()
    if not raw_text:
        return False, False, "unknown", []

    synced_lines: list[LyricLine] = []
    for raw_line in raw_text.splitlines():
        matches = list(LRC_TIMESTAMP_RE.finditer(raw_line))
        if not matches:
            continue
        raw_body = LRC_TIMESTAMP_RE.sub("", raw_line).strip()
        plain_body = ENHANCED_WORD_TS_RE.sub("", raw_body).strip()
        if plain_body and LRC_CREDIT_LINE_RE.match(plain_body):
            continue
        for m in matches:
            ts = _parse_ts_groups(m.group(1), m.group(2), m.group(3))
            clean_text, line_end, words = _extract_enhanced_words(raw_body, ts)
            synced_lines.append(
                LyricLine(time=ts, end=line_end, text=clean_text or "♪", words=words)
            )

    if synced_lines:
        synced_lines.sort(key=lambda ln: ln.time if ln.time is not None else 0.0)
        lang = detect_lyrics_language(synced_lines)
        synced_lines = _strip_junk_lines(synced_lines, lang)
        word_synced = sum(1 for ln in synced_lines if ln.words) >= 3
        lang, enriched = enrich_lyrics_readings(synced_lines, language=lang)
        return True, word_synced, lang, enriched

    plain_lines = [
        LyricLine(time=None, text=line.strip())
        for line in raw_text.splitlines()
        if line.strip() and not LRC_CREDIT_LINE_RE.match(line.strip())
    ]
    lang = detect_lyrics_language(plain_lines)
    plain_lines = _strip_junk_lines(plain_lines, lang)
    lang, enriched = enrich_lyrics_readings(plain_lines, language=lang)
    return False, False, lang, enriched


def _norm_compare(s: str) -> str:
    """Normalize track/artist string across Latin, Korean, Japanese, and Simplified/Traditional Chinese."""
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = _to_simplified(s)
    s = re.sub(r"[\(\[（【][^)\]）】]*[\)\]）】]", " ", s)
    s = re.sub(r"[^\w가-힣\u3040-\u309f\u30a0-\u30ff\u3400-\u4dbf\u4e00-\u9fff]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _text_similarity(a: str, b: str) -> float:
    na, nb = _norm_compare(a), _norm_compare(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        shorter = min(len(na), len(nb))
        longer = max(len(na), len(nb))
        return max(0.78, shorter / longer)
    seq_ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    ta, tb = set(na.split()), set(nb.split())
    overlap = len(ta & tb) / max(1, min(len(ta), len(tb)))
    return max(seq_ratio, overlap * 0.85)


def _clean_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    s = NOISE_BRACKET_RE.sub(" ", s)
    s = NOISE_WORDS_RE.sub(" ", s)
    s = s.replace(" - Topic", "").replace("- Topic", "")
    s = re.sub(r"[\"“”'‘’|｜•·]", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -–—_/")
    return s


def _split_artist_title(raw_title: str, raw_artist: str) -> list[tuple[str, str]]:
    cleaned_title = _clean_text(raw_title)
    cleaned_artist = _clean_text(raw_artist)
    if cleaned_artist.lower() in {"unknown artist", "local audio", "url import", "various artists"}:
        cleaned_artist = ""

    pairs: list[tuple[str, str]] = []

    # Handle Japanese/Chinese quoted title patterns: YOASOBI「夜に駆ける」 / 周杰倫《晴天》
    q_match = CJK_QUOTED_TITLE_RE.search(cleaned_title)
    if q_match:
        quoted_track = q_match.group(1).strip()
        outside = CJK_QUOTED_TITLE_RE.sub(" ", cleaned_title).strip(" -–—_/")
        outside = re.sub(r"\s+", " ", outside)
        if quoted_track:
            pairs.append((quoted_track, outside or cleaned_artist))
            if cleaned_artist and cleaned_artist != outside:
                pairs.append((quoted_track, cleaned_artist))

    # Handle Chinese 【Title】 pattern if not already stripped as noise
    cn_bracket = re.search(r"【([^】]{1,80})】", raw_title or "")
    if cn_bracket:
        in_b = _clean_text(cn_bracket.group(1))
        out_b = _clean_text((raw_title or "").replace(cn_bracket.group(0), " "))
        if in_b:
            pairs.append((in_b, out_b or cleaned_artist))

    for sep in (" - ", " – ", " — ", " _ ", " / "):
        if sep in cleaned_title:
            left, right = [p.strip() for p in cleaned_title.split(sep, 1)]
            if left and right:
                pairs.append((right, left))
                pairs.append((left, right))
            break

    if cleaned_title:
        pairs.append((cleaned_title, cleaned_artist))

    no_parens_title = re.sub(r"[\(\[（【][^)\]）】]*[\)\]）】]", " ", cleaned_title)
    no_parens_title = re.sub(r"\s+", " ", no_parens_title).strip(" -–—_")
    no_parens_artist = re.sub(r"[\(\[（【][^)\]）】]*[\)\]）】]", " ", cleaned_artist)
    no_parens_artist = re.sub(r"\s+", " ", no_parens_artist).strip(" -–—_")

    for sep in (" - ", " – ", " — ", " _ ", " / "):
        if sep in no_parens_title:
            left, right = [p.strip() for p in no_parens_title.split(sep, 1)]
            if left and right:
                pairs.append((right, left))
            break

    if no_parens_title and no_parens_title != cleaned_title:
        pairs.append((no_parens_title, no_parens_artist or cleaned_artist))

    return _expand_cjk_variants(pairs)


def _expand_cjk_variants(pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Deduplicate (title, artist) pairs and add Simplified/Traditional variants for Chinese."""
    seen: set[tuple[str, str]] = set()
    unique: list[tuple[str, str]] = []

    def add(t: str, a: str):
        t = (t or "").strip()
        a = (a or "").strip()
        if not t:
            return
        key = (t.lower(), a.lower())
        if key not in seen:
            seen.add(key)
            unique.append((t, a))

    for t, a in pairs:
        add(t, a)
        # If Hanzi present without Kana/Hangul, add Simplified & Traditional forms
        combined = f"{t} {a}"
        if HANZI_RE.search(combined) and not KANA_RE.search(combined) and not HANGUL_RE.search(combined):
            add(_to_simplified(t), _to_simplified(a))
            add(_to_traditional(t), _to_traditional(a))

    return unique


# ---------------- Multi-Locale Audio Fingerprinting (Shazam) ----------------

def _find_audio_for_fingerprint(song_id: str) -> Optional[Path]:
    sdir = song_dir(song_id)
    if not sdir.exists():
        return None
    for cand in sorted(sdir.glob("original.*")):
        if cand.is_file():
            return cand
    for name in ("vocals_raw.flac", "mr_raw.flac"):
        p = sdir / name
        if p.exists():
            return p
    return None


def _extract_clip(src: Path, dst: Path, start_sec: float, clip_dur: float = 15.0) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    cmd = [
        ffmpeg,
        "-y",
        "-v",
        "error",
        "-ss",
        f"{max(0.0, start_sec):.2f}",
        "-t",
        f"{clip_dur:.2f}",
        "-i",
        str(src),
        "-ac",
        "1",
        "-ar",
        "44100",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "128k",
        str(dst),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    return res.returncode == 0 and dst.exists() and dst.stat().st_size > 2000


def _parse_shazam_response(resp: dict) -> Optional[dict]:
    track = resp.get("track") if isinstance(resp, dict) else None
    if not track:
        return None

    title = (track.get("title") or "").strip()
    artist = (track.get("subtitle") or "").strip()
    if not title:
        return None

    album = ""
    shazam_lyrics = ""
    for sec in track.get("sections", []):
        if sec.get("type") == "SONG":
            for md in sec.get("metadata", []):
                if (md.get("title") or "").lower() in {"album", "앨범", "アルバム", "专辑", "專輯"}:
                    album = (md.get("text") or "").strip()
        elif sec.get("type") == "LYRICS":
            text_lines = sec.get("text")
            if isinstance(text_lines, list) and text_lines:
                shazam_lyrics = "\n".join(str(x) for x in text_lines).strip()

    return {
        "title": title,
        "artist": artist,
        "album": album,
        "shazam_lyrics": shazam_lyrics,
    }


async def _shazam_recognize_one(
    clip: Path,
    language: str,
    country: str,
    http_client,
) -> Optional[dict]:
    from shazamio import Shazam

    shazam = Shazam(language=language, endpoint_country=country, http_client=http_client)
    try:
        resp = await asyncio.wait_for(shazam.recognize(str(clip)), timeout=6.0)
        return _parse_shazam_response(resp)
    except Exception as exc:
        logger.debug("Shazam recognize (%s) failed/timed out: %s", language, exc)
        return None


def _pick_native_primary(by_locale: dict[str, dict]) -> tuple[str, dict]:
    """Select the most authentic native-script locale from Shazam results."""
    for loc in ("ja-JP", "ko-KR", "zh-CN", "zh-TW", "en-US"):
        item = by_locale.get(loc)
        if not item:
            continue
        lyr = item.get("shazam_lyrics") or ""
        if lyr:
            if KANA_RE.search(lyr) and "ja-JP" in by_locale:
                return "ja-JP", by_locale["ja-JP"]
            if HANGUL_RE.search(lyr) and "ko-KR" in by_locale:
                return "ko-KR", by_locale["ko-KR"]
            if HANZI_RE.search(lyr) and not KANA_RE.search(lyr) and not HANGUL_RE.search(lyr):
                if "zh-CN" in by_locale:
                    return "zh-CN", by_locale["zh-CN"]
                if "zh-TW" in by_locale:
                    return "zh-TW", by_locale["zh-TW"]

    ja = by_locale.get("ja-JP")
    if ja and KANA_RE.search(f"{ja['title']} {ja['artist']}"):
        return "ja-JP", ja
    ko = by_locale.get("ko-KR")
    if ko and HANGUL_RE.search(f"{ko['title']} {ko['artist']}"):
        return "ko-KR", ko
    for loc in ("zh-CN", "zh-TW"):
        zh = by_locale.get(loc)
        if zh and HANZI_RE.search(f"{zh['title']} {zh['artist']}"):
            return loc, zh
    for loc in ("ko-KR", "en-US", "ja-JP", "zh-CN", "zh-TW"):
        if loc in by_locale:
            return loc, by_locale[loc]
    return next(iter(by_locale.items()))


def _guess_initial_locale(title_hint: str, artist_hint: str) -> tuple[str, str]:
    hint = f"{title_hint} {artist_hint}"
    if KANA_RE.search(hint):
        return ("ja-JP", "JP")
    if HANGUL_RE.search(hint):
        return ("ko-KR", "KR")
    if HANZI_RE.search(hint):
        return ("zh-CN", "CN")
    return ("en-US", "US")


def _choose_companion_locale(primary_loc: str, primary_res: dict) -> Optional[tuple[str, str]]:
    """Choose at most 1 companion locale to get both native & international names without 429 bursts."""
    text_blob = f"{primary_res.get('title', '')} {primary_res.get('artist', '')} {primary_res.get('shazam_lyrics', '')}"
    if primary_loc == "en-US":
        if KANA_RE.search(text_blob):
            return ("ja-JP", "JP")
        if HANGUL_RE.search(text_blob):
            return ("ko-KR", "KR")
        if HANZI_RE.search(text_blob):
            return ("zh-CN", "CN")
        return None
    # For ko-KR / ja-JP / zh-CN, fetch en-US once for English/Romanized LRCLIB matching
    return ("en-US", "US")


def fingerprint_song(
    song_id: str,
    duration: float = 0.0,
    title_hint: str = "",
    artist_hint: str = "",
) -> Optional[dict]:
    """Identify the exact recording via fast, rate-limit-safe Shazam fingerprinting (1–2 calls, ~2s)."""
    audio_path = _find_audio_for_fingerprint(song_id)
    if not audio_path:
        return None

    if duration > 45:
        starts = [min(duration * 0.35, duration - 18), min(duration * 0.60, duration - 18)]
    elif duration > 18:
        starts = [max(0.0, duration * 0.25)]
    else:
        starts = [0.0]

    with tempfile.TemporaryDirectory() as td:
        clips: list[Path] = []
        for idx, st in enumerate(starts):
            clip = Path(td) / f"probe_{idx}.mp3"
            if _extract_clip(audio_path, clip, st, clip_dur=15.0):
                clips.append(clip)

        if not clips:
            return None

        primary_pair = _guess_initial_locale(title_hint, artist_hint)

        async def _run() -> dict[str, dict]:
            from aiohttp_retry import ExponentialRetry
            from shazamio.client import HTTPClient

            retry_opts = ExponentialRetry(attempts=2, start_timeout=0.5, max_timeout=1.5)
            async with HTTPClient(retry_options=retry_opts) as http_client:
                by_locale: dict[str, dict] = {}
                matched_clip: Optional[Path] = None

                # Step 1: Single primary-locale request (no burst -> no 429!)
                for clip in clips:
                    res = await _shazam_recognize_one(clip, primary_pair[0], primary_pair[1], http_client)
                    if res:
                        by_locale[primary_pair[0]] = res
                        matched_clip = clip
                        break

                if not by_locale or not matched_clip:
                    return {}

                # Step 2: At most 1 companion locale with brief polite spacing
                comp = _choose_companion_locale(primary_pair[0], by_locale[primary_pair[0]])
                if comp and comp[0] not in by_locale:
                    await asyncio.sleep(0.25)
                    comp_res = await _shazam_recognize_one(matched_clip, comp[0], comp[1], http_client)
                    if comp_res:
                        by_locale[comp[0]] = comp_res

                return by_locale

        try:
            by_locale = asyncio.run(_run())
        except RuntimeError:
            loop = asyncio.new_event_loop()
            try:
                by_locale = loop.run_until_complete(_run())
            finally:
                loop.close()

        if not by_locale:
            return None

        primary_loc, primary = _pick_native_primary(by_locale)

        raw_pairs: list[tuple[str, str]] = [(primary["title"], primary["artist"])]
        for loc in ("ja-JP", "zh-CN", "zh-TW", "ko-KR", "en-US"):
            item = by_locale.get(loc)
            if item:
                raw_pairs.append((item["title"], item["artist"]))
        variants = _expand_cjk_variants(raw_pairs)

        shazam_lyrics = primary.get("shazam_lyrics") or ""
        if not shazam_lyrics:
            for loc in ("ja-JP", "zh-CN", "zh-TW", "ko-KR", "en-US"):
                item = by_locale.get(loc)
                if item and item.get("shazam_lyrics"):
                    shazam_lyrics = item["shazam_lyrics"]
                    break

        album = primary.get("album") or ""
        if not album:
            for item in by_locale.values():
                if item.get("album"):
                    album = item["album"]
                    break

        result = {
            "primary_locale": primary_loc,
            "title": primary["title"],
            "artist": primary["artist"],
            "album": album,
            "shazam_lyrics": shazam_lyrics,
            "variants": variants,
        }
        logger.info(
            "Audio fingerprint matched song %s [%s] -> %s - %s (variants=%d)",
            song_id,
            primary_loc,
            result["artist"],
            result["title"],
            len(variants),
        )
        return result


# ---------------- Federated Multi-Region Lookup & Strict Scoring ----------------

def _score_candidate(
    cand: dict,
    ref_variants: list[tuple[str, str]],
    target_duration: float,
    strict_artist: bool,
) -> tuple[float, float, float]:
    """Score candidate by title similarity, artist similarity, synced status, cover check, and duration."""
    best_title_sim = 0.0
    best_artist_sim = 0.0
    query_mentions_cover = any(COVER_HINT_RE.search(f"{t} {a}") for t, a in ref_variants)

    for ref_title, ref_artist in ref_variants:
        t_sim = _text_similarity(ref_title, cand["title"])
        a_sim = _text_similarity(ref_artist, cand["artist"]) if ref_artist else 0.0
        if t_sim > best_title_sim:
            best_title_sim = t_sim
        if a_sim > best_artist_sim:
            best_artist_sim = a_sim

    score = best_title_sim * 60.0 + best_artist_sim * 60.0

    if strict_artist and best_artist_sim < 0.35:
        score -= 95.0

    # Penalize unofficial cover / karaoke tracks when searching for the original
    if not query_mentions_cover and COVER_HINT_RE.search(cand["title"]):
        score -= 40.0

    if cand["has_synced"]:
        score += 40.0
        if cand.get("has_word_sync"):
            # Strong preference for real millisecond syllable-level karaoke (KRC/YRC/Enhanced LRC)
            score += 45.0
        line_cnt = len((cand.get("synced_lyrics") or "").splitlines())
        if line_cnt >= 15:
            score += 5.0

    if target_duration > 0 and cand["duration"] > 0:
        diff = abs(cand["duration"] - target_duration)
        if diff <= 4:
            score += 25.0
        elif diff <= 10:
            score += 15.0
        elif diff <= 25:
            score += 5.0
        else:
            score -= min(35.0, diff * 0.4)

    return score, best_title_sim, best_artist_sim


def _find_best_lyrics_for_variants(
    variants: list[tuple[str, str]],
    album: str,
    duration: float,
    strict_artist: bool,
) -> Optional[dict]:
    candidates_by_id: dict[str, dict] = {}

    # 1) Include exact LRCLIB match in pool (don't skip KRC/YRC syllable-synced check!)
    for t, a in variants[:2]:
        if t and a:
            exact = get_lrclib_exact(t, a, album=album, duration=duration)
            if exact:
                candidates_by_id[exact["id"]] = exact
                if exact.get("has_word_sync"):
                    return exact

    # 2) Federated parallel search across LRCLIB + NetEase (YRC) + Kugou (KRC) + Genius
    for idx, (t, a) in enumerate(variants[:2]):
        cands = search_all_providers(
            query=t,
            artist=a,
            include_web_fallback=(idx == 0),
            limit=16,
        )
        for c in cands:
            candidates_by_id[c["id"]] = c

        if candidates_by_id:
            top_sc = max(
                _score_candidate(c, variants, duration, strict_artist=strict_artist)[0]
                for c in candidates_by_id.values()
            )
            if top_sc >= 195.0:
                break

    if not candidates_by_id:
        return None

    best_cand: Optional[dict] = None
    best_score = -1e9
    best_tsim = 0.0
    best_asim = 0.0

    for cand in candidates_by_id.values():
        sc, tsim, asim = _score_candidate(cand, variants, duration, strict_artist=strict_artist)
        if sc > best_score:
            best_score = sc
            best_cand = cand
            best_tsim = tsim
            best_asim = asim

    if not best_cand:
        return None

    if best_tsim < 0.45:
        logger.info(
            "Rejected candidate [%s] '%s - %s' (low title sim=%.2f)",
            best_cand.get("provider"),
            best_cand["artist"],
            best_cand["title"],
            best_tsim,
        )
        return None
    if strict_artist and best_asim < 0.35:
        logger.info(
            "Rejected candidate [%s] '%s - %s' (artist mismatch sim=%.2f)",
            best_cand.get("provider"),
            best_cand["artist"],
            best_cand["title"],
            best_asim,
        )
        return None

    return best_cand


# ---------------- Persistence & Orchestration ----------------

def load_lyrics(song_id: str, fallback_offset: float = 0.0) -> LyricsPayload:
    lp = lyrics_path(song_id)
    data = None
    if cloud_storage.is_r2_enabled():
        data = cloud_storage.get_json(f"library/{song_id}/lyrics.json")
        if isinstance(data, dict):
            lp.parent.mkdir(parents=True, exist_ok=True)
            lp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    if data is None:
        if not lp.exists():
            return LyricsPayload(offset=fallback_offset)
        try:
            data = json.loads(lp.read_text(encoding="utf-8"))
        except Exception:
            return LyricsPayload(offset=fallback_offset)
    try:
        payload = LyricsPayload(**data)
        # Auto-enrich older saved Japanese/Chinese lyrics that lacked pronunciation readings
        if payload.lines and payload.language == "unknown":
            lang, enriched = enrich_lyrics_readings(payload.lines)
            payload.language = lang
            payload.lines = enriched
        return payload
    except Exception:
        return LyricsPayload(offset=fallback_offset)


def _fmt_sec_ts(sec: float) -> str:
    ms = max(0, int(round(sec * 1000)))
    mins = ms // 60000
    secs = (ms % 60000) // 1000
    rem = ms % 1000
    return f"{mins:02d}:{secs:02d}.{rem:03d}"


def _estimate_auto_offset(song_id: str, lines: list[LyricLine]) -> float:
    """Fast (~0.2s) vocal-activity cross-correlation to fix MV intro offsets automatically."""
    voc_path = song_dir(song_id) / "vocals_raw.flac"
    if not voc_path.exists() or not lines:
        return 0.0

    valid_lines = [
        ln
        for ln in lines
        if ln.time is not None
        and not (ln.time < 0.3 and (" - " in ln.text or "：" in ln.text))
        and ln.text.strip() not in {"", "♪"}
    ]
    if len(valid_lines) < 4:
        return 0.0

    try:
        data, sr = sf.read(str(voc_path), dtype="float32")
    except Exception:
        return 0.0

    mono = data.mean(axis=1) if data.ndim > 1 else data
    step = 0.1
    hop = int(sr * step)
    n_frames = len(mono) // hop
    if n_frames < 50:
        return 0.0

    frames = mono[: n_frames * hop].reshape(n_frames, hop)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    p95 = float(np.percentile(rms, 95)) or 1.0
    v_act = (np.clip((rms - p95 * 0.06) / (p95 * 0.25), 0.0, 1.0) > 0.15).astype(np.float32)

    l_act = np.zeros(n_frames, dtype=np.float32)
    for i, ln in enumerate(valid_lines):
        t0 = float(ln.time or 0.0)
        if ln.end and ln.end > t0:
            t1 = float(ln.end)
        else:
            nxt = float(valid_lines[i + 1].time or (t0 + 4.0)) if i + 1 < len(valid_lines) else t0 + 4.0
            t1 = min(nxt, t0 + max(2.0, len(ln.text) * 0.22 + 0.5))
        i0 = max(0, min(n_frames, int(round(t0 / step))))
        i1 = max(0, min(n_frames, int(round(t1 / step))))
        if i1 > i0:
            l_act[i0:i1] = 1.0

    v_c = v_act - v_act.mean()
    l_c = l_act - l_act.mean()
    denom = float(np.linalg.norm(v_c) * np.linalg.norm(l_c))
    if denom < 1e-6:
        return 0.0

    max_lag = min(350, n_frames // 2)
    zero_corr = float(np.dot(v_c, l_c)) / denom
    best_lag = 0
    best_corr = -1.0
    for lag in range(-max_lag, max_lag + 1):
        if lag >= 0:
            c = float(np.dot(v_c[lag:], l_c[: n_frames - lag])) / denom
        else:
            k = -lag
            c = float(np.dot(v_c[: n_frames - k], l_c[k:])) / denom
        if c > best_corr:
            best_corr = c
            best_lag = lag

    if best_corr < 0.25 or (best_corr - zero_corr) < 0.04:
        return 0.0
    return round(best_lag * step, 1)


def _get_whisper_aligner():
    global _whisper_model
    with _whisper_lock:
        if _whisper_model is None:
            os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                import stable_whisper

            whisper_dir = MODELS_DIR / "whisper"
            whisper_dir.mkdir(parents=True, exist_ok=True)
            logger.info("Loading faster-whisper small model for AI vocal alignment...")
            try:
                # Prefer already-downloaded local cache (instant load, zero HF Hub warning)
                _whisper_model = stable_whisper.load_faster_whisper(
                    "small",
                    device="cpu",
                    compute_type="int8",
                    download_root=str(whisper_dir),
                    local_files_only=True,
                )
            except Exception:
                _whisper_model = stable_whisper.load_faster_whisper(
                    "small",
                    device="cpu",
                    compute_type="int8",
                    download_root=str(whisper_dir),
                )
        return _whisper_model


def _load_vocals_16k_mono(voc_path: Path) -> np.ndarray:
    """Decode vocals directly in Python (soundfile + soxr) to avoid ffmpeg Broken pipe errors."""
    data, sr = sf.read(str(voc_path), dtype="float32")
    mono = data.mean(axis=1) if data.ndim > 1 else data
    if sr != 16000:
        mono = soxr.resample(mono, sr, 16000, quality="HQ")
    return np.ascontiguousarray(mono, dtype=np.float32)


def align_lyrics_to_vocals(song_id: str) -> LyricsPayload:
    """
    Force-align existing lyrics text directly against this recording's isolated `vocals_raw.flac`
    using stable-ts + faster-whisper, producing exact word/syllable karaoke timestamps that match
    the actual singing tempo, held notes, breaths, live edits, and intro length!
    In Cloud Mode (MODAL_WORKER_URL set), dispatches alignment to Modal Serverless GPU.
    """
    modal_url = os.environ.get("MODAL_WORKER_URL", "").strip().rstrip("/")
    if modal_url and cloud_storage.is_r2_enabled():
        import httpx

        secret = os.environ.get("WORKER_SECRET", "").strip()
        with httpx.Client(timeout=120.0) as client:
            resp = client.post(
                f"{modal_url}/align-lyrics",
                json={"song_id": song_id, "worker_secret": secret},
                headers={"X-Worker-Secret": secret} if secret else {},
            )
            resp.raise_for_status()
        return load_lyrics(song_id)

    voc_path = song_dir(song_id) / "vocals_raw.flac"
    if cloud_storage.is_r2_enabled():
        cloud_storage.ensure_local(f"library/{song_id}/vocals_raw.flac", voc_path)
    if not voc_path.exists():
        raise FileNotFoundError("분리된 보컬 파일(vocals_raw.flac)이 없습니다.")

    existing = load_lyrics(song_id)
    if not existing.lines:
        raise ValueError("정렬할 가사가 없습니다. 먼저 가사를 검색하거나 입력해 주세요.")

    lang = existing.language if existing.language in {"ko", "ja", "zh", "en"} else detect_lyrics_language(existing.lines)

    # Filter out non-sung header/credit/foreign-translation lines BEFORE AI alignment!
    clean_lines: list[str] = []
    for ln in existing.lines:
        txt = (ln.text or "").strip()
        if not txt or txt == "♪":
            continue
        if LRC_CREDIT_LINE_RE.match(txt):
            continue
        if _is_foreign_translation_junk(txt, lang):
            continue
        if len(clean_lines) == 0 and (ln.time is None or ln.time < 1.5) and " - " in txt:
            continue
        clean_lines.append(txt)

    if not clean_lines:
        raise ValueError("정렬할 유효한 가사 줄이 없습니다.")

    whisper_lang = lang if lang in {"ko", "ja", "zh", "en"} else None

    audio_16k = _load_vocals_16k_mono(voc_path)
    model = _get_whisper_aligner()
    joined_text = "\n".join(clean_lines)

    with _whisper_lock:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            result = model.align(
                audio_16k,
                joined_text,
                language=whisper_lang,
                original_split=True,
                verbose=None,
            )

    aligned_lines: list[LyricLine] = []
    enh_lrc_rows: list[str] = []

    for seg in result.segments:
        seg_text = (getattr(seg, "text", None) or "").strip()
        if not seg_text:
            continue
        raw_s = getattr(seg, "start", None)
        raw_e = getattr(seg, "end", None)
        if raw_s is None or raw_e is None:
            continue
        seg_start = round(max(0.0, float(raw_s)), 3)
        seg_end = round(max(seg_start + 0.1, float(raw_e)), 3)

        words: list[LyricWord] = []
        raw_words = list(getattr(seg, "words", None) or [])
        for idx, w in enumerate(raw_words):
            w_txt = str(getattr(w, "word", "") or "")
            if idx == 0:
                w_txt = w_txt.lstrip()
            if not w_txt:
                continue
            w_s = getattr(w, "start", None)
            w_e = getattr(w, "end", None)
            if w_s is None or w_e is None:
                continue
            ws = round(max(0.0, float(w_s)), 3)
            we = round(max(ws + 0.04, float(w_e)), 3)
            words.append(LyricWord(time=ws, end=we, text=w_txt))

        # Build Enhanced LRC row so saving/editing preserves exact timestamps
        parts = [f"[{_fmt_sec_ts(seg_start)}]"]
        if words:
            for idx, w in enumerate(words):
                parts.append(f"<{_fmt_sec_ts(w.time)}>{w.text}")
                nxt_start = words[idx + 1].time if idx + 1 < len(words) else None
                if nxt_start is None or (nxt_start - (w.end or w.time)) >= 0.05:
                    parts.append(f"<{_fmt_sec_ts(w.end or w.time)}>")
        else:
            parts.append(seg_text)
        enh_lrc_rows.append("".join(parts))

        aligned_lines.append(
            LyricLine(
                time=seg_start,
                end=seg_end,
                text=seg_text,
                words=words if len(words) >= 2 else None,
            )
        )

    if not aligned_lines:
        raise RuntimeError("AI 보컬 정렬 결과를 생성하지 못했습니다.")

    final_lang, enriched = enrich_lyrics_readings(aligned_lines, language=lang if lang != "unknown" else None)
    word_synced = sum(1 for ln in enriched if ln.words) >= 3

    payload = LyricsPayload(
        synced=True,
        word_synced=word_synced,
        language=final_lang,
        source="ai-vocal-align",
        fingerprint_matched=existing.fingerprint_matched,
        recognized_title=existing.recognized_title,
        recognized_artist=existing.recognized_artist,
        matched_title=existing.matched_title,
        matched_artist=existing.matched_artist,
        offset=0.0,
        raw_lrc="\n".join(enh_lrc_rows),
        lines=enriched,
    )

    lp = lyrics_path(song_id)
    lp.parent.mkdir(parents=True, exist_ok=True)
    tmp = lp.with_suffix(".json.tmp")
    tmp.write_text(payload.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(lp)
    if cloud_storage.is_r2_enabled():
        cloud_storage.put_json(f"library/{song_id}/lyrics.json", payload.model_dump())

    update_song(
        song_id,
        has_lyrics=True,
        lyrics_synced=True,
        lyrics_offset=0.0,
    )
    return payload


def save_lyrics(
    song_id: str,
    raw_text: str,
    source: str = "manual",
    matched_title: Optional[str] = None,
    matched_artist: Optional[str] = None,
    offset: Optional[float] = None,
    fingerprint_matched: Optional[bool] = None,
    recognized_title: Optional[str] = None,
    recognized_artist: Optional[str] = None,
) -> LyricsPayload:
    existing = load_lyrics(song_id)
    synced, word_synced, language, lines = parse_lrc_or_plain(raw_text)
    if offset is None:
        final_offset = existing.offset
    else:
        final_offset = offset

    # When applying fresh DB lyrics (offset==0.0), auto-estimate intro offset from vocals_raw.flac (~0.2s)
    if synced and source != "manual" and final_offset == 0.0:
        auto_off = _estimate_auto_offset(song_id, lines)
        if abs(auto_off) >= 0.2:
            final_offset = auto_off
            logger.info("Auto-adjusted lyrics offset for %s -> %+.1fs", song_id, final_offset)

    payload = LyricsPayload(
        synced=synced,
        word_synced=word_synced,
        language=language,
        source=source if lines else "none",
        fingerprint_matched=existing.fingerprint_matched if fingerprint_matched is None else fingerprint_matched,
        recognized_title=existing.recognized_title if recognized_title is None else recognized_title,
        recognized_artist=existing.recognized_artist if recognized_artist is None else recognized_artist,
        matched_title=matched_title,
        matched_artist=matched_artist,
        offset=final_offset,
        raw_lrc=raw_text.strip(),
        lines=lines,
    )

    lp = lyrics_path(song_id)
    lp.parent.mkdir(parents=True, exist_ok=True)
    tmp = lp.with_suffix(".json.tmp")
    tmp.write_text(payload.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(lp)
    if cloud_storage.is_r2_enabled():
        cloud_storage.put_json(f"library/{song_id}/lyrics.json", payload.model_dump())

    meta_updates = {
        "has_lyrics": bool(lines),
        "lyrics_synced": synced,
        "lyrics_offset": final_offset,
    }
    if recognized_title:
        meta_updates["recognized_title"] = recognized_title
    if recognized_artist:
        meta_updates["recognized_artist"] = recognized_artist
    update_song(song_id, **meta_updates)
    return payload


def update_lyrics_offset(song_id: str, offset: float) -> LyricsPayload:
    payload = load_lyrics(song_id, fallback_offset=offset)
    payload.offset = round(offset, 2)
    lp = lyrics_path(song_id)
    if lp.exists():
        tmp = lp.with_suffix(".json.tmp")
        tmp.write_text(payload.model_dump_json(indent=2), encoding="utf-8")
        tmp.replace(lp)
    if cloud_storage.is_r2_enabled():
        cloud_storage.put_json(f"library/{song_id}/lyrics.json", payload.model_dump())
    update_song(song_id, lyrics_offset=payload.offset)
    return payload


def _maybe_auto_align_plain(song_id: str, payload: LyricsPayload) -> LyricsPayload:
    """Automatically run AI vocal alignment if we fetched plain-text lyrics and vocals exist."""
    if payload.lines and not payload.synced and (song_dir(song_id) / "vocals_raw.flac").exists():
        try:
            return align_lyrics_to_vocals(song_id)
        except Exception as exc:
            logger.warning("Auto AI align on plain lyrics skipped for %s: %s", song_id, exc)
    return payload


def fetch_and_save_auto_lyrics(song_id: str, title: str, artist: str, duration: float = 0.0) -> LyricsPayload:
    """
    1. Fingerprint the actual audio via Shazam (1–2 fast calls).
    2. Search LRCLIB + NetEase (YRC) + Kugou (KRC) + Genie Korea + Genius.
    3. Fall back to Shazam lyrics -> Web search (lyrics.ovh + DuckDuckGo lyrics sites).
    4. If plain lyrics are retrieved from Genie/Genius/Shazam/Web, automatically run AI vocal
       alignment (`stable-ts`) against `vocals_raw.flac` to turn them into word-synced karaoke!
    """
    fp = fingerprint_song(song_id, duration=duration, title_hint=title, artist_hint=artist)

    if fp:
        rec_title = fp["title"]
        rec_artist = fp["artist"]
        rec_album = fp.get("album", "")
        update_song(
            song_id,
            recognized_title=rec_title,
            recognized_artist=rec_artist,
            recognized_album=rec_album or None,
        )

        variants = list(fp["variants"])
        for vt, va in list(variants):
            short_t = re.sub(r"[\(\[（【][^)\]）】]*[\)\]）】]", " ", vt).strip()
            short_t = re.sub(r"\s+", " ", short_t)
            if short_t and short_t != vt:
                variants.append((short_t, va))
        variants = _expand_cjk_variants(variants)

        match = _find_best_lyrics_for_variants(
            variants=variants,
            album=rec_album,
            duration=duration,
            strict_artist=True,
        )
        if match:
            raw = match["synced_lyrics"] or match["plain_lyrics"]
            prov = (match.get("provider") or "lrclib").lower()
            saved = save_lyrics(
                song_id=song_id,
                raw_text=raw,
                source=f"fingerprint+{prov}",
                matched_title=match["title"],
                matched_artist=match["artist"],
                offset=0.0,
                fingerprint_matched=True,
                recognized_title=rec_title,
                recognized_artist=rec_artist,
            )
            return _maybe_auto_align_plain(song_id, saved)

        if fp.get("shazam_lyrics"):
            saved = save_lyrics(
                song_id=song_id,
                raw_text=fp["shazam_lyrics"],
                source="fingerprint+shazam",
                matched_title=rec_title,
                matched_artist=rec_artist,
                offset=0.0,
                fingerprint_matched=True,
                recognized_title=rec_title,
                recognized_artist=rec_artist,
            )
            return _maybe_auto_align_plain(song_id, saved)

        # Web search fallback using the exact fingerprinted artist + title!
        web_match = search_web_lyrics_fallback(rec_title, rec_artist)
        if web_match:
            saved = save_lyrics(
                song_id=song_id,
                raw_text=web_match["plain_lyrics"],
                source="fingerprint+web",
                matched_title=rec_title,
                matched_artist=rec_artist,
                offset=0.0,
                fingerprint_matched=True,
                recognized_title=rec_title,
                recognized_artist=rec_artist,
            )
            return _maybe_auto_align_plain(song_id, saved)

        return save_lyrics(
            song_id=song_id,
            raw_text="",
            source="none",
            offset=0.0,
            fingerprint_matched=True,
            recognized_title=rec_title,
            recognized_artist=rec_artist,
        )

    meta_variants = _split_artist_title(title, artist)
    has_real_artist = any(bool(a) for _, a in meta_variants)
    match = _find_best_lyrics_for_variants(
        variants=meta_variants,
        album="",
        duration=duration,
        strict_artist=has_real_artist,
    )
    if match:
        raw = match["synced_lyrics"] or match["plain_lyrics"]
        prov = (match.get("provider") or "lrclib").lower()
        saved = save_lyrics(
            song_id=song_id,
            raw_text=raw,
            source=prov,
            matched_title=match["title"],
            matched_artist=match["artist"],
            offset=0.0,
            fingerprint_matched=False,
        )
        return _maybe_auto_align_plain(song_id, saved)

    # Last-resort web search fallback using cleaned metadata title/artist
    if meta_variants:
        t0, a0 = meta_variants[0]
        web_match = search_web_lyrics_fallback(t0, a0)
        if web_match:
            saved = save_lyrics(
                song_id=song_id,
                raw_text=web_match["plain_lyrics"],
                source="web",
                matched_title=t0,
                matched_artist=a0,
                offset=0.0,
                fingerprint_matched=False,
            )
            return _maybe_auto_align_plain(song_id, saved)

    return load_lyrics(song_id)
