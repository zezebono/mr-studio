import base64
import concurrent.futures
import html as html_lib
import logging
import re
import urllib.parse
import zlib
from typing import Optional

import requests
from curl_cffi import requests as cffi_requests

logger = logging.getLogger("ai-karaoke.providers")

UA_BROWSER = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
LRCLIB_BASE = "https://lrclib.net/api"
LRCLIB_HEADERS = {
    "User-Agent": "MRStudioKaraoke/0.1 (https://localhost)",
    "Accept": "application/json",
}
NETEASE_HEADERS = {
    "User-Agent": UA_BROWSER,
    "Referer": "https://music.163.com/",
    "Content-Type": "application/x-www-form-urlencoded",
}
KUGOU_HEADERS = {"User-Agent": UA_BROWSER}

LRC_TS_CHECK_RE = re.compile(r"\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]")
ENHANCED_WORD_CHECK_RE = re.compile(r"<\d{1,2}:\d{2}(?:[.:]\d{1,3})?>")
KRC_XOR_KEY = bytes([64, 71, 97, 119, 94, 50, 116, 71, 81, 54, 49, 45, 206, 210, 110, 105])
KRC_LINE_RE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
KRC_WORD_RE = re.compile(r"<(\d+),(\d+),\d+>([^<]*)")
YRC_LINE_RE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
YRC_WORD_RE = re.compile(r"\((\d+),(\d+),\d+\)([^(]*)")


def _has_lrc_timestamps(text: str) -> bool:
    return len(LRC_TS_CHECK_RE.findall(text or "")) >= 3


def _has_word_timestamps(text: str) -> bool:
    return len(ENHANCED_WORD_CHECK_RE.findall(text or "")) >= 6


def _fmt_ms_ts(ms: int) -> str:
    ms = max(0, int(ms))
    mins = ms // 60000
    secs = (ms % 60000) // 1000
    rem = ms % 1000
    return f"{mins:02d}:{secs:02d}.{rem:03d}"


def _decode_krc_to_enhanced_lrc(b64_str: str) -> str:
    """Decode Kugou KRC (XOR + zlib) into Enhanced LRC preserving exact syllable start & end ms."""
    try:
        raw = base64.b64decode(b64_str)
        if raw[:4] != b"krc1":
            return ""
        decrypted = bytes(b ^ KRC_XOR_KEY[i % 16] for i, b in enumerate(raw[4:]))
        text = zlib.decompress(decrypted).decode("utf-8", errors="ignore")
    except Exception:
        return ""

    out_lines: list[str] = []
    for raw_line in text.splitlines():
        m = KRC_LINE_RE.match(raw_line.strip())
        if not m:
            continue
        line_start_ms = int(m.group(1))
        body = m.group(3)
        word_matches = list(KRC_WORD_RE.finditer(body))
        if not word_matches:
            continue

        parts: list[str] = [f"[{_fmt_ms_ts(line_start_ms)}]"]
        for idx, wm in enumerate(word_matches):
            w_rel = int(wm.group(1))
            w_dur = int(wm.group(2))
            w_txt = wm.group(3)
            if not w_txt:
                continue
            w_start = line_start_ms + w_rel
            w_end = w_start + max(40, w_dur)
            parts.append(f"<{_fmt_ms_ts(w_start)}>{w_txt}")
            # Emit explicit end marker when there is a pause before the next word (or end of line)
            next_start = None
            for nwm in word_matches[idx + 1 :]:
                if nwm.group(3):
                    next_start = line_start_ms + int(nwm.group(1))
                    break
            if next_start is None or next_start - w_end >= 45:
                parts.append(f"<{_fmt_ms_ts(w_end)}>")

        if len(parts) > 1:
            out_lines.append("".join(parts))

    joined = "\n".join(out_lines).strip()
    if len(out_lines) < 5 or "纯音乐" in joined or "純音樂" in joined:
        return ""
    return joined


