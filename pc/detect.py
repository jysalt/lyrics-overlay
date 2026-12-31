"""Windows 창 제목 기반 현재 재생 곡 감지.

Windows Media Session(WinRT) API는 winsdk 등 외부 패키지가 필요하므로,
표준 라이브러리 ctypes로 Win32 EnumWindows를 호출해 창 제목만 읽는다.
설치할 것이 없고, Windows가 아니거나 호출이 실패하면 빈 목록을 돌려줘
호출 쪽이 수동 입력 모드로 폴백한다.

감지 대상 창 제목 규칙:
- Spotify 데스크톱 앱: 재생 중 "아티스트 - 곡", 일시정지 시 "Spotify"(등)
- 브라우저 YouTube Music: "곡 | YouTube Music", "곡 - YouTube Music"
  (창 제목 뒤 브라우저 이름 접미사 허용, 일반 YouTube 영상은 감지하지 않음)
- VLC: "파일명/제목 - VLC media player"
- foobar2000 / MusicBee / AIMP: "아티스트 - 곡" 형태
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass

from lyrics_core import Track, clean_artist_name, clean_track_title


@dataclass
class Detection:
    track: Track | None      # None이면 "일시정지/대기" 신호 (Spotify 등)
    source: str
    playing: bool
    raw_title: str = ""
    foreground: bool = False


# 우선순위: 낮을수록 먼저 선택
_PRIORITY = {
    "spotify": 0,
    "youtube_music": 1,
    "vlc": 3,
    "foobar2000": 3,
    "musicbee": 3,
    "aimp": 3,
}

_SPOTIFY_IDLE_TITLES = {"spotify", "spotify premium", "spotify free"}
_NOTIFICATION_PREFIX_RE = re.compile(r"^\(\d+\)\s*")
_QUOTED_TITLE_RE = re.compile(r"^(.+?)\s+['‘\"](.+?)['’\"](?:\s|\(|\[|$)")
_AUDIO_EXT_RE = re.compile(r"\.(mp3|flac|wav|m4a|ogg|opus|aac|wma)$", re.IGNORECASE)
# 실제 탭 제목은 "YELLOW GHOST | YouTube Music"처럼 '|' 구분자를 쓰고,
# 창 제목에는 뒤에 " - 웨일" 같은 브라우저 이름이 붙을 수 있다.
_YOUTUBE_MUSIC_RE = re.compile(
    r"^(?P<inner>.+?)\s*[-|–—]\s*YouTube Music(?:\s*[-|–—]\s*.+)?$",
    re.IGNORECASE,
)
_YOUTUBE_MUSIC_IDLE = {"youtube music", "홈", "home", "탐색", "explore", "보관함", "library"}


def _split_artist_title(text: str) -> tuple[str, str]:
    """'아티스트 - 곡' 분리. 구분자가 없으면 곡명만으로 본다."""
    if " - " in text:
        artist, title = text.split(" - ", 1)
        return artist.strip(), title.strip()
    return "", text.strip()


def _parse_youtube_title(text: str) -> tuple[str, str]:
    """YouTube 영상 제목에서 (아티스트, 곡) 추정.

    흔한 형태: "아티스트 - 곡 (Official MV)", "아티스트 '곡' MV",
    "곡 - 아티스트". 마지막 형태는 구분할 수 없어 아티스트/곡이 뒤집힐 수
    있지만, LRCLIB 검색 폴백이 단어 조합으로 찾으므로 대개 복구된다.
    """
    text = clean_track_title(text)
    m = _QUOTED_TITLE_RE.match(text)
    if m and " - " not in m.group(1):
        return clean_artist_name(m.group(1)), clean_track_title(m.group(2))
    artist, title = _split_artist_title(text)
    return clean_artist_name(artist), clean_track_title(title)


def parse_window_title(title: str, process_name: str = "") -> Detection | None:
    """창 제목 하나를 해석한다. 음악 창이 아니면 None. (순수 함수, 테스트 가능)"""
    raw = (title or "").strip()
    if not raw:
        return None
    proc = (process_name or "").strip().lower()
    text = _NOTIFICATION_PREFIX_RE.sub("", raw).strip()

    # --- Spotify ---
    if proc == "spotify.exe" or text.lower() in _SPOTIFY_IDLE_TITLES:
        if text.lower() in _SPOTIFY_IDLE_TITLES:
            return Detection(track=None, source="spotify", playing=False, raw_title=raw)
        if proc == "spotify.exe":
            artist, song = _split_artist_title(text)
            if song:
                return Detection(
                    track=Track(title=clean_track_title(song),
                                artist=clean_artist_name(artist), source="spotify"),
                    source="spotify", playing=True, raw_title=raw,
                )
        return None

    # --- YouTube Music (브라우저 탭 제목) ---
    # 일반 YouTube 영상("... - YouTube")은 노래 감상용이 아니므로 무시한다.
    source = "youtube_music"
    m = _YOUTUBE_MUSIC_RE.match(text)
    if m or re.fullmatch(r"YouTube Music(?:\s*[-|–—]\s*.+)?", text, re.IGNORECASE):
        inner = m.group("inner").strip() if m else ""
        if not inner or inner.lower() in _YOUTUBE_MUSIC_IDLE:
            return Detection(track=None, source=source, playing=False, raw_title=raw)
        artist, song = _parse_youtube_title(inner)
        if not song:
            return None
        return Detection(
            track=Track(title=song, artist=artist, source=source),
            source=source, playing=True, raw_title=raw,
        )

    # --- VLC ---
    if text.endswith(" - VLC media player"):
        inner = _AUDIO_EXT_RE.sub("", text[: -len(" - VLC media player")].strip())
        inner = inner.replace("_", " ").strip()
        artist, song = _split_artist_title(inner)
        if song:
            return Detection(
                track=Track(title=clean_track_title(song),
                            artist=clean_artist_name(artist), source="vlc"),
                source="vlc", playing=True, raw_title=raw,
            )
        return None

    # --- 전용 플레이어 (프로세스명으로만 판단, 오탐 방지) ---
    player_sources = {
        "foobar2000.exe": "foobar2000",
        "musicbee.exe": "musicbee",
        "aimp.exe": "aimp",
    }
    if proc in player_sources:
        inner = re.sub(r"\s*\[[^\]]*\]\s*$", "", text).strip()  # [foobar2000] 등
        if " - " not in inner:
            return Detection(track=None, source=player_sources[proc],
                             playing=False, raw_title=raw)
        artist, song = _split_artist_title(inner)
        if song:
            return Detection(
                track=Track(title=clean_track_title(song),
                            artist=clean_artist_name(artist),
                            source=player_sources[proc]),
                source=player_sources[proc], playing=True, raw_title=raw,
            )
    return None


def choose_detection(detections: list[Detection]) -> Detection | None:
    """여러 창 중 하나 선택: 재생 중 > 일시정지 신호, 포그라운드, 소스 우선순위.

    포그라운드(지금 보고 있는 창)를 소스 우선순위보다 앞에 둬서, Spotify가
    백그라운드에서 재생 중이어도 앞에 띄운 창의 가사가 나오게 한다.
    """
    if not detections:
        return None
    return sorted(
        detections,
        key=lambda d: (
            0 if d.playing else 1,
            0 if d.foreground else 1,
            _PRIORITY.get(d.source, 9),
        ),
    )[0]


# --------------------------------------------------------------------------
# Windows 창 열거 (ctypes, Windows에서만 동작)
# --------------------------------------------------------------------------

# PID -> 프로세스 파일명 캐시. 창 열거 때마다 OpenProcess를 반복하지 않는다.
_PROCESS_NAME_CACHE: dict[int, str] = {}


def list_window_titles() -> list[tuple[str, str, bool]]:
    """[(창 제목, 프로세스 파일명, 포그라운드 여부)]. 실패/비Windows면 []."""
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        foreground = user32.GetForegroundWindow()
        results: list[tuple[str, str, bool]] = []

        def process_name(hwnd) -> str:
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value:
                return ""
            cached = _PROCESS_NAME_CACHE.get(pid.value)
            if cached:
                return cached
            # PROCESS_QUERY_LIMITED_INFORMATION
            handle = kernel32.OpenProcess(0x1000, False, pid.value)
            if not handle:
                return ""
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(len(buf))
                if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    name = buf.value.replace("\\", "/").rsplit("/", 1)[-1]
                    if len(_PROCESS_NAME_CACHE) > 512:
                        _PROCESS_NAME_CACHE.clear()
                    _PROCESS_NAME_CACHE[pid.value] = name
                    return name
                return ""
            finally:
                kernel32.CloseHandle(handle)

        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def callback(hwnd, _lparam):
            # 창 하나에서 오류가 나도 열거 전체가 중단되면 안 된다.
            try:
                # 최소화된 창도 포함한다. 음악 창을 최소화해 두면
                # 포커스해야만 감지되는 것처럼 보일 수 있다.
                if not user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.strip()
                if title:
                    results.append((title, process_name(hwnd), hwnd == foreground))
            except Exception:
                pass
            return True

        user32.EnumWindows(enum_proc(callback), 0)
        return results
    except Exception:
        return []


def detect_current() -> Detection | None:
    """현재 재생 중인 것으로 보이는 곡 1개. 감지 불가면 None."""
    detections = []
    for title, proc, is_foreground in list_window_titles():
        try:
            detection = parse_window_title(title, proc)
        except Exception:
            continue  # 제목 하나가 이상해도 나머지 창 감지는 계속한다
        if detection is not None:
            detection.foreground = is_foreground
            detections.append(detection)
    return choose_detection(detections)


def detection_available() -> bool:
    """자동 감지가 가능한 환경인지 (Windows + Win32 호출 성공)."""
    return sys.platform == "win32" and bool(list_window_titles())
