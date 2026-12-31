"""반디가사 PC - 핵심 로직 (GUI/Windows 의존성 없음, 단위 테스트 가능).

Android 앱(com.lyric.subtitle)의 LrcParser / LyricsRepository 동작을
표준 라이브러리만으로 옮긴 것이다. 네트워크는 urllib만 사용한다.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

USER_AGENT = "BandiGasaPC/1.0 (https://github.com/jysalt)"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
FALLBACK_MODELS = ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.8-flash"]
_LEGACY_MODEL_RE = re.compile(r"^gemini-(?:1\.|2\.0|2\.5)", re.IGNORECASE)

# 번역 말투는 하나로 고정: 곡 분위기에 맞는 자연스러운 구어체 (Android AUTO와 동일).
TONE_HINT = (
    "Choose natural Korean speech level that best fits the song's mood and voice "
    "(casual banmal for intimate/energetic lyrics, polite haeyoche for calm/gentle "
    "lyrics) and keep it consistent across the song."
)


def migrate_model(model: str) -> str:
    trimmed = (model or "").strip()
    if not trimmed or _LEGACY_MODEL_RE.search(trimmed):
        return DEFAULT_MODEL
    return trimmed


# --------------------------------------------------------------------------
# 데이터
# --------------------------------------------------------------------------

@dataclass
class LyricLine:
    id: int
    time_ms: int
    text: str
    ko: str = ""
    pron: str = ""


@dataclass
class Track:
    title: str
    artist: str = ""
    duration_sec: int = 0
    source: str = "manual"  # spotify / youtube / youtube_music / vlc / manual ...

    @property
    def key(self) -> str:
        return f"{self.source}|{self.artist.strip().lower()}|{self.title.strip().lower()}"


@dataclass
class ResolvedLyrics:
    lines: list[LyricLine] = field(default_factory=list)
    status_note: str = ""
    translation_pending: bool = False


# --------------------------------------------------------------------------
# 제목 정리 (Android LyricsRepository.cleanTrackTitle/cleanArtistName 이식)
# --------------------------------------------------------------------------

_TITLE_NOISE_RE = re.compile(
    r"\s*[\(\[](official\s*(mv|music\s*video|audio|video|lyric\s*video)?|"
    r"lyric\s*video|mv|m/v|audio|hd|4k|lyrics?|full\s*ver\.?|live)[\)\]]\s*",
    re.IGNORECASE,
)


def clean_track_title(raw: str) -> str:
    cleaned = _TITLE_NOISE_RE.sub(" ", raw or "")
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def clean_artist_name(raw: str) -> str:
    cleaned = re.sub(r"\s*-\s*Topic$", "", raw or "", flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*VEVO$", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


# --------------------------------------------------------------------------
# LRC 파싱 (Android LrcParser 이식, [offset:] 포함)
# --------------------------------------------------------------------------

_TIMESTAMP_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_META_TAG_RE = re.compile(r"^\[(ti|ar|al|by|offset|length|re|ve):.*\]$", re.IGNORECASE)
_OFFSET_RE = re.compile(r"^\[offset:\s*([+-]?\d+)\s*\]$", re.IGNORECASE)


def parse_lrc(raw_lrc: str) -> list[LyricLine]:
    # [offset:+ms]는 가사를 그만큼 일찍 보여주라는 뜻이므로 아래에서 뺀다.
    offset_ms = 0
    pairs: list[tuple[int, str]] = []
    for raw_line in (raw_lrc or "").splitlines():
        trimmed = raw_line.strip()
        m = _OFFSET_RE.match(trimmed)
        if m:
            offset_ms = int(m.group(1))
            continue
        if not trimmed or _META_TAG_RE.match(trimmed):
            continue
        matches = list(_TIMESTAMP_RE.finditer(trimmed))
        if not matches:
            continue
        text = _TIMESTAMP_RE.sub("", trimmed).strip()
        if not text:
            continue
        for match in matches:
            minutes = int(match.group(1))
            seconds = int(match.group(2))
            frac = match.group(3) or ""
            if len(frac) == 0:
                frac_ms = 0
            elif len(frac) == 1:
                frac_ms = int(frac) * 100
            elif len(frac) == 2:
                frac_ms = int(frac) * 10
            else:
                frac_ms = int(frac[:3])
            time_ms = max(0, minutes * 60_000 + seconds * 1_000 + frac_ms - offset_ms)
            pairs.append((time_ms, text))

    pairs.sort(key=lambda p: p[0])
    seen: set[str] = set()
    lines: list[LyricLine] = []
    for time_ms, text in pairs:
        dedupe_key = f"{time_ms}:{text}"
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        lines.append(LyricLine(id=len(lines), time_ms=time_ms, text=text))
    return lines


def find_active_index(lines: list[LyricLine], position_ms: int) -> int:
    """position_ms 시점에 표시할 줄 인덱스. 첫 줄 전이면 -1."""
    low, high, result = 0, len(lines) - 1, -1
    while low <= high:
        mid = (low + high) // 2
        if lines[mid].time_ms <= position_ms:
            result = mid
            low = mid + 1
        else:
            high = mid - 1
    return result


# --------------------------------------------------------------------------
# 재생 위치 추정 시계
# --------------------------------------------------------------------------

class TrackClock:
    """감지 시점부터 경과 시간으로 재생 위치를 추정한다.

    실제 재생 위치를 읽을 수 없으므로(창 제목 감지 방식의 한계)
    일시정지/재개/수동 싱크 보정으로 오차를 맞춘다.
    """

    def __init__(self, now_fn=time.monotonic):
        self._now = now_fn
        self._base_ms = 0          # 마지막 start/resume 시점의 위치
        self._started_at: float | None = None
        self.offset_ms = 0         # 사용자 싱크 보정 (+면 가사를 앞당겨 표시)

    @property
    def playing(self) -> bool:
        return self._started_at is not None

    def start(self, position_ms: int = 0) -> None:
        self._base_ms = max(0, position_ms)
        self._started_at = self._now()

    def pause(self) -> None:
        if self._started_at is not None:
            self._base_ms = self.raw_position_ms()
            self._started_at = None

    def resume(self) -> None:
        if self._started_at is None:
            self._started_at = self._now()

    def seek(self, position_ms: int) -> None:
        self._base_ms = max(0, position_ms)
        if self._started_at is not None:
            self._started_at = self._now()

    def raw_position_ms(self) -> int:
        if self._started_at is None:
            return self._base_ms
        return self._base_ms + int((self._now() - self._started_at) * 1000)

    def position_ms(self) -> int:
        return max(0, self.raw_position_ms() + self.offset_ms)


def parse_time_input(text: str) -> int | None:
    """'1:23' / '83' / '1:23.5' -> ms. 실패하면 None."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        if ":" in text:
            minutes, seconds = text.split(":", 1)
            return int((int(minutes) * 60 + float(seconds)) * 1000)
        return int(float(text) * 1000)
    except ValueError:
        return None