def _convert_yrc_to_enhanced_lrc(yrc_text: str) -> str:
    """Convert NetEase YRC syllable timestamps into Enhanced LRC with exact start & end markers."""
    out_lines: list[str] = []
    for raw_line in (yrc_text or "").splitlines():
        m = YRC_LINE_RE.match(raw_line.strip())
        if not m:
            continue
        line_start_ms = int(m.group(1))
        body = m.group(3)
        word_matches = list(YRC_WORD_RE.finditer(body))
        if not word_matches:
            continue

        parts: list[str] = [f"[{_fmt_ms_ts(line_start_ms)}]"]
        for idx, wm in enumerate(word_matches):
            w_start = int(wm.group(1))
            w_dur = int(wm.group(2))
            w_txt = wm.group(3)
            if not w_txt:
                continue
            w_end = w_start + max(40, w_dur)
            parts.append(f"<{_fmt_ms_ts(w_start)}>{w_txt}")
            next_start = None
            for nwm in word_matches[idx + 1 :]:
                if nwm.group(3):
                    next_start = int(nwm.group(1))
                    break
            if next_start is None or next_start - w_end >= 45:
                parts.append(f"<{_fmt_ms_ts(w_end)}>")

        if len(parts) > 1:
            out_lines.append("".join(parts))

    joined = "\n".join(out_lines).strip()
    if len(out_lines) < 5 or "纯音乐" in joined or "純音樂" in joined:
        return ""
    return joined


# ---------------- 1. LRCLIB (Global / US / Recent K-POP & J-POP) ----------------

def _normalize_lrclib_item(it: dict) -> Optional[dict]:
    synced_raw = (it.get("syncedLyrics") or "").strip()
    plain_raw = (it.get("plainLyrics") or "").strip()
    if not synced_raw and not plain_raw:
        return None
    return {
        "id": f"lrclib:{it.get('id')}",
        "provider": "LRCLIB",
        "title": (it.get("trackName") or it.get("name") or "").strip(),
        "artist": (it.get("artistName") or "").strip(),
        "album": (it.get("albumName") or "").strip(),
        "duration": float(it.get("duration") or 0.0),
        "has_synced": bool(synced_raw),
        "has_word_sync": _has_word_timestamps(synced_raw),
        "synced_lyrics": synced_raw,
        "plain_lyrics": plain_raw,
    }


def get_lrclib_exact(track: str, artist: str, album: str = "", duration: float = 0.0) -> Optional[dict]:
    if not track or not artist:
        return None
    params: dict[str, str | int] = {"track_name": track, "artist_name": artist}
    if album:
        params["album_name"] = album
    if duration > 0:
        params["duration"] = int(round(duration))
    try:
        res = requests.get(f"{LRCLIB_BASE}/get", params=params, headers=LRCLIB_HEADERS, timeout=4.5)
        if res.status_code == 200:
            return _normalize_lrclib_item(res.json())
    except Exception as exc:
        logger.debug("LRCLIB exact get skipped: %s", exc)
    return None


def search_lrclib(query: str, artist: str = "", limit: int = 8) -> list[dict]:
    params = {"track_name": query, "artist_name": artist} if (query and artist) else {"q": query}
    if not query:
        return []
    try:
        res = requests.get(f"{LRCLIB_BASE}/search", params=params, headers=LRCLIB_HEADERS, timeout=4.5)
        if res.status_code != 200:
            return []
        items = res.json()
        if not isinstance(items, list):
            return []
    except Exception as exc:
        logger.debug("LRCLIB search error: %s", exc)
        return []

    out: list[dict] = []
    for it in items:
        norm = _normalize_lrclib_item(it)
        if norm:
            out.append(norm)
    out.sort(key=lambda r: 0 if r["has_synced"] else 1)
    return out[:limit]


# ---------------- 2. NetEase Cloud Music (Korea / Japan / China / Global Synced LRC) ----------------

def _fetch_netease_lyric(song_id: int) -> tuple[str, bool]:
    """Fetch NetEase YRC (syllable karaoke) first, falling back to standard LRC."""
    try:
        res = requests.get(
            "https://music.163.com/api/song/lyric",
            params={"id": song_id, "lv": 1, "yv": 1, "tv": 0},
            headers=NETEASE_HEADERS,
            timeout=4.5,
        )
        if res.status_code != 200:
            return "", False
        data = res.json()
        yrc_raw = (data.get("yrc", {}).get("lyric") or "").strip()
        if yrc_raw:
            enh = _convert_yrc_to_enhanced_lrc(yrc_raw)
            if _has_word_timestamps(enh):
                return enh, True
        lrc_raw = (data.get("lrc", {}).get("lyric") or "").strip()
        return lrc_raw, _has_word_timestamps(lrc_raw)
    except Exception:
        return "", False


