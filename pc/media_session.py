"""Windows Media Session(GSMTC)에서 실제 재생 위치 읽기.

창 제목 감지는 곡 중간에 켜면 위치를 몰라 싱크가 어긋난다.
GSMTC(GlobalSystemMediaTransportControls)는 브라우저(YouTube Music),
Spotify 등이 등록하는 실제 재생 위치/상태를 제공한다.

중요: GetCurrentSession() 하나만 읽으면 안 된다. "현재 세션"은 보통
포커스된 창/최근 앱의 세션이라, 음악이 배경 탭·배경 창에서 재생 중이면
그 세션이 선택되지 않아 감지가 안 된다(음악 창을 포커스해야만 감지됨).
그래서 GetSessions()로 전체 세션을 읽어 재생 중인 세션을 고른다.

exe에는 pywinrt(`winrt-Windows.Media.Control`)를 포함해 네이티브로 읽는다.
소스 실행 환경에 winrt 패키지가 없으면 Windows에 기본 포함된 PowerShell의
WinRT 프로젝션으로 폴백한다. PowerShell 경로는 폴링마다 프로세스를 새로
띄우지 않도록 MediaSessionReader가 프로세스 1개를 상주시켜 stdin 한 줄
요청 → stdout 한 줄 JSON 응답으로 재사용한다.
실패하면 None을 돌려줘 호출 쪽이 창 제목 감지로 폴백한다.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

# 인코딩을 양쪽 모두 UTF-8로 고정한다. 한국어 Windows 기본값(CP949)으로
# 통신하면 일본어·악센트·이모지가 섞인 곡에서 디코딩이 깨져 조회가
# 침묵 실패하고, 프로세스를 죽였다 다시 띄우는 루프에 빠질 수 있다.
# Add-Type/리플렉션/세션 매니저는 프로세스당 1회만 초기화한다.
# (폴링마다 반복하면 상주화한 의미가 없고 콜드 스타트 비용이 매번 든다.)
_PS_FUNCTION = r"""
$ErrorActionPreference = 'Stop'
try {
  $utf8 = New-Object System.Text.UTF8Encoding $false
  [Console]::InputEncoding = $utf8
  [Console]::OutputEncoding = $utf8
  $OutputEncoding = $utf8
} catch {}
$script:AsTaskGeneric = $null
$script:SessionManager = $null
$script:LastGsmtcError = ''
function Write-GsmtcError($message) {
  # 실패 사유를 stderr로 남긴다. stdout은 JSON 한 줄 전용이라 섞으면 안 된다.
  try { [Console]::Error.WriteLine($message) } catch {}
}
function Write-GsmtcStage($stage) {
  # 초기화 단계 표시. 타임아웃이 나도 어느 단계에서 멈췄는지 진단에 남는다.
  Write-GsmtcError ("gsmtc_stage: " + $stage)
}
Write-GsmtcStage 'script_start'
function Await-Task($task, $type, $timeoutMs) {
  $m = $script:AsTaskGeneric.MakeGenericMethod($type)
  $net = $m.Invoke($null, @($task))
  # 무기한 대기면 세션 하나가 멈출 때 전체 조회가 죽는다.
  if (-not $net.Wait($timeoutMs)) { throw "GSMTC await timeout" }
  $net.Result
}
function Initialize-Gsmtc {
  if ($null -ne $script:SessionManager) { return $true }
  try {
    Write-GsmtcStage 'init_addtype'
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $script:AsTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() |
      Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
    Write-GsmtcStage 'init_type'
    [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
    Write-GsmtcStage 'init_request'
    $script:SessionManager = Await-Task ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]) 5000
    Write-GsmtcStage 'init_done'
    return ($null -ne $script:SessionManager)
  } catch {
    $script:LastGsmtcError = $_.Exception.Message
    $script:AsTaskGeneric = $null
    $script:SessionManager = $null
    return $false
  }
}
function Get-SessionsJson {
try {
  if (-not (Initialize-Gsmtc)) {
    Write-GsmtcError ("gsmtc_init_failed: " + $script:LastGsmtcError)
    return ''
  }
  $items = @()
  # 현재 세션 하나가 아니라 전체 세션을 읽는다. 배경 탭/창에서 재생 중인
  # 세션도 여기에 포함되므로 포커스 없이 감지할 수 있다.
  foreach ($session in $script:SessionManager.GetSessions()) {
    try {
      # 세션별 타임아웃: 하나가 멈춰도 그 세션만 건너뛴다.
      $props = Await-Task ($session.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties]) 1500
      if ([string]::IsNullOrWhiteSpace([string]$props.Title)) { continue }
      $timeline = $session.GetTimelineProperties()
      $playback = $session.GetPlaybackInfo()
      $status = [string]$playback.PlaybackStatus
      $position = [double]$timeline.Position.TotalMilliseconds
      if ($status -eq 'Playing') {
        $age = ((Get-Date) - $timeline.LastUpdatedTime.LocalDateTime).TotalMilliseconds
        if ($age -gt 0 -and $age -lt 3600000) { $position += $age }
      }
      $nowMs = [DateTimeOffset]::Now.ToUnixTimeMilliseconds()
      $items += [pscustomobject]@{
        title = [string]$props.Title
        artist = [string]$props.Artist
        status = $status
        position_ms = [int]$position
        end_ms = [int]$timeline.EndTime.TotalMilliseconds
        now_ms = [int64]$nowMs
        app_id = [string]$session.SourceAppUserModelId
      }
    } catch {
      continue  # 세션 하나가 이상해도 나머지 세션은 계속 읽는다
    }
  }
  if ($items.Count -eq 0) { return '[]' }
  return (ConvertTo-Json -InputObject @($items) -Compress)
} catch {
  # 세션 매니저가 죽은 상태면 계속 재사용하지 말고 버린다.
  # 다음 조회에서 Initialize-Gsmtc가 새로 만든다.
  Write-GsmtcError ("gsmtc_query_failed: " + $_.Exception.Message)
  $script:AsTaskGeneric = $null
  $script:SessionManager = $null
  return ''  # 조회 실패는 빈 목록(재생 없음)과 구분한다
}
}
"""
# 상주 모드: stdin 한 줄마다 JSON 한 줄 응답. 초기화는 첫 요청 때
# Get-SessionsJson 안에서 1회만 한다. 루프 진입 전에 미리 초기화하면
# 실패 시 5초 대기가 두 번 겹쳐 첫 조회 타임아웃(15초)을 다 태운다.
_PS_LOOP_SCRIPT = _PS_FUNCTION + r"""
while ($null -ne ($line = [Console]::In.ReadLine())) {
  [Console]::Out.WriteLine((Get-SessionsJson))
  [Console]::Out.Flush()
}
"""


@dataclass
class MediaSession:
    title: str
    artist: str
    playing: bool
    position_ms: int
    end_ms: int = 0
    # position_ms를 계산한 시점(PowerShell 쪽 epoch ms). 읽어오는 동안
    # 걸린 시간만큼 위치가 낡으므로, 사용할 때 경과분을 더해 보정한다.
    captured_epoch_ms: int = 0
    source_app: str = ""  # SourceAppUserModelId (어느 앱/브라우저 세션인지)

    def effective_position_ms(self, now_epoch_ms: int | None = None) -> int:
        """전송/큐/틱 지연을 보정한 현재 재생 위치."""
        if not self.playing or self.captured_epoch_ms <= 0:
            return self.position_ms
        if now_epoch_ms is None:
            now_epoch_ms = int(time.time() * 1000)
        elapsed = now_epoch_ms - self.captured_epoch_ms
        # 시계 이상 등으로 비정상적으로 큰 값이 나오면 보정하지 않는다.
        if elapsed <= 0 or elapsed > 10_000:
            return self.position_ms
        return self.position_ms + elapsed


def _session_from_dict(data) -> MediaSession | None:
    if not isinstance(data, dict):
        return None
    title = str(data.get("title") or "").strip()
    if not title:
        return None
    try:
        position = max(0, int(data.get("position_ms") or 0))
        end = max(0, int(data.get("end_ms") or 0))
        captured = max(0, int(data.get("now_ms") or 0))
    except (TypeError, ValueError):
        position, end, captured = 0, 0, 0
    return MediaSession(
        title=title,
        artist=str(data.get("artist") or "").strip(),
        playing=str(data.get("status") or "") == "Playing",
        position_ms=position,
        end_ms=end,
        captured_epoch_ms=captured,
        source_app=str(data.get("app_id") or data.get("source_app") or "").strip(),
    )


def parse_sessions_json(text: str) -> list[MediaSession] | None:
    """PowerShell 출력(세션 배열 JSON) 해석. (순수 함수)

    - 세션 목록이면 list (재생 없음이면 빈 list)
    - 조회 실패/깨진 출력이면 None (빈 목록과 구분해야 "재생이 멈췄다"와
      "읽기에 실패했다"를 다르게 처리할 수 있다)
    - 옛 단일 객체 형식도 받아준다.
    """
    raw = (text or "").strip()
    # PowerShell/콘솔 인코딩에 따라 첫 출력 앞에 BOM이 붙을 수 있다.
    while raw.startswith("\ufeff"):
        raw = raw[1:].lstrip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return None
    if isinstance(data, dict):
        if not data:
            return []  # 옛 형식의 "세션 없음"
        session = _session_from_dict(data)
        return [session] if session is not None else []
    if isinstance(data, list):
        sessions = []
        for item in data:
            session = _session_from_dict(item)
            if session is not None:
                sessions.append(session)
        return sessions
    return None


def parse_session_json(text: str) -> MediaSession | None:
    """단일 세션 해석 (호환용). 여러 개면 재생 중인 것을 우선한다."""
    sessions = parse_sessions_json(text)
    if not sessions:
        return None
    for session in sessions:
        if session.playing:
            return session
    return sessions[0]


def _pick_session(sessions: list[MediaSession] | None) -> MediaSession | None:
    if not sessions:
        return None
    for session in sessions:
        if session.playing:
            return session
    return sessions[0]


# None = 아직 확인 안 함, False = 사용 불가, tuple = (매니저 타입, 상태 타입)
_WINRT_CONTROL_CACHE = None


def _load_winrt_control():
    """pywinrt의 Windows.Media.Control 타입을 불러온다.

    패키지가 없거나 DLL 로드에 실패하면 False를 돌려줘 PowerShell
    폴백을 쓰게 한다. exe 빌드에서는 워크플로가 패키지를 설치하고
    PyInstaller --collect-all winrt로 함께 묶는다.
    """
    global _WINRT_CONTROL_CACHE
    if _WINRT_CONTROL_CACHE is not None:
        return _WINRT_CONTROL_CACHE or None
    if sys.platform != "win32":
        _WINRT_CONTROL_CACHE = False
        return None
    try:
        # Media.Control 호출은 다른 네임스페이스 타입을 투영한다:
        # 비동기 IAsyncOperation(Foundation), get_sessions()의
        # IVectorView(Foundation.Collections), playback_type 등
        # (Windows.Media), thumbnail(Windows.Storage.Streams).
        # 패키지가 없으면 import는 되고 호출 시점에야
        # ModuleNotFoundError가 나므로 여기서 함께 확인해
        # PowerShell 폴백으로 넘어가게 한다.
        import winrt.windows.foundation  # noqa: F401
        import winrt.windows.foundation.collections  # noqa: F401
        import winrt.windows.media  # noqa: F401
        import winrt.windows.storage.streams  # noqa: F401
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus,
        )
    except (ImportError, OSError):
        _WINRT_CONTROL_CACHE = False
        return None
    _WINRT_CONTROL_CACHE = (
        GlobalSystemMediaTransportControlsSessionManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus,
    )
    return _WINRT_CONTROL_CACHE


def media_backend_name() -> str:
    """현재 환경에서 쓸 GSMTC 백엔드 이름 (진단/self-check용)."""
    return "winrt" if _load_winrt_control() else "powershell"


def _duration_ms(value) -> int:
    """WinRT TimeSpan(timedelta로 투영됨)을 밀리초로 바꾼다."""
    try:
        if hasattr(value, "total_seconds"):
            return max(0, int(value.total_seconds() * 1000))
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def _datetime_epoch_ms(value) -> int:
    """WinRT DateTime(datetime으로 투영됨)을 epoch ms로 바꾼다."""
    if not isinstance(value, datetime):
        return 0
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    try:
        return int(value.timestamp() * 1000)
    except (OverflowError, OSError, ValueError):
        return 0


async def _read_winrt_sessions(manager_type, playback_status_type,
                               manager=None):
    """winrt 네이티브로 전체 세션을 읽는다. (매니저, 세션 목록) 반환.

    매니저는 재사용할 수 있게 함께 돌려준다. 세션 하나가 이상하거나
    메타데이터 조회가 멈춰도 그 세션만 건너뛰고 나머지는 계속 읽는다.
    """
    if manager is None:
        manager = await manager_type.request_async()
    if manager is None:
        return None, []
    sessions = []
    for session in manager.get_sessions():
        try:
            props = await asyncio.wait_for(
                session.try_get_media_properties_async(), timeout=1.5)
            title = str(getattr(props, "title", "") or "").strip()
            if not title:
                continue
            timeline = session.get_timeline_properties()
            playback = session.get_playback_info()
            status = getattr(playback, "playback_status", None)
            playing = (
                status == getattr(playback_status_type, "PLAYING", None)
                or str(status).endswith("PLAYING")
                or str(status) == "Playing"
            )
            position_ms = _duration_ms(getattr(timeline, "position", 0))
            captured_ms = int(time.time() * 1000)
            if playing:
                # position은 last_updated_time 시점 값이라, 그 뒤 지난
                # 시간만큼 더해야 현재 위치가 된다 (PowerShell 경로와 동일).
                updated_ms = _datetime_epoch_ms(
                    getattr(timeline, "last_updated_time", None))
                age_ms = captured_ms - updated_ms if updated_ms else 0
                if 0 < age_ms < 3_600_000:
                    position_ms += age_ms
            sessions.append(MediaSession(
                title=title,
                artist=str(getattr(props, "artist", "") or "").strip(),
                playing=playing,
                position_ms=position_ms,
                end_ms=_duration_ms(getattr(timeline, "end_time", 0)),
                captured_epoch_ms=captured_ms,
                source_app=str(
                    getattr(session, "source_app_user_model_id", "")
                    or "").strip(),
            ))
        except Exception:
            continue  # 세션 하나가 이상해도 나머지 세션은 계속 읽는다
    return manager, sessions


# 첫 조회는 PowerShell/.NET/WinRT 콜드 스타트(백신 검사 포함)가 겹쳐
# 오래 걸릴 수 있다. 짧은 타임아웃으로 죽이면 다시 띄우는 악순환이 된다.
FIRST_READ_TIMEOUT_SEC = 15.0
DEFAULT_READ_TIMEOUT_SEC = 5.0
# 조회가 계속 실패하면 프로세스를 매 폴링마다 새로 띄우지 않고 쉰다.
# 단, 백오프가 길면 그 동안 재생 위치 동기화가 끊겨 싱크가 어긋난 채
# 남으므로 상한을 짧게 둔다.
BACKOFF_BASE_SEC = 1.0
BACKOFF_MAX_SEC = 10.0
# 빈 줄(조회 실패) 응답이 연속되면 상주 프로세스가 wedged 상태일 수 있어
# 버리고 다음 조회에서 새로 띄운다.
EMPTY_LINE_RESTART_THRESHOLD = 2


def backoff_delay_sec(consecutive_failures: int) -> float:
    """연속 실패 횟수에 따른 재시도 대기 시간. (순수 함수)"""
    if consecutive_failures <= 0:
        return 0.0
    return min(BACKOFF_MAX_SEC,
               BACKOFF_BASE_SEC * (2 ** (consecutive_failures - 1)))


class WinRTMediaSessionReader:
    """pywinrt 네이티브 바인딩으로 GSMTC를 반복 조회한다.

    PowerShell 상주 프로세스의 콜드 스타트/인코딩/STA 교착 문제를 피한다.
    폴링 스레드 1개에서만 쓰는 것을 전제로 하되, 락으로 동시 호출도 막는다.
    이벤트 루프와 세션 매니저는 재사용하고, 실패하면 매니저를 버려 다음
    조회에서 새로 요청한다.
    """

    backend = "winrt"

    def __init__(self, manager_type=None, playback_status_type=None) -> None:
        if manager_type is None or playback_status_type is None:
            loaded = _load_winrt_control()
            if loaded is None:
                raise ImportError("winrt Windows.Media.Control unavailable")
            manager_type, playback_status_type = loaded
        self._manager_type = manager_type
        self._playback_status_type = playback_status_type
        self._manager = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()
        self._consecutive_failures = 0
        self._next_attempt_at = 0.0
        self.last_error = ""

    def _register_failure(self, kind: str, detail: str = "") -> None:
        self._consecutive_failures += 1
        self._next_attempt_at = (time.monotonic()
                                 + backoff_delay_sec(self._consecutive_failures))
        text = kind if not detail else f"{kind}: {detail}"
        self.last_error = " ".join(text.split())[:300]
        # 깨진 매니저를 계속 재사용하지 않는다.
        self._manager = None

    def read_all(self, timeout_sec: float = DEFAULT_READ_TIMEOUT_SEC
                 ) -> list[MediaSession] | None:
        """전체 미디어 세션 목록. 조회 실패면 None, 재생 없음이면 []."""
        with self._lock:
            if time.monotonic() < self._next_attempt_at:
                return None
            if self._loop is None or self._loop.is_closed():
                self._loop = asyncio.new_event_loop()
            try:
                self._manager, sessions = self._loop.run_until_complete(
                    asyncio.wait_for(
                        _read_winrt_sessions(
                            self._manager_type,
                            self._playback_status_type,
                            self._manager,
                        ),
                        timeout=timeout_sec,
                    ))
            except asyncio.TimeoutError:
                self._register_failure("winrt_timeout", f"{timeout_sec:.1f}s")
                return None
            except Exception as exc:
                self._register_failure(
                    "winrt_error", f"{type(exc).__name__}: {exc}")
                return None
            self._consecutive_failures = 0
            self._next_attempt_at = 0.0
            self.last_error = ""
            return sessions

    def read(self, timeout_sec: float = DEFAULT_READ_TIMEOUT_SEC
             ) -> MediaSession | None:
        """단일 세션 (호환용). 재생 중인 세션을 우선한다."""
        return _pick_session(self.read_all(timeout_sec=timeout_sec))

    def close(self) -> None:
        """이벤트 루프를 닫는다. 여러 번 불러도 안전하다."""
        with self._lock:
            self._manager = None
            loop, self._loop = self._loop, None
            if loop is not None and not loop.is_closed():
                loop.close()


def create_media_session_reader():
    """winrt가 있으면 네이티브, 없으면 PowerShell 폴백 리더를 만든다."""
    loaded = _load_winrt_control()
    if loaded is not None:
        return WinRTMediaSessionReader(*loaded)
    return MediaSessionReader()


def read_media_session(timeout_sec: float = 8.0) -> MediaSession | None:
    """현재 미디어 세션 1개. Windows 아니거나 실패하면 None."""
    if sys.platform != "win32":
        return None
    reader = create_media_session_reader()
    try:
        return reader.read(timeout_sec=timeout_sec)
    finally:
        reader.close()


class MediaSessionReader:
    """PowerShell 프로세스 1개를 상주시켜 GSMTC를 반복 조회한다.

    폴링마다 프로세스를 새로 띄우는 비용(.NET/WinRT 로드)을 없앤다.
    프로세스가 죽으면 다음 read()에서 한 번 다시 띄우고, 그래도 실패하면
    None을 돌려줘 창 제목 감지로 폴백한다. 스레드 1개에서만 쓰는 것을 전제로
    하되, 락으로 동시 호출도 막는다.
    """

    backend = "powershell"

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._proc_fresh = False  # 새로 띄운 프로세스의 첫 조회인지
        self._consecutive_failures = 0
        self._next_attempt_at = 0.0  # monotonic 기준, 백오프 종료 시각
        # 진단 표시용 마지막 실패 사유 (exit_code/timeout/empty_line/stderr 등).
        # 성공하면 비운다. 백오프 중에는 직전 사유를 유지한다.
        self.last_error = ""
        self._empty_line_failures = 0
        self._stderr_tail = ""

    def _set_error(self, kind: str, detail: str = "") -> None:
        text = kind if not detail else f"{kind}: {detail}"
        tail = " ".join((self._stderr_tail or "").split())[:200]
        if tail and tail not in text:
            text = f"{text} (stderr: {tail})"
        self.last_error = text[:300]

    def _collect_stderr(self, stream) -> None:
        """stderr 파이프가 차서 PowerShell이 막히지 않게 계속 비운다."""
        try:
            for line in stream:
                cleaned = " ".join(
                    str(line).lstrip("\ufeff").split())[:300]
                if cleaned:
                    self._stderr_tail = cleaned
        except (OSError, ValueError):
            pass

    def _drain_stderr_briefly(self, wait_sec: float = 0.2) -> None:
        """stderr 수집 스레드가 마지막 줄을 읽을 시간을 잠깐 준다.

        타임아웃 직후 바로 close()하면 단계 표시(gsmtc_stage)나 실패
        사유가 파이프에 남아 있어도 진단에 못 실린다.
        """
        # 이미 읽은 단계보다 최신 줄이 파이프에 있을 수 있어 일단 잠깐 쉰다.
        time.sleep(0.05)
        deadline = time.monotonic() + wait_sec
        while not self._stderr_tail and time.monotonic() < deadline:
            time.sleep(0.01)

    def _register_failure(self) -> None:
        self._consecutive_failures += 1
        self._next_attempt_at = (time.monotonic()
                                 + backoff_delay_sec(self._consecutive_failures))

    def _register_success(self) -> None:
        self._consecutive_failures = 0
        self._next_attempt_at = 0.0
        self._empty_line_failures = 0
        self._stderr_tail = ""
        self.last_error = ""

    def _ensure_proc(self) -> subprocess.Popen | None:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        if self._proc is not None:
            self.close()  # 죽은 프로세스의 파이프까지 정리
        if sys.platform != "win32":
            self.last_error = "unsupported_platform"
            return None
        try:
            # 인라인 -Command라 실행 정책 우회는 필요 없다.
            # -MTA: 기본 STA에서 WinRT 비동기 완료가 메시지 펌프에 묶여
            # Wait()가 타임아웃나는 교착을 피한다.
            # stderr는 버리지 않고 모아 진단에 쓴다 (_collect_stderr).
            self._proc = subprocess.Popen(
                ["powershell.exe", "-MTA", "-NoProfile", "-NonInteractive",
                 "-Command", _PS_LOOP_SCRIPT],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                errors="replace", bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._proc_fresh = True
            self._empty_line_failures = 0
            self._stderr_tail = ""
            stderr = getattr(self._proc, "stderr", None)
            if stderr is not None:
                threading.Thread(target=self._collect_stderr,
                                 args=(stderr,), daemon=True).start()
        except OSError as exc:
            self._proc = None
            self._set_error("spawn_error", str(exc))
        return self._proc

    def read_all(self, timeout_sec: float = DEFAULT_READ_TIMEOUT_SEC
                 ) -> list[MediaSession] | None:
        """전체 미디어 세션 목록. 조회 실패면 None, 재생 없음이면 []."""
        with self._lock:
            # 백오프 중이면 프로세스를 새로 띄우지 않고 바로 실패로 돌려준다.
            # (창 제목 감지 폴백은 그동안 계속 동작한다.)
            if time.monotonic() < self._next_attempt_at:
                return None
            proc = self._ensure_proc()
            if proc is None or proc.stdin is None or proc.stdout is None:
                if proc is not None:
                    self._set_error("pipe_closed")
                    self.close()
                if sys.platform == "win32":
                    self._register_failure()
                return None
            # 새로 띄운 프로세스의 첫 조회는 콜드 스타트를 감안해 넉넉히.
            if self._proc_fresh:
                timeout_sec = max(timeout_sec, FIRST_READ_TIMEOUT_SEC)
            try:
                proc.stdin.write("\n")
                proc.stdin.flush()
            except (OSError, ValueError) as exc:
                code = proc.poll()
                detail = (f"exit_code={code}" if code is not None
                          else str(exc))
                self._set_error("stdin_write_failed", detail)
                self.close()
                self._register_failure()
                return None
            # readline()에는 타임아웃이 없어, PowerShell이 WinRT 호출에서
            # 멈추면 폴링 스레드가 영영 막혀 GSMTC 감지가 죽는다.
            # 별도 스레드로 읽고 제한 시간을 넘기면 프로세스를 버린다.
            # (다음 read()에서 새로 띄운다.)
            result: list[str] = []

            def _read_line() -> None:
                try:
                    result.append(proc.stdout.readline())
                except (OSError, ValueError):
                    result.append("")

            reader = threading.Thread(target=_read_line, daemon=True)
            reader.start()
            reader.join(timeout_sec)
            if reader.is_alive():
                # close 전에 stderr(단계 표시/실패 사유)를 먼저 회수한다.
                self._drain_stderr_briefly()
                self._set_error("timeout", f"{timeout_sec:.1f}s")
                self.close()  # 죽이면 막힌 readline도 풀린다
                self._register_failure()
                return None
            self._proc_fresh = False
            line = result[0] if result else ""
            if not line:
                # EOF: 프로세스가 죽었으면 종료 코드를 진단에 남긴다.
                code = proc.poll()
                if code is None:
                    self._set_error("eof", "stdout closed")
                else:
                    self._set_error("exit_code", str(code))
                self.close()
                self._register_failure()
                return None
            sessions = parse_sessions_json(line)
            if sessions is None:
                if not line.strip().lstrip("\ufeff").strip():
                    # 빈 줄 = PowerShell 쪽 조회 실패 (사유는 stderr).
                    # stderr 수집 스레드가 아직 못 읽었을 수 있어 잠깐 기다린다.
                    self._empty_line_failures += 1
                    if not self._stderr_tail:
                        time.sleep(0.05)
                    self._set_error(
                        "empty_line",
                        f"연속 {self._empty_line_failures}회")
                    if (self._empty_line_failures
                            >= EMPTY_LINE_RESTART_THRESHOLD):
                        # wedged 상태로 보고 버린다. 다음 조회에서 새로 띄운다.
                        self.close()
                else:
                    self._empty_line_failures = 0
                    self._set_error("invalid_json",
                                    " ".join(line.split())[:120])
                self._register_failure()
            else:
                self._register_success()
            return sessions

    def read(self, timeout_sec: float = DEFAULT_READ_TIMEOUT_SEC
             ) -> MediaSession | None:
        """단일 세션 (호환용). 재생 중인 세션을 우선한다."""
        return _pick_session(self.read_all(timeout_sec=timeout_sec))

    def close(self) -> None:
        """프로세스를 끝내고 파이프까지 정리한다. 여러 번 불러도 안전하다.

        terminate만 하고 wait하지 않으면 좀비/핸들이 남고, 파이프를
        닫지 않으면 파일 디스크립터가 샌다. last_error는 진단 표시용이라
        여기서 지우지 않는다.
        """
        proc, self._proc = self._proc, None
        self._proc_fresh = False
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
                wait = getattr(proc, "wait", None)
                if callable(wait):
                    try:
                        wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        kill = getattr(proc, "kill", None)
                        if callable(kill):
                            try:
                                kill()
                            except OSError:
                                pass
                        try:
                            wait(timeout=2.0)
                        except (OSError, subprocess.TimeoutExpired):
                            pass
                    except OSError:
                        pass
        finally:
            for stream in (getattr(proc, "stdin", None),
                           getattr(proc, "stdout", None),
                           getattr(proc, "stderr", None)):
                close_stream = getattr(stream, "close", None)
                if callable(close_stream):
                    try:
                        close_stream()
                    except (OSError, ValueError):
                        pass