def format_ms(ms: int) -> str:
    total_sec = max(0, ms) // 1000
    return f"{total_sec // 60}:{total_sec % 60:02d}"


# --------------------------------------------------------------------------
# HTTP (urllib)
# --------------------------------------------------------------------------

def _http_get_json(url: str, timeout: float = 15.0):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError, ValueError):
        return None
    try:
        return json.loads(body)
    except (json.JSONDecodeError, ValueError):
        # LRCLIB가 비JSON 200 본문(HTML 오류 페이지 등)을 줄 수 있다.
        return None


def _http_post_json(url: str, payload: dict, headers: dict, timeout: float = 60.0):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT, **headers},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError, ValueError):
        return None
    try:
        return json.loads(body)
    except (json.JSONDecodeError, ValueError):
        return None


# --------------------------------------------------------------------------
# LRCLIB
# --------------------------------------------------------------------------

def fetch_synced_lrc(title: str, artist: str, duration_sec: int = 0) -> str | None:
    """1) /api/get  2) /api/search 폴백(길이 가장 가까운 결과)."""
    params = {"track_name": title, "artist_name": artist}
    if duration_sec > 0:
        params["duration"] = str(duration_sec)
    get_url = "https://lrclib.net/api/get?" + urllib.parse.urlencode(params)
    data = _http_get_json(get_url)
    if isinstance(data, dict):
        synced = (data.get("syncedLyrics") or "").strip()
        if synced and synced != "null":
            return synced

    query = f"{title} {artist}".strip()
    search_url = "https://lrclib.net/api/search?" + urllib.parse.urlencode({"q": query})
    results = _http_get_json(search_url)
    if not isinstance(results, list):
        return None
    best_lrc: str | None = None
    best_diff: float | None = None
    for item in results:
        if not isinstance(item, dict):
            continue
        synced = (item.get("syncedLyrics") or "").strip()
        if not synced or synced == "null":
            continue
        item_duration = item.get("duration") or 0
        if duration_sec > 0 and isinstance(item_duration, (int, float)) and item_duration > 0:
            diff = abs(float(item_duration) - duration_sec)
        else:
            diff = 0.0
        if best_diff is None or diff < best_diff:
            best_diff = diff
            best_lrc = synced
    return best_lrc