def search_netease(query: str, limit: int = 5) -> list[dict]:
    if not query:
        return []
    try:
        res = requests.post(
            "https://music.163.com/api/cloudsearch/pc",
            data={"s": query, "type": 1, "limit": limit},
            headers=NETEASE_HEADERS,
            timeout=4.5,
        )
        if res.status_code != 200:
            return []
        songs = res.json().get("result", {}).get("songs") or []
    except Exception as exc:
        logger.debug("NetEase search error: %s", exc)
        return []

    if not songs:
        return []

    def _hydrate(s: dict) -> Optional[dict]:
        sid = s.get("id")
        if not sid:
            return None
        raw_lrc, has_word = _fetch_netease_lyric(int(sid))
        if not raw_lrc:
            return None
        has_sync = _has_lrc_timestamps(raw_lrc)
        artists = ", ".join(a.get("name", "") for a in (s.get("ar") or []) if a.get("name"))
        duration = float(s.get("dt") or 0) / 1000.0
        return {
            "id": f"netease:{sid}",
            "provider": "NetEase",
            "title": (s.get("name") or "").strip(),
            "artist": artists.strip(),
            "album": ((s.get("al") or {}).get("name") or "").strip(),
            "duration": duration,
            "has_synced": has_sync,
            "has_word_sync": has_word,
            "synced_lyrics": raw_lrc if has_sync else "",
            "plain_lyrics": "" if has_sync else raw_lrc,
        }

    out: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(5, len(songs))) as pool:
        for item in pool.map(_hydrate, songs[:limit]):
            if item:
                out.append(item)
    return out


# ---------------- 3. Kugou Music (China / Korea / Japan Synced LRC) ----------------

def _fetch_kugou_lyric(song_hash: str, keyword: str) -> tuple[str, bool]:
    """Fetch Kugou KRC (syllable-level karaoke timestamps!) first, falling back to LRC."""
    try:
        sr = requests.get(
            "https://krcs.kugou.com/search",
            params={"ver": 1, "man": "yes", "client": "mobi", "keyword": keyword, "hash": song_hash},
            headers=KUGOU_HEADERS,
            timeout=4.5,
        )
        if sr.status_code != 200:
            return "", False
        cands = sr.json().get("candidates") or []
        if not cands:
            return "", False
        c = cands[0]

        # 1) Try KRC (syllable-level karaoke timing!)
        dl_krc = requests.get(
            "https://krcs.kugou.com/download",
            params={
                "ver": 1,
                "client": "pc",
                "id": c["id"],
                "accesskey": c["accesskey"],
                "fmt": "krc",
                "charset": "utf8",
            },
            headers=KUGOU_HEADERS,
            timeout=4.5,
        )
        if dl_krc.status_code == 200:
            b64 = dl_krc.json().get("content") or ""
            if b64:
                enh = _decode_krc_to_enhanced_lrc(b64)
                if _has_word_timestamps(enh):
                    return enh, True

        # 2) Fallback to standard LRC
        dl = requests.get(
            "https://krcs.kugou.com/download",
            params={
                "ver": 1,
                "client": "pc",
                "id": c["id"],
                "accesskey": c["accesskey"],
                "fmt": "lrc",
                "charset": "utf8",
            },
            headers=KUGOU_HEADERS,
            timeout=4.5,
        )
        if dl.status_code != 200:
            return "", False
        content_b64 = dl.json().get("content") or ""
        if not content_b64:
            return "", False
        lrc = base64.b64decode(content_b64).decode("utf-8", errors="ignore").strip()
        return lrc, _has_word_timestamps(lrc)
    except Exception:
        return "", False


