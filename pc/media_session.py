"""Windows Media Session(GSMTC)에서 실제 재생 위치 읽기.

창 제목 감지는 곡 중간에 켜면 위치를 몰라 싱크가 어긋난다.
GSMTC(GlobalSystemMediaTransportControls)는 브라우저(YouTube Music),
Spotify 등이 등록하는 실제 재생 위치/상태를 제공한다.

중요: GetCurrentSession() 하나만 읽으면 안 된다. "현재 세션"은 보통
포커스된 창/최근 앱의 세션이라, 음악이 배경 탭·배경 창에서 재생 중이면
그 세션이 선택되지 않아 감지가 안 된다(음악 창을 포커스해야만 감지됨).
그래서 GetSessions()로 전체 세션을 읽어 재생 중인 세션을 고른다.

WinRT를 ctypes COM으로 직접 부르는 건 취약해서, Windows에 기본 포함된
PowerShell의 WinRT 프로젝션으로 읽는다. 폴링마다 PowerShell을 새로 띄우면
.NET/WinRT 로드 비용이 반복되므로, MediaSessionReader가 프로세스 1개를
상주시켜 stdin 한 줄 요청 → stdout 한 줄 JSON 응답으로 재사용한다.
실패하면 None을 돌려줘 호출 쪽이 창 제목 감지로 폴백한다. 외부 패키지는 필요 없다.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

_PS_FUNCTION = r"""
function Get-SessionsJson {
$ErrorActionPreference = 'Stop'
try {
  Add-Type -AssemblyName System.Runtime.WindowsRuntime
  $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() |
    Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
      $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
  function Await($task, $type) {
    $m = $asTaskGeneric.MakeGenericMethod($type)
    $net = $m.Invoke($null, @($task))
    $net.Wait(-1) | Out-Null
    $net.Result
  }
  [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime] | Out-Null
  $manager = Await ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager]::RequestAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager])
  $items = @()
  # 현재 세션 하나가 아니라 전체 세션을 읽는다. 배경 탭/창에서 재생 중인
  # 세션도 여기에 포함되므로 포커스 없이 감지할 수 있다.
  foreach ($session in $manager.GetSessions()) {
    try {
      $props = Await ($session.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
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
  return ''  # 조회 실패는 빈 목록(재생 없음)과 구분한다
}
}
"""
_PS_SCRIPT = _PS_FUNCTION + "\nGet-SessionsJson\n"
# 상주 모드: stdin 한 줄마다 JSON 한 줄 응답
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


def read_media_session(timeout_sec: float = 8.0) -> MediaSession | None:
    """현재 미디어 세션 1개. Windows 아니거나 실패하면 None."""
    if sys.platform != "win32":
        return None
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-Command", _PS_SCRIPT],
            capture_output=True, text=True, timeout=timeout_sec,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return parse_session_json(proc.stdout)


class MediaSessionReader:
    """PowerShell 프로세스 1개를 상주시켜 GSMTC를 반복 조회한다.

    폴링마다 프로세스를 새로 띄우는 비용(.NET/WinRT 로드)을 없앤다.
    프로세스가 죽으면 다음 read()에서 한 번 다시 띄우고, 그래도 실패하면
    None을 돌려줘 창 제목 감지로 폴백한다. 스레드 1개에서만 쓰는 것을 전제로
    하되, 락으로 동시 호출도 막는다.
    """

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def _ensure_proc(self) -> subprocess.Popen | None:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._proc = None
        if sys.platform != "win32":
            return None
        try:
            self._proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive",
                 "-ExecutionPolicy", "Bypass", "-Command", _PS_LOOP_SCRIPT],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError:
            self._proc = None
        return self._proc

    def read_all(self, timeout_sec: float = 5.0) -> list[MediaSession] | None:
        """전체 미디어 세션 목록. 조회 실패면 None, 재생 없음이면 []."""
        with self._lock:
            proc = self._ensure_proc()
            if proc is None or proc.stdin is None or proc.stdout is None:
                return None
            try:
                proc.stdin.write("\n")
                proc.stdin.flush()
            except (OSError, ValueError):
                self.close()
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
                self.close()  # 죽이면 막힌 readline도 풀린다
                return None
            line = result[0] if result else ""
            if not line:
                self.close()
                return None
            return parse_sessions_json(line)

    def read(self, timeout_sec: float = 5.0) -> MediaSession | None:
        """단일 세션 (호환용). 재생 중인 세션을 우선한다."""
        sessions = self.read_all(timeout_sec=timeout_sec)
        if not sessions:
            return None
        for session in sessions:
            if session.playing:
                return session
        return sessions[0]

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