# --------------------------------------------------------------------------
# Gemini 번역
# --------------------------------------------------------------------------

def build_gemini_payload(lines: list[LyricLine], title: str, artist: str) -> dict:
    input_array = [{"id": line.id, "text": line.text} for line in lines]
    prompt = "\n".join([
        "You are translating synchronized song lyrics into natural Korean subtitle lines.",
        f"Song: {title} / Artist: {artist}",
        TONE_HINT,
        "Keep each line concise so it fits cleanly on one subtitle line.",
        "Also provide natural Hangul pronunciation transcription in 'pron' for "
        "non-Korean lyrics (empty string if already Korean). "
        "If a line is already Korean, set 'ko' to the original line.",
        "Preserve every item id exactly.",
        "Input JSON:",
        json.dumps(input_array, ensure_ascii=False),
    ])
    schema = {
        "type": "ARRAY",
        "items": {
            "type": "OBJECT",
            "properties": {
                "id": {"type": "INTEGER"},
                "ko": {"type": "STRING"},
                "pron": {"type": "STRING"},
            },
            "required": ["id", "ko", "pron"],
        },
    }
    return {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": schema,
            "temperature": 0.35,
            "thinkingConfig": {"thinkingLevel": "MINIMAL"},
        },
    }


def parse_gemini_response(root) -> dict[int, tuple[str, str]]:
    """generateContent 응답 -> {id: (ko, pron)}. 실패하면 빈 dict."""
    try:
        text = root["candidates"][0]["content"]["parts"][0]["text"].strip()
        parsed = json.loads(text)
    except (KeyError, IndexError, TypeError, AttributeError, json.JSONDecodeError):
        return {}
    by_id: dict[int, tuple[str, str]] = {}
    if not isinstance(parsed, list):
        return {}
    for obj in parsed:
        if not isinstance(obj, dict):
            continue
        line_id = obj.get("id")
        if isinstance(line_id, int) and line_id >= 0:
            by_id[line_id] = (
                str(obj.get("ko") or "").strip(),
                str(obj.get("pron") or "").strip(),
            )
    return by_id


def _call_gemini_once(lines, title, artist, api_key, model) -> dict[int, tuple[str, str]]:
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{urllib.parse.quote(model, safe='')}:generateContent"
    )
    root = _http_post_json(
        url,
        build_gemini_payload(lines, title, artist),
        headers={"x-goog-api-key": api_key},
    )
    return parse_gemini_response(root) if root is not None else {}


_CHUNK_SIZE = 80  # 긴 곡은 나눠 호출해 한 번의 실패로 전체가 날아가지 않게 한다.


def translate_lines(lines, title, artist, api_key, preferred_model) -> list[LyricLine] | None:
    """번역된 새 리스트 반환. 전부 실패하면 None, 일부만 되면 부분 번역 리스트."""
    candidates = [migrate_model(preferred_model)]
    for model in FALLBACK_MODELS:
        if model not in candidates:
            candidates.append(model)

    merged: dict[int, tuple[str, str]] = {}
    for start in range(0, len(lines), _CHUNK_SIZE):
        chunk = lines[start:start + _CHUNK_SIZE]
        chunk_result: dict[int, tuple[str, str]] = {}
        for model in candidates:
            chunk_result = _call_gemini_once(chunk, title, artist, api_key, model)
            if chunk_result:
                break
        merged.update(chunk_result)

    if not merged:
        return None
    return [
        LyricLine(
            id=line.id, time_ms=line.time_ms, text=line.text,
            ko=merged.get(line.id, ("", ""))[0],
            pron=merged.get(line.id, ("", ""))[1],
        )
        for line in lines
    ]