def search_kugou(query: str, limit: int = 5) -> list[dict]:
    if not query:
        return []
    try:
        res = requests.get(
            "https://mobileservice.kugou.com/api/v3/search/song",
            params={"format": "json", "keyword": query, "page": 1, "pagesize": limit},
            headers=KUGOU_HEADERS,
            timeout=4.5,
        )
        if res.status_code != 200:
            return []
        songs = res.json().get("data", {}).get("info") or []
    except Exception as exc:
        logger.debug("Kugou search error: %s", exc)
        return []

    if not songs:
        return []

    def _hydrate(s: dict) -> Optional[dict]:
        h = (s.get("hash") or "").strip()
        title = (s.get("songname") or "").strip()
        artist = (s.get("singername") or "").strip()
        if not h or not title:
            return None
        raw_lrc, has_word = _fetch_kugou_lyric(h, f"{artist} - {title}")
        if not raw_lrc:
            return None
        has_sync = _has_lrc_timestamps(raw_lrc)
        duration = float(s.get("duration") or 0)
        return {
            "id": f"kugou:{h}",
            "provider": "Kugou",
            "title": title,
            "artist": artist,
            "album": (s.get("album_name") or "").strip(),
            "duration": duration,
            "has_synced": has_sync,
            "has_word_sync": has_word,
            "synced_lyrics": raw_lrc if has_sync else "",
            "plain_lyrics": "" if has_sync else raw_lrc,
        }

    out: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(5, len(songs))) as pool:
        for item in pool.map(_hydrate, songs[:limit]):
            if item:
                out.append(item)
    return out


# ---------------- 4. Genius Web Lyrics Fallback (US / Global / Indie) ----------------

def _scrape_genius_lyrics(url: str) -> str:
    try:
        res = requests.get(url, headers={"User-Agent": UA_BROWSER}, timeout=4.5)
        if res.status_code != 200:
            return ""
        blocks = re.findall(
            r'<div[^>]+data-lyrics-container="true"[^>]*>(.*?)</div>',
            res.text,
            flags=re.S | re.I,
        )
        if not blocks:
            return ""
        parts: list[str] = []
        for blk in blocks:
            txt = re.sub(r"<br\s*/?>", "\n", blk, flags=re.I)
            txt = re.sub(r"<[^>]+>", "", txt)
            txt = html_lib.unescape(txt).strip()
            if txt:
                parts.append(txt)
        return "\n".join(parts).strip()
    except Exception:
        return ""


def search_genius(query: str, limit: int = 3) -> list[dict]:
    if not query:
        return []
    try:
        res = requests.get(
            "https://genius.com/api/search/multi",
            params={"q": query},
            headers={"User-Agent": UA_BROWSER},
            timeout=4.5,
        )
        if res.status_code != 200:
            return []
        sections = res.json().get("response", {}).get("sections") or []
    except Exception as exc:
        logger.debug("Genius search error: %s", exc)
        return []

    hits: list[dict] = []
    for sec in sections:
        if sec.get("type") == "song":
            for h in (sec.get("hits") or [])[:limit]:
                r = h.get("result") or {}
                if r.get("url") and r.get("title"):
                    hits.append(r)
            break

    if not hits:
        return []

    def _hydrate(r: dict) -> Optional[dict]:
        text = _scrape_genius_lyrics(r["url"])
        if not text:
            return None
        return {
            "id": f"genius:{r.get('id')}",
            "provider": "Genius",
            "title": (r.get("title") or "").strip(),
            "artist": ((r.get("primary_artist") or {}).get("name") or "").strip(),
            "album": "",
            "duration": 0.0,
            "has_synced": False,
            "has_word_sync": False,
            "synced_lyrics": "",
            "plain_lyrics": text,
        }

    out: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(hits))) as pool:
        for item in pool.map(_hydrate, hits):
            if item:
                out.append(item)
    return out


# ---------------- 5. Genie Music Korea (Clean Official Korean / Pop / J-POP Lyrics) ----------------

def _parse_mmss(mmss: str) -> float:
    m = re.match(r"^(\d{1,2}):(\d{2})$", (mmss or "").strip())
    if not m:
        return 0.0
    return float(int(m.group(1)) * 60 + int(m.group(2)))


