"""Windows Media Session(GSMTC)에서 실제 재생 위치 읽기.

창 제목 감지는 곡 중간에 켜면 위치를 몰라 싱크가 어긋난다.
GSMTC(GlobalSystemMediaTransportControls)는 브라우저(YouTube Music),
Spotify 등이 등록하는 실제 재생 위치/상태를 제공한다.

WinRT를 ctypes COM으로 직접 부르는 건 취약해서, Windows에 기본 포함된
PowerShell의 WinRT 프로젝션으로 읽는다. 실패하면 None을 돌려줘
호출 쪽이 창 제목 감지로 폴백한다. 외부 패키지는 필요 없다.
"""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass

_PS_SCRIPT = r"""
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
  $session = $manager.GetCurrentSession()
  if ($null -eq $session) { '{}'; exit 0 }
  $props = Await ($session.TryGetMediaPropertiesAsync()) ([Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties])
  $timeline = $session.GetTimelineProperties()
  $playback = $session.GetPlaybackInfo()
  $status = [string]$playback.PlaybackStatus
  $position = [double]$timeline.Position.TotalMilliseconds
  if ($status -eq 'Playing') {
    $age = ((Get-Date) - $timeline.LastUpdatedTime.LocalDateTime).TotalMilliseconds
    if ($age -gt 0 -and $age -lt 3600000) { $position += $age }
  }
  [pscustomobject]@{
    title = [string]$props.Title
    artist = [string]$props.Artist
    status = $status
    position_ms = [int]$position
    end_ms = [int]$timeline.EndTime.TotalMilliseconds
  } | ConvertTo-Json -Compress
} catch {
  '{}'
}
"""


@dataclass
class MediaSession:
    title: str
    artist: str
    playing: bool
    position_ms: int
    end_ms: int = 0


def parse_session_json(text: str) -> MediaSession | None:
    """PowerShell 출력 JSON 해석. 비었거나 제목 없으면 None. (순수 함수)"""
    try:
        data = json.loads((text or "").strip() or "{}")
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    title = str(data.get("title") or "").strip()
    if not title:
        return None
    try:
        position = max(0, int(data.get("position_ms") or 0))
        end = max(0, int(data.get("end_ms") or 0))
    except (TypeError, ValueError):
        position, end = 0, 0
    return MediaSession(
        title=title,
        artist=str(data.get("artist") or "").strip(),
        playing=str(data.get("status") or "") == "Playing",
        position_ms=position,
        end_ms=end,
    )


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
