"""반디가사 PC - 핵심 로직 (GUI/Windows 의존성 없음, 단위 테스트 가능).

Android 앱(com.lyric.subtitle)의 LrcParser / LyricsRepository 동작을
표준 라이브러리만으로 옮긴 것이다. 네트워크는 urllib만 사용한다.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import time
import unicodedata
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
    r"\s*[\(\[【](official\s*(mv|music\s*video|audio|video|lyric\s*video)?|"
    r"lyric\s*video|mv|m/v|audio|hd|4k|lyrics?|full\s*ver\.?|live)[\)\]】]\s*",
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

def _normalize_name(text: str) -> str:
    """비교용 정규화: 전각/대소문자/구두점 차이를 없앤다."""
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    normalized = re.sub(r"[^\w\s]", " ", normalized, flags=re.UNICODE)
    return re.sub(r"\s+", " ", normalized).strip()


def _name_similarity(a: str, b: str) -> float:
    """이름 두 개의 유사도 0~1. 단어 순서가 바뀐 경우(Yonezu, Kenshi)도 본다."""
    na, nb = _normalize_name(a), _normalize_name(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    tokens_a, tokens_b = set(na.split()), set(nb.split())
    if tokens_a and tokens_b:
        common = len(tokens_a & tokens_b)
        if common:
            precision = common / len(tokens_a)
            recall = common / len(tokens_b)
            ratio = max(ratio, 2 * precision * recall / (precision + recall))
    return ratio


def _title_variants(title: str) -> list[str]:
    """병기 제목의 부분들: 'Through the Night (밤편지)', 'ピースサイン - Peace Sign'."""
    title = title or ""
    variants = [title]
    variants += re.split(r"\s+[-–—]\s+", title)
    variants += re.findall(r"[\(\[【]([^\)\]】]+)[\)\]】]", title)
    variants.append(re.sub(r"[\(\[【][^\)\]】]*[\)\]】]", " ", title))
    return [v.strip() for v in variants if v and v.strip()]


def _title_similarity(requested: str, candidate: str) -> float:
    """제목 유사도. 병기된 제목은 부분별로도 비교한다."""
    return max(
        (_name_similarity(req, cand)
         for req in _title_variants(requested)
         for cand in _title_variants(candidate)),
        default=0.0,
    )


def lrclib_match_score(title: str, artist: str,
                       cand_title: str, cand_artist: str) -> float | None:
    """LRCLIB 후보가 요청 곡과 같은 곡으로 볼 수 있으면 점수, 아니면 None.

    예전에는 검색 결과를 길이만으로 골라서, 길이를 모르는 창 제목 감지에서는
    사실상 첫 결과가 채택됐다. 'YELLOW GHOST' 검색 첫 결과가
    'Ghost' - Yellow Ostrich라 전혀 다른 가사가 나온 게 그 예다.
    그래서 제목/아티스트 일치를 먼저 검증하고, 기준 미달이면 버린다.
    아티스트/곡이 뒤집혀 파싱된 경우도 반대 방향으로 한 번 더 본다.
    """
    def orientation(req_title: str, req_artist: str) -> float | None:
        title_sim = _title_similarity(req_title, cand_title)
        if not (req_artist or "").strip():
            # 아티스트를 모르면 제목이 거의 정확히 맞아야 한다.
            return title_sim if title_sim >= 0.8 else None
        artist_sim = _name_similarity(req_artist, cand_artist)
        combined = 0.65 * title_sim + 0.35 * artist_sim
        # 제목이 정확하면 아티스트 표기가 다른 문자 체계(米津玄師 vs
        # Kenshi Yonezu)여도 같은 곡으로 본다.
        if title_sim >= 0.92:
            return max(combined, title_sim)
        if title_sim >= 0.5 and combined >= 0.62:
            return combined
        return None

    scores = [s for s in (orientation(title, artist),
                          orientation(artist, title) if artist else None)
              if s is not None]
    return max(scores) if scores else None


def _synced_lyrics_of(item) -> str:
    if not isinstance(item, dict):
        return ""
    synced = (item.get("syncedLyrics") or "").strip()
    return synced if synced and synced != "null" else ""


_CJK_RE = re.compile(
    r"[぀-ヿㇰ-ㇿ一-鿿가-힣ᄀ-ᇿ㄰-㆏]")


def _cjk_lyric_ratio(synced: str) -> float:
    """가사 글자 중 한중일 문자 비율. 로마자 표기본은 0에 가깝다."""
    letters = [c for c in _TIMESTAMP_RE.sub("", synced or "") if c.isalpha()]
    if not letters:
        return 0.0
    return sum(1 for c in letters if _CJK_RE.match(c)) / len(letters)


def fetch_synced_lrc(title: str, artist: str, duration_sec: int = 0) -> str | None:
    """1) /api/get  2) /api/search 폴백.

    어느 경로든 응답의 trackName/artistName이 요청 곡과 맞는 후보만 쓴다.
    맞는 후보가 없으면 다른 곡 가사를 보여주느니 None을 돌려준다.
    """
    title = clean_track_title(title)
    artist = clean_artist_name(artist)

    def try_get(req_title: str, req_artist: str) -> tuple[str, str] | None:
        """(가사, 응답 아티스트) 또는 None."""
        if not req_title or not req_artist:
            return None  # artist_name이 비면 LRCLIB가 400을 준다
        params = {"track_name": req_title, "artist_name": req_artist}
        if duration_sec > 0:
            params["duration"] = str(duration_sec)
        get_url = "https://lrclib.net/api/get?" + urllib.parse.urlencode(params)
        data = _http_get_json(get_url)
        synced = _synced_lyrics_of(data)
        if not synced:
            return None
        cand_artist = str(data.get("artistName") or "")
        if lrclib_match_score(title, artist, str(data.get("trackName") or ""),
                              cand_artist) is None:
            return None
        return synced, cand_artist

    # /api/get은 같은 곡의 등록본 중 하나만 돌려주는데, 일본곡이면
    # 로마자 표기본이 잡힐 때가 있다('Mamoritai da nante...'처럼 원문이
    # 영어로 표시됨). 한중일 문자가 거의 없는 가사는 바로 확정하지 않고
    # 검색에서 같은 곡의 원문 표기본을 먼저 찾아본다. 못 찾으면 이
    # 가사를 그대로 쓴다(영어곡 등 원래 로마자인 경우).
    fallback: tuple[str, str] | None = None
    for i, (req_title, req_artist) in enumerate(((title, artist),
                                                 (artist, title))):
        if not req_artist or (i and title.casefold() == artist.casefold()):
            continue
        # 두 번째 시도는 아티스트/곡이 뒤집혀 파싱된 경우다.
        got = try_get(req_title, req_artist)
        if got:
            if _cjk_lyric_ratio(got[0]) >= 0.2:
                return got[0]
            fallback = fallback or got
            break

    query = f"{title} {artist}".strip()
    search_url = "https://lrclib.net/api/search?" + urllib.parse.urlencode({"q": query})
    results = _http_get_json(search_url)
    if not isinstance(results, list):
        return fallback[0] if fallback else None
    # 게이트(lrclib_match_score)를 통과한 후보들의 순위 점수.
    # 제목 전체가 정확히 같은 후보를, 병기/구분자 부분만 같은 후보보다
    # 앞에 둔다. 예: 'Lemon' 검색 첫 결과 'LemON - Scarlett'는 아티스트
    # 이름 LemON이 곡명과 같아 부분 일치로 만점을 받았고, 그 폴란드어
    # 가사가 요네즈 켄시의 Lemon인 것처럼 표시됐다.
    candidates: list[tuple[float, str, str]] = []  # (순위, 아티스트, 가사)
    for item in results:
        synced = _synced_lyrics_of(item)
        if not synced:
            continue
        cand_title = str(item.get("trackName") or "")
        cand_artist = str(item.get("artistName") or "")
        score = lrclib_match_score(title, artist, cand_title, cand_artist)
        if score is None:
            continue
        artist_sim = _name_similarity(artist, cand_artist) if artist else 0.0
        cjk_ratio = _cjk_lyric_ratio(synced)
        if fallback:
            # 이미 맞는 가사가 있으니, 검색은 같은 곡의 원문 표기본을
            # 찾을 때만 쓴다. 아티스트가 다른 동명 곡의 한중일 가사로
            # 원래 로마자인 곡을 갈아치우지 않는다.
            same_artist = artist_sim >= 0.5 or _name_similarity(
                fallback[1], cand_artist) >= 0.5
            if cjk_ratio < 0.2 or not (same_artist or _CJK_RE.search(
                    cand_title + cand_artist)):
                continue
        if _normalize_name(cand_title) in (_normalize_name(title),
                                           _normalize_name(artist)):
            score += 0.1
        if artist:
            # 제목만 정확하고 아티스트가 전혀 다른 후보(동명 다른 곡)가
            # 제목+아티스트 모두 맞는 후보와 동점이 되지 않게 한다.
            score += 0.1 * artist_sim
        if cjk_ratio >= 0.2 and (artist_sim >= 0.5 or _CJK_RE.search(
                title + artist + cand_title + cand_artist)):
            # 같은 곡의 로마자 표기본보다 원문 표기본을 앞에 둔다.
            score += 0.05
        item_duration = item.get("duration") or 0
        if duration_sec > 0 and isinstance(item_duration, (int, float)) \
                and item_duration > 0:
            # 같은 곡의 버전이 여럿이면 길이가 가까운 쪽을 고르되,
            # 길이 차이가 제목/아티스트 일치를 뒤집지는 않게 한다.
            score -= min(abs(float(item_duration) - duration_sec) / 300.0, 0.2)
        candidates.append((score, cand_artist, synced))
    if not candidates:
        return fallback[0] if fallback else None
    best_score = max(score for score, _, _ in candidates)
    top = [c for c in candidates if c[0] >= best_score - 0.02]
    if artist or len(top) == 1:
        return max(candidates, key=lambda c: c[0])[2]
    # 아티스트를 모르는 상태(창 제목만 감지)에서 동명 곡이 여럿 동점이면
    # 순서만으로 고르면 다른 곡 가사가 나온다 ('Lemon' 동명 곡 다수).
    def lyric_text(synced: str) -> str:
        return "\n".join(
            text for line in synced.splitlines()
            if (text := _TIMESTAMP_RE.sub("", line).strip()))

    if len({lyric_text(synced) for _, _, synced in top}) == 1:
        # 아티스트 표기만 다르고 가사가 같으면 같은 곡이다
        # ('YELLOW GHOST': 米津玄師 / Yonezu, Kenshi / Kenshi Yonezu).
        return max(top, key=lambda c: c[0])[2]
    # 표기 변형 아티스트('米津玄師 (よねづ けんし)'와 '米津玄師',
    # 'Kenshi Yonezu'와 'Yonezu Kenshi')를 단어 겹침으로 묶는다.
    # 같은 아티스트 후보가 여럿인 그룹만 남기고, 검색 순위가 앞설수록
    # 가중치를 크게 줘서 고른다. 중복 등록이 없는 동명 곡들만 있으면
    # 어느 곡인지 알 수 없으므로 표시하지 않는다.
    stop = {"feat", "ft", "the", "and"}
    token_sets = [
        {t for t in _normalize_name(cand_artist).split()
         if len(t) >= 2 and t not in stop}
        for _, cand_artist, _ in top
    ]
    parent = list(range(len(top)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(top)):
        for j in range(i + 1, len(top)):
            if token_sets[i] & token_sets[j]:
                parent[find(i)] = find(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(top)):
        groups.setdefault(find(i), []).append(i)
    if len(groups) == 1:
        return max(top, key=lambda c: c[0])[2]
    multi = {root: idxs for root, idxs in groups.items() if len(idxs) >= 2}
    if not multi:
        return fallback[0] if fallback else None

    def weight(idxs: list[int]) -> float:
        return sum(1.0 / (i + 1) for i in idxs)

    ranked = sorted(multi, key=lambda root: weight(multi[root]),
                    reverse=True)
    if len(ranked) == 1 or weight(multi[ranked[0]]) > \
            weight(multi[ranked[1]]) * 1.2:
        return max((top[i] for i in multi[ranked[0]]),
                   key=lambda c: c[0])[2]
    return fallback[0] if fallback else None


# --------------------------------------------------------------------------
# Gemini 번역
# --------------------------------------------------------------------------

def build_gemini_payload(lines: list[LyricLine], title: str, artist: str,
                         need_pron: bool = True) -> dict:
    input_array = [{"id": line.id, "text": line.text} for line in lines]
    prompt_lines = [
        "You are translating synchronized song lyrics into natural Korean subtitle lines.",
        f"Song: {title} / Artist: {artist}",
        TONE_HINT,
        "Keep each line concise so it fits cleanly on one subtitle line.",
    ]
    properties = {"id": {"type": "INTEGER"}, "ko": {"type": "STRING"}}
    required = ["id", "ko"]
    if need_pron:
        # 발음을 표시하지 않는 설정이면 생성 자체를 빼 출력 토큰을 절반으로
        # 줄인다. (번역 체감 속도의 큰 부분은 출력 생성 시간이다.)
        prompt_lines.append(
            "Also provide natural Hangul pronunciation transcription in 'pron' for "
            "non-Korean lyrics (empty string if already Korean).")
        properties["pron"] = {"type": "STRING"}
        required.append("pron")
    prompt_lines += [
        "If a line is already Korean, set 'ko' to the original line.",
        "Preserve every item id exactly.",
        "Input JSON:",
        json.dumps(input_array, ensure_ascii=False),
    ]
    prompt = "\n".join(prompt_lines)
    schema = {
        "type": "ARRAY",
        "items": {
            "type": "OBJECT",
            "properties": properties,
            "required": required,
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


def _call_gemini_once(lines, title, artist, api_key, model,
                      need_pron: bool = True) -> dict[int, tuple[str, str]]:
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{urllib.parse.quote(model, safe='')}:generateContent"
    )
    root = _http_post_json(
        url,
        build_gemini_payload(lines, title, artist, need_pron=need_pron),
        headers={"x-goog-api-key": api_key},
        # 청크를 작게 나눴으므로 한 호출이 이보다 오래 걸리면 예비 모델로
        # 넘어가는 편이 낫다. (예전 60초는 멈춘 호출 하나가 전체를 잡았다.)
        timeout=30.0,
    )
    return parse_gemini_response(root) if root is not None else {}


# 청크를 작게 나눠 병렬 호출하고, 끝난 청크부터 바로 보여준다.
# 예전에는 80줄 한 번에 순차 호출해 곡 전체 번역이 끝나야 화면에 나왔다.
_CHUNK_SIZE = 40
_TRANSLATE_WORKERS = 3


def translate_lines(lines, title, artist, api_key, preferred_model,
                    need_pron: bool = True, on_progress=None) -> list[LyricLine] | None:
    """번역된 새 리스트 반환. 전부 실패하면 None, 일부만 되면 부분 번역 리스트.

    반복되는 후렴 줄은 한 번만 번역해 같은 텍스트에 나눠 쓴다.
    on_progress가 있으면 청크가 끝날 때마다 그때까지 번역된 리스트를
    넘긴다 (전체가 끝나기 전에 앞부분부터 표시할 수 있게).
    """
    candidates = [migrate_model(preferred_model)]
    for model in FALLBACK_MODELS:
        if model not in candidates:
            candidates.append(model)

    # 같은 텍스트는 대표 줄 하나로만 보낸다 (후렴 반복이 많은 곡일수록 절약).
    unique: list[LyricLine] = []
    seen_texts: set[str] = set()
    for line in lines:
        if line.text not in seen_texts:
            seen_texts.add(line.text)
            unique.append(line)
    text_by_id = {line.id: line.text for line in unique}

    def build_result(merged_by_text: dict[str, tuple[str, str]]) -> list[LyricLine]:
        return [
            LyricLine(
                id=line.id, time_ms=line.time_ms, text=line.text,
                ko=merged_by_text.get(line.text, ("", ""))[0],
                pron=merged_by_text.get(line.text, ("", ""))[1],
            )
            for line in lines
        ]

    def translate_chunk(chunk) -> dict[str, tuple[str, str]]:
        for model in candidates:
            result = _call_gemini_once(chunk, title, artist, api_key, model,
                                       need_pron=need_pron)
            if result:
                return {text_by_id[line_id]: value
                        for line_id, value in result.items()
                        if line_id in text_by_id}
        return {}

    chunks = [unique[start:start + _CHUNK_SIZE]
              for start in range(0, len(unique), _CHUNK_SIZE)]
    merged: dict[str, tuple[str, str]] = {}
    if len(chunks) <= 1:
        for chunk in chunks:
            merged.update(translate_chunk(chunk))
    else:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=_TRANSLATE_WORKERS) as pool:
            futures = [pool.submit(translate_chunk, chunk) for chunk in chunks]
            for future in as_completed(futures):
                try:
                    merged.update(future.result())
                except Exception:
                    continue  # 청크 하나의 실패로 전체 번역을 버리지 않는다
                if on_progress is not None and merged:
                    on_progress(build_result(merged))

    if not merged:
        return None
    return build_result(merged)


# --------------------------------------------------------------------------
# 캐시 + 전체 로딩 파이프라인
# --------------------------------------------------------------------------

def default_data_dir() -> Path:
    return Path.home() / ".bandi-gasa-pc"


class LyricsCache:
    def __init__(self, cache_dir: Path | None = None):
        self.cache_dir = cache_dir or (default_data_dir() / "cache")

    def _key(self, title, artist, duration_sec, has_key, model,
             need_pron: bool = True) -> str:
        # v4: 일본곡 로마자 표기본이 원문으로 저장된 캐시를 무효화한다.
        # (v3는 아티스트를 모를 때 동명 곡을 잘못 골라 저장된 캐시 무효화)
        # 발음 없이 번역한 캐시를 발음 표시 설정에서 재사용하면 발음이
        # 비어 보이므로, 발음 포함 여부를 키에 넣는다.
        pron_part = "pron" if need_pron else "nopron"
        raw = f"v4|{title}|{artist}|{duration_sec}|auto|{has_key}|{model}|{pron_part}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


    def read(self, title, artist, duration_sec, has_key, model,
             need_pron: bool = True) -> list[LyricLine] | None:
        keys = [self._key(title, artist, duration_sec, has_key, model, need_pron)]
        if not need_pron:
            # 발음 포함 캐시는 발음 없이도 쓸 수 있다.
            keys.append(self._key(title, artist, duration_sec, has_key, model, True))
        arr = None
        for key in keys:
            try:
                arr = json.loads((self.cache_dir / f"{key}.json")
                                 .read_text(encoding="utf-8"))
                break
            except (OSError, json.JSONDecodeError, ValueError):
                continue
        if arr is None:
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

    def write(self, title, artist, duration_sec, has_key, model, lines,
              need_pron: bool = True) -> None:
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            arr = [
                {"id": l.id, "t": l.time_ms, "text": l.text, "ko": l.ko, "pron": l.pron}
                for l in lines
            ]
            path = self.cache_dir / f"{self._key(title, artist, duration_sec, has_key, model, need_pron)}.json"
            path.write_text(json.dumps(arr, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass


def load_lyrics(track: Track, api_key: str, model: str,
                cache: LyricsCache, on_raw_ready=None,
                need_pron: bool = True) -> ResolvedLyrics:
    """Android loadLyricsProgressive와 같은 2단계 로딩.

    캐시 -> LRCLIB 원문 먼저 on_raw_ready로 전달 -> Gemini 번역 후 최종 반환.
    번역 청크가 끝날 때마다 on_raw_ready로 중간 결과도 전달한다.
    부분 번역은 캐시하지 않아 다음 재생 때 재시도한다.
    """
    title = clean_track_title(track.title)
    artist = clean_artist_name(track.artist)
    model = migrate_model(model)
    can_translate = bool((api_key or "").strip())

    cached = cache.read(title, artist, track.duration_sec, can_translate, model,
                        need_pron=need_pron)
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
        def on_progress(partial_lines) -> None:
            if on_raw_ready is not None:
                on_raw_ready(ResolvedLyrics(
                    lines=partial_lines,
                    status_note="번역 중… (끝난 부분부터 표시 중)",
                    translation_pending=True,
                ))

        translated = translate_lines(base_lines, title, artist, api_key.strip(),
                                     model, need_pron=need_pron,
                                     on_progress=on_progress)
        if translated is not None:
            final_lines = translated

    fully = bool(final_lines) and all(l.ko for l in final_lines)
    partly = any(l.ko for l in final_lines)
    if fully or not can_translate:
        cache.write(title, artist, track.duration_sec, can_translate, model,
                    final_lines, need_pron=need_pron)

    if not can_translate:
        note = "원문 (Gemini API 키 미설정)"
    elif fully:
        note = "번역 완료"
    elif partly:
        note = "부분 번역 (다음 재생 때 재시도)"
    else:
        note = "번역 실패 (원문 표시)"
    return ResolvedLyrics(lines=final_lines, status_note=note)