def _fetch_genie_song(song_id: str) -> Optional[dict]:
    try:
        res = cffi_requests.get(
            "https://www.genie.co.kr/detail/songInfo",
            params={"xgnm": song_id},
            impersonate="chrome",
            timeout=5,
        )
        if res.status_code != 200:
            return None
        html_text = res.text

        title_m = re.search(r'<h2[^>]*class="name"[^>]*>(.*?)</h2>', html_text, re.S)
        artist_m = re.search(r"fnGoMore\('artistInfo','\d+'\);return false;\">([^<]+)</a>", html_text)
        lyr_m = re.search(r'<pre[^>]*id="pLyrics"[^>]*>(.*?)</pre>', html_text, re.S)
        if not lyr_m:
            return None

        title = html_lib.unescape(re.sub(r"<[^>]+>", "", title_m.group(1))).strip() if title_m else ""
        artist = html_lib.unescape(artist_m.group(1)).strip() if artist_m else ""

        raw = html_lib.unescape(re.sub(r"<[^>]+>", "", lyr_m.group(1))).replace("\r\n", "\n").strip()
        raw_lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        if not raw_lines:
            return None

        duration = 0.0
        # Genie's <pre id="pLyrics"> starts with "Title - mm:ss"
        hdr_m = re.match(r"^.+?\s+-\s+(\d{1,2}:\d{2})$", raw_lines[0])
        if hdr_m:
            duration = _parse_mmss(hdr_m.group(1))
            raw_lines = raw_lines[1:]

        clean_lyrics = "\n".join(raw_lines).strip()
        if len(raw_lines) < 4 or "준비중" in clean_lyrics[:40]:
            return None

        return {
            "id": f"genie:{song_id}",
            "provider": "Genie",
            "title": title,
            "artist": artist,
            "album": "",
            "duration": duration,
            "has_synced": False,
            "has_word_sync": False,
            "synced_lyrics": "",
            "plain_lyrics": clean_lyrics,
        }
    except Exception:
        return None


def search_genie(query: str, limit: int = 3) -> list[dict]:
    if not query:
        return []
    try:
        res = cffi_requests.get(
            "https://www.genie.co.kr/search/searchMain",
            params={"query": query},
            impersonate="chrome",
            timeout=5,
        )
        if res.status_code != 200:
            return []
        seen_ids: list[str] = []
        for sid in re.findall(r'songid="(\d+)"', res.text):
            if sid not in seen_ids:
                seen_ids.append(sid)
            if len(seen_ids) >= limit:
                break
    except Exception as exc:
        logger.debug("Genie search error: %s", exc)
        return []

    if not seen_ids:
        return []

    out: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, len(seen_ids))) as pool:
        for item in pool.map(_fetch_genie_song, seen_ids):
            if item:
                out.append(item)
    return out


# ---------------- 6. Web Search Lyrics Fallback (lyrics.ovh + DuckDuckGo) ----------------

def _extract_web_page_lyrics(url: str) -> str:
    """Extract clean lyrics block from known Korean/Japanese/English lyrics web pages."""
    try:
        res = cffi_requests.get(url, impersonate="chrome", timeout=6)
        if res.status_code != 200:
            return ""
        text = res.text
        lower_url = url.lower()

        patterns: list[str] = []
        if "genius.com" in lower_url:
            return _scrape_genius_lyrics(url)
        if "lyrics.co.kr" in lower_url:
            patterns.append(r'<div[^>]*class="[^"]*entry-content[^"]*"[^>]*>(.*?)</div>')
        elif "utaten.com" in lower_url:
            patterns.append(r'<div[^>]*class="[^"]*hiragana[^"]*"[^>]*>(.*?)</div>')
        elif "j-lyric.net" in lower_url:
            patterns.append(r'<p[^>]*id="Lyric"[^>]*>(.*?)</p>')
        elif "gasazip.com" in lower_url:
            patterns.append(r'<div[^>]*id="gasa"[^>]*>(.*?)</div>')
        elif "azlyrics.com" in lower_url:
            patterns.append(r'<!-- Usage of azlyrics\.com content.*?-->(.*?)</div>')
        elif "lyrical-nonsense.com" in lower_url:
            patterns.append(r'<div[^>]*id="Lyrics"[^>]*>(.*?)</div>')

        for pat in patterns:
            m = re.search(pat, text, re.S | re.I)
            if not m:
                continue
            blk = m.group(1)
            # Remove ruby furigana (<rt>...</rt>) and script/style tags
            blk = re.sub(r"<rt[^>]*>.*?</rt>", "", blk, flags=re.S | re.I)
            blk = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", blk, flags=re.S | re.I)
            blk = re.sub(r"<br\s*/?>|</p>|</div>", "\n", blk, flags=re.I)
            blk = re.sub(r"<[^>]+>", "", blk)
            blk = html_lib.unescape(blk)
            lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
            # Filter obvious blog header/footer boilerplate
            cleaned = [
                ln
                for ln in lines
                if len(ln) <= 95
                and not re.search(r"(?:copyright|all rights reserved|공유하기|댓글|구독|출처\s*:|http://|https://)", ln, re.I)
            ]
            if len(cleaned) >= 8:
                return "\n".join(cleaned)
    except Exception:
        return ""
    return ""