# --------------------------------------------------------------------------
# 캐시 + 전체 로딩 파이프라인
# --------------------------------------------------------------------------

def default_data_dir() -> Path:
    return Path.home() / ".bandi-gasa-pc"


class LyricsCache:
    def __init__(self, cache_dir: Path | None = None):
        self.cache_dir = cache_dir or (default_data_dir() / "cache")

    def _key(self, title, artist, duration_sec, has_key, model) -> str:
        raw = f"{title}|{artist}|{duration_sec}|auto|{has_key}|{model}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    def read(self, title, artist, duration_sec, has_key, model) -> list[LyricLine] | None:
        path = self.cache_dir / f"{self._key(title, artist, duration_sec, has_key, model)}.json"
        try:
            arr = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            return None
        if not isinstance(arr, list) or not arr:
            return None
        lines = []
        for i, obj in enumerate(arr):
            if not isinstance(obj, dict):
                continue
            lines.append(LyricLine(
                id=int(obj.get("id", i)),
                time_ms=int(obj.get("t", 0)),
                text=str(obj.get("text", "")),
                ko=str(obj.get("ko", "")),
                pron=str(obj.get("pron", "")),
            ))
        return lines or None

    def write(self, title, artist, duration_sec, has_key, model, lines) -> None:
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            arr = [
                {"id": l.id, "t": l.time_ms, "text": l.text, "ko": l.ko, "pron": l.pron}
                for l in lines
            ]
            path = self.cache_dir / f"{self._key(title, artist, duration_sec, has_key, model)}.json"
            path.write_text(json.dumps(arr, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass


def load_lyrics(track: Track, api_key: str, model: str,
                cache: LyricsCache, on_raw_ready=None) -> ResolvedLyrics:
    """Android loadLyricsProgressive와 같은 2단계 로딩.

    캐시 -> LRCLIB 원문 먼저 on_raw_ready로 전달 -> Gemini 번역 후 최종 반환.
    부분 번역은 캐시하지 않아 다음 재생 때 재시도한다.
    """
    title = clean_track_title(track.title)
    artist = clean_artist_name(track.artist)
    model = migrate_model(model)
    can_translate = bool((api_key or "").strip())

    cached = cache.read(title, artist, track.duration_sec, can_translate, model)
    if cached:
        return ResolvedLyrics(lines=cached, status_note="캐시")

    synced_lrc = fetch_synced_lrc(title, artist, track.duration_sec)
    if not synced_lrc:
        return ResolvedLyrics(status_note="싱크 가사를 찾지 못했어요")

    base_lines = parse_lrc(synced_lrc)
    if not base_lines:
        return ResolvedLyrics(status_note="가사가 없는 연주곡이거나 빈 LRC예요")

    if can_translate and on_raw_ready is not None:
        on_raw_ready(ResolvedLyrics(
            lines=base_lines,
            status_note="원문 표시 중 (번역 중…)",
            translation_pending=True,
        ))

    final_lines = base_lines
    if can_translate:
        translated = translate_lines(base_lines, title, artist, api_key.strip(), model)
        if translated is not None:
            final_lines = translated

    fully = bool(final_lines) and all(l.ko for l in final_lines)
    partly = any(l.ko for l in final_lines)
    if fully or not can_translate:
        cache.write(title, artist, track.duration_sec, can_translate, model, final_lines)

    if not can_translate:
        note = "원문 (Gemini API 키 미설정)"
    elif fully:
        note = "번역 완료"
    elif partly:
        note = "부분 번역 (다음 재생 때 재시도)"
    else:
        note = "번역 실패 (원문 표시)"
    return ResolvedLyrics(lines=final_lines, status_note=note)
