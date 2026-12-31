"""Windows 창 제목 기반 현재 재생 곡 감지.

Windows Media Session(WinRT) API는 winsdk 등 외부 패키지가 필요하므로,
표준 라이브러리 ctypes로 Win32 EnumWindows를 호출해 창 제목만 읽는다.
설치할 것이 없고, Windows가 아니거나 호출이 실패하면 빈 목록을 돌려줘
호출 쪽이 수동 입력 모드로 폴백한다.

감지 대상 창 제목 규칙:
- Spotify 데스크톱 앱: 재생 중 "아티스트 - 곡", 일시정지 시 "Spotify"(등)
- 브라우저 YouTube Music: "곡 | YouTube Music", "곡 - YouTube Music"
  (창 제목 뒤 브라우저 이름 접미사 허용)
- 일반 YouTube 영상: 기본은 감지하지 않음. 사용자가 설정에서 켠 경우에만
  "제목 | YouTube" / "제목 - YouTube"를 감지한다 (노래 감상용이 아닌
  영상까지 가사를 찾으려 들 수 있어 opt-in).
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
    # 트레이 등으로 숨은 창(SW_HIDE: 안 보이고 최소화 상태도 아님)에서
    # 온 감지인지. 제목이 낡았을 수 있어 보이는 창보다 순위를 낮춘다.
    hidden: bool = False


# 우선순위: 낮을수록 먼저 선택
_PRIORITY = {
    "spotify": 0,
    "youtube_music": 1,
    "youtube": 2,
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
# 일반 YouTube: "제목 | YouTube", "제목 - YouTube" (+ 브라우저 이름 접미사).
# "YouTube Music"은 뒤에 구분자가 바로 오지 않아 이 패턴에 걸리지 않는다.
_YOUTUBE_RE = re.compile(
    r"^(?P<inner>.+?)\s*[-|–—]\s*YouTube(?:\s*[-|–—]\s*.+)?$",
    re.IGNORECASE,
)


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


def parse_window_title(title: str, process_name: str = "",
                       include_youtube: bool = False) -> Detection | None:
    """창 제목 하나를 해석한다. 음악 창이 아니면 None. (순수 함수, 테스트 가능)

    include_youtube가 False(기본)면 일반 YouTube 영상은 감지하지 않는다.
    """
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

    # --- 일반 YouTube (설정에서 켠 경우에만) ---
    # 기본값에서는 무시한다: 노래 감상용이 아닌 영상까지 감지하면
    # 가사 검색이 헛돌고, 탭 제목만으로는 재생/일시정지도 구분이 안 된다.
    if include_youtube:
        m = _YOUTUBE_RE.match(text)
        if m or re.fullmatch(r"YouTube(?:\s*[-|–—]\s*.+)?", text, re.IGNORECASE):
            inner = m.group("inner").strip() if m else ""
            if not inner:
                return Detection(track=None, source="youtube",
                                 playing=False, raw_title=raw)
            artist, song = _parse_youtube_title(inner)
            if not song:
                return None
            return Detection(
                track=Track(title=song, artist=artist, source="youtube"),
                source="youtube", playing=True, raw_title=raw,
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


def _same_track(a, b) -> bool:
    """소스가 달라도 같은 곡인지. (bandi_pc.same_track와 같은 기준)"""
    if a is None or b is None:
        return False
    if a.title.strip().lower() != b.title.strip().lower():
        return False
    aa, bb = a.artist.strip().lower(), b.artist.strip().lower()
    return not aa or not bb or aa == bb or aa in bb or bb in aa


def choose_detection(detections: list[Detection], current=None) -> Detection | None:
    """여러 창 중 하나 선택: 현재 재생 곡 유지 > 재생 중 > 포그라운드 > 우선순위.

    current(지금 재생 중인 곡)가 감지 목록에도 재생 중으로 있으면, 다른
    창을 포그라운드로 띄웠다는 이유만으로 그 창이 곡을 가로채지 않는다.
    현재 곡이 없을 때만 포그라운드(지금 보고 있는 창)를 소스 우선순위보다
    앞에 둬서, 앞에 띄운 창의 가사가 나오게 한다.
    """
    if not detections:
        return None
    if current is not None:
        for detection in detections:
            if detection.playing and _same_track(current, detection.track):
                return detection
    return sorted(
        detections,
        key=lambda d: (
            0 if d.playing else 1,
            0 if d.foreground else 1,
            # 트레이로 숨은 창의 제목은 낡았을 수 있어 보이는 창을 먼저 본다.
            0 if not d.hidden else 1,
            _PRIORITY.get(d.source, 9),
        ),
    )[0]


# --------------------------------------------------------------------------
# Windows 창 열거 (ctypes, Windows에서만 동작)
# --------------------------------------------------------------------------

# PID -> 프로세스 파일명 캐시. 창 열거 때마다 OpenProcess를 반복하지 않는다.
_PROCESS_NAME_CACHE: dict[int, str] = {}


def _declare_win32_signatures(user32, kernel32, enum_proc_type) -> None:
    """Win32 함수 argtypes/restype 명시.

    선언이 없으면 ctypes가 반환값을 32비트 c_int로 취급해, 64비트
    Windows에서 HWND/HANDLE 포인터가 잘려 프로세스명 조회나 창 상태
    판별이 조용히 실패할 수 있다.
    """
    import ctypes
    from ctypes import wintypes

    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.EnumWindows.argtypes = [enum_proc_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR,
                                       ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                      wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL


def list_window_titles() -> list[tuple[str, str, bool, bool]]:
    """[(창 제목, 프로세스 파일명, 포그라운드 여부, 숨은 창 여부)].

    실패/비Windows면 [].
    """
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        _declare_win32_signatures(user32, kernel32, enum_proc)
        foreground = user32.GetForegroundWindow()
        results: list[tuple[str, str, bool, bool]] = []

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

        def callback(hwnd, _lparam):
            # 창 하나에서 오류가 나도 열거 전체가 중단되면 안 된다.
            try:
                # 가시성으로 거르지 않는다. 최소화한 창은 IsIconic이지만,
                # 트레이로 내리는 앱(Spotify 등)은 SW_HIDE라 보이지도 않고
                # 최소화 상태도 아니라서 여기서 걸러지면 재생 중이어도
                # 감지가 끊긴다. 제목 규칙이 구체적이라 숨은 창까지 봐도
                # 오탐은 적고, 숨은 창은 순위만 낮춰 낡은 제목을 피한다.
                hidden = (not user32.IsWindowVisible(hwnd)
                          and not user32.IsIconic(hwnd))
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value.strip()
                if title:
                    results.append((title, process_name(hwnd),
                                    hwnd == foreground, hidden))
            except Exception:
                pass
            return True

        user32.EnumWindows(enum_proc(callback), 0)
        return results
    except Exception:
        return []


def ignored_youtube_title(titles) -> str:
    """감지 대상에서 제외된 일반 YouTube 창 제목이 있으면 그 제목, 없으면 "".

    "재생 중인데 왜 감지가 안 되지?"의 가장 흔한 원인이 이 경우라,
    설정 창 진단 표시에 쓴다. (순수 함수)
    """
    for title, *_rest in titles:
        text = _NOTIFICATION_PREFIX_RE.sub("", (title or "").strip()).strip()
        if _YOUTUBE_MUSIC_RE.match(text):
            continue
        m = _YOUTUBE_RE.match(text)
        if m and m.group("inner").strip():
            return title.strip()
    return ""


def window_diagnosis(titles, detection: Detection | None,
                     include_youtube: bool = False) -> str:
    """창 제목 감지 결과 진단 한 줄. (순수 함수)

    감지가 됐으면 소스를, 안 됐으면 이유 후보를 돌려준다.
    """
    if detection is not None and detection.playing and detection.track is not None:
        return f"창 제목 감지: {detection.source} — {detection.track.title}"
    if not include_youtube:
        ignored = ignored_youtube_title(titles)
        if ignored:
            return (f"일반 YouTube 영상은 감지 대상이 아니에요: {ignored} "
                    "(설정의 '일반 YouTube 영상도 감지'를 켜면 감지해요)")
    if detection is not None and not detection.playing:
        return f"창 제목 감지: {detection.source} 일시정지/대기 상태"
    if not titles:
        return "창 제목을 읽지 못했어요 (Windows가 아니거나 열거 실패)"
    return "감지되는 음악 창이 없어요 (Spotify/YouTube Music/VLC 등)"


def detect_with_diagnosis(include_youtube: bool = False,
                          titles=None, current=None) -> tuple[Detection | None, str]:
    """현재 곡 감지 + 진단 한 줄. 창 열거는 한 번만 한다.

    current는 지금 재생 중인 곡(있으면). 다른 포그라운드 창이 그 곡을
    가로채지 않게 choose_detection에 넘긴다.
    """
    if titles is None:
        titles = list_window_titles()
    detections = []
    for entry in titles:
        # 옛 3-튜플(숨은 창 여부 없음)도 받아준다.
        title, proc, is_foreground = entry[0], entry[1], entry[2]
        is_hidden = bool(entry[3]) if len(entry) > 3 else False
        try:
            detection = parse_window_title(title, proc,
                                           include_youtube=include_youtube)
        except Exception:
            continue  # 제목 하나가 이상해도 나머지 창 감지는 계속한다
        if detection is None:
            continue
        # 숨은 창의 일시정지/대기 제목은 낡은 상태일 수 있어 근거로 쓰지
        # 않는다. 숨은 창은 재생 중 곡 제목일 때만 감지로 인정한다.
        if is_hidden and not detection.playing:
            continue
        detection.foreground = is_foreground
        detection.hidden = is_hidden
        detections.append(detection)
    chosen = choose_detection(detections, current=current)
    return chosen, window_diagnosis(titles, chosen, include_youtube)


def detect_current(include_youtube: bool = False) -> Detection | None:
    """현재 재생 중인 것으로 보이는 곡 1개. 감지 불가면 None."""
    return detect_with_diagnosis(include_youtube)[0]


def detection_available() -> bool:
    """자동 감지가 가능한 환경인지 (Windows + Win32 호출 성공)."""
    return sys.platform == "win32" and bool(list_window_titles())