def search_web_lyrics_fallback(title: str, artist: str = "") -> Optional[dict]:
    """
    Last-resort web search fallback when structured DBs have no lyrics:
    1) lyrics.ovh API (English/Global)
    2) DuckDuckGo HTML search -> scrape clean lyrics from supported Korean/Japanese/English sites
    """
    # 1) Try lyrics.ovh directly if artist + title exist
    if title and artist:
        try:
            u = f"https://api.lyrics.ovh/v1/{urllib.parse.quote(artist)}/{urllib.parse.quote(title)}"
            r = requests.get(u, headers={"User-Agent": UA_BROWSER}, timeout=4.5)
            if r.status_code == 200:
                lyr = (r.json().get("lyrics") or "").strip()
                if len(lyr.splitlines()) >= 6:
                    return {
                        "id": f"web:lyricsovh:{artist}:{title}",
                        "provider": "Web",
                        "title": title,
                        "artist": artist,
                        "album": "",
                        "duration": 0.0,
                        "has_synced": False,
                        "has_word_sync": False,
                        "synced_lyrics": "",
                        "plain_lyrics": lyr,
                    }
        except Exception:
            pass

    # 2) DuckDuckGo HTML web search targeting clean lyrics pages
    has_hangul = bool(re.search(r"[가-힣]", f"{title} {artist}"))
    has_kana = bool(re.search(r"[\u3040-\u30ff]", f"{title} {artist}"))
    kw = "가사" if has_hangul else ("歌詞" if has_kana else "lyrics")
    query = f"{artist} {title} {kw}".strip()

    try:
        res = cffi_requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query},
            impersonate="chrome",
            timeout=6,
        )
        if res.status_code != 200:
            return None
        raw_links = re.findall(r'class="result__a"[^>]*href="([^"]+)"', res.text)
    except Exception as exc:
        logger.debug("DuckDuckGo web fallback error: %s", exc)
        return None

    supported_domains = (
        "lyrics.co.kr",
        "gasazip.com",
        "utaten.com",
        "j-lyric.net",
        "lyrical-nonsense.com",
        "genius.com",
        "azlyrics.com",
    )
    candidate_urls: list[str] = []
    for href in raw_links:
        url = html_lib.unescape(href)
        if "uddg=" in url:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            if qs.get("uddg"):
                url = qs["uddg"][0]
        if any(dom in url.lower() for dom in supported_domains):
            candidate_urls.append(url)
        if len(candidate_urls) >= 3:
            break

    for url in candidate_urls:
        text = _extract_web_page_lyrics(url)
        if text:
            return {
                "id": f"web:{url}",
                "provider": "Web",
                "title": title,
                "artist": artist,
                "album": "",
                "duration": 0.0,
                "has_synced": False,
                "has_word_sync": False,
                "synced_lyrics": "",
                "plain_lyrics": text,
            }
    return None


# ---------------- Federated Parallel Search ----------------

def search_all_providers(
    query: str,
    artist: str = "",
    include_web_fallback: bool = True,
    limit: int = 20,
) -> list[dict]:
    """Query LRCLIB + NetEase + Kugou + Genie (+ Genius) concurrently."""
    combined_q = f"{artist} {query}".strip() if (artist and query) else (query or artist).strip()
    if not combined_q:
        return []

    results: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        futures = [
            pool.submit(search_lrclib, query, artist, 6),
            pool.submit(search_netease, combined_q, 4),
            pool.submit(search_kugou, combined_q, 4),
            pool.submit(search_genie, combined_q, 3),
        ]
        if include_web_fallback:
            futures.append(pool.submit(search_genius, combined_q, 2))

        for fut in concurrent.futures.as_completed(futures):
            try:
                results.extend(fut.result() or [])
            except Exception as exc:
                logger.debug("Provider future error: %s", exc)

    seen: set[str] = set()
    unique: list[dict] = []
    for item in results:
        cid = item["id"]
        if cid not in seen:
            seen.add(cid)
            unique.append(item)

    unique.sort(key=lambda r: (0 if r.get("has_word_sync") else (1 if r["has_synced"] else 2)))
    return unique[:limit]
