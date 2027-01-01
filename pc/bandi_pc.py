#!/usr/bin/env python3
"""반디가사 PC - Windows 데스크톱 자막 오버레이.

표준 라이브러리만 사용한다 (tkinter + urllib + ctypes).
- 현재 곡 감지: Win32 창 제목 (Spotify / YouTube Music / VLC 등)
- 가사: LRCLIB 싱크 가사, 번역: Gemini (키 없으면 원문만)
- 화면 하단 항상-위 자막 띠: 원문 + 번역 (+발음), 드래그 이동, 클릭 통과

실행:  python bandi_pc.py     (자세한 사용법은 README.md)
"""

from __future__ import annotations

import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))

import detect as detect_mod
import media_session as media_mod
from lyrics_core import (
    DEFAULT_MODEL,
    LyricsCache,
    ResolvedLyrics,
    Track,
    TrackClock,
    default_data_dir,
    find_active_index,
    format_ms,
    load_lyrics,
    migrate_model,
)

COLOR_PRESETS = {
    "흰색": "#FFFFFF",
    "노랑": "#F5E28A",
    "하늘": "#B8D7FF",
    "연두": "#B7F0AD",
    "분홍": "#FFC2D4",
    "주황": "#FFC078",
    "회색": "#CCCCCC",
    "검정": "#000000",
}
# Android 기본 색: 원문 흰색, 번역 노랑(#F5E28A), 발음 하늘(#B8D7FF)
DEFAULT_CONFIG = {
    "api_key": "",
    "model": DEFAULT_MODEL,
    "show_pron": False,
    "click_through": False,
    "auto_detect": True,
    # 일반 YouTube 영상까지 감지할지. 기본은 끔 (노래 감상용이 아닌
    # 영상까지 가사를 찾으려 들 수 있어 사용자가 켠 경우에만).
    "detect_youtube": False,
    "autostart": False,       # 윈도우 시작 시 자동 실행 (HKCU Run 등록과 연동)
    "close_to_tray": False,   # 닫기(X) 시 종료 대신 시스템 트레이로 최소화
    "font_size": 16,
    "font_size_touched": False,
    "alpha": 0.85,
    "color_original": "흰색",
    "color_translation": "노랑",
    "color_pronunciation": "하늘",
    "sync_offset_ms": 0,
    "overlay_visible": True,
    "overlay_x": None,
    "overlay_bottom": None,
}

DETECT_INTERVAL_MS = 1200  # 창 제목 감지(백업 경로). 위치 싱크는 GSMTC가 담당
# GSMTC 실제 재생 위치 폴링. 구간 이동(seek)이 가사에 빨리 따라오도록
# 짧게 둔다. winrt 네이티브(없으면 상주 PowerShell) 조회라 가볍다.
MEDIA_POLL_SEC = 0.5
# GSMTC 실제 위치와 시계가 이만큼 벌어지면 교정한다. 예전 1.5초 기준은
# 감지 지연(최대 1.2초)으로 생긴 초기 오차를 그대로 남겨 곡 내내 틀어졌다.
# 0.5초 폴링이라 300ms 기준으로 좁혀도 위치 지터로 흔들리지 않는다.
MEDIA_DRIFT_THRESHOLD_MS = 300
TICK_INTERVAL_MS = 100  # 줄 전환 표시 지연을 줄인다 (값 바뀔 때만 갱신하므로 가볍다)
ABSENCE_PAUSE_SEC = 4.0  # 전용 플레이어 창이 사라진 지 이만큼 지나면 시계 정지+가사 숨김
# 브라우저 소스는 다른 탭/창을 보면 재생 중이어도 창 제목에서 곡이 사라진다.
# 제목 부재만으로 숨기지 않고, 곡이 끝난 뒤(마지막 가사 줄 + 여유)에 숨긴다.
BROWSER_SOURCES = frozenset({"youtube_music", "youtube"})
ABSENCE_END_GRACE_MS = 20_000
ABSENCE_UNKNOWN_END_CAP_SEC = 900.0  # 곡 길이를 모를 때 부재가 이만큼 길면 숨김
# 한쪽 신호(창 제목/GSMTC)가 최근 재생 중을 확인했으면, 다른 쪽 신호가
# 사라졌다는 이유만으로 숨기지 않는다.
PLAYING_SIGNAL_FRESH_SEC = 6.0
# GSMTC에서 현재 곡 세션이 사라진 뒤 이만큼 지나면 재생이 멈춘 것으로 본다.
# 다른 탭/창을 보면 세션이 목록에서 일시적으로 빠지거나 제목이 비는 일이
# 있어, 폴링 몇 회 누락만으로 숨기지 않도록 넉넉히 둔다.
# (일시정지 자체는 세션이 남아 있어 즉시 반영되므로 이 유예와 무관하다.)
GSMTC_ABSENT_GRACE_SEC = 10.0
# 오버레이 topmost 재고정 주기. 다른 앱(특히 테두리 없는 전체화면)을
# 클릭하면 overrideredirect 창이 topmost 계층에서 밀려 뒤로 가려질 수 있다.
TOPMOST_REPIN_INTERVAL_SEC = 2.0

# Windows 확장 창 스타일 (자막 오버레이 전용)
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080   # 작업 표시줄/Alt+Tab/작업 보기에 안 뜸
WS_EX_APPWINDOW = 0x00040000    # 작업 표시줄에 강제로 뜨게 함 (오버레이에선 제거)
WS_EX_TRANSPARENT = 0x00000020  # 클릭 통과
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000   # 클릭해도 포커스를 뺏지 않음 (드래그는 가능)

# 자막 띠는 배경 창 + 글자 창 2개로 나눈다.
# - 배경 창: 검은 띠만 있고 -alpha(투명도 슬라이더)가 여기에만 적용된다.
# - 글자 창: 배경색을 색상 키로 투명 처리(-transparentcolor)하고 알파는
#   건드리지 않아 글자가 항상 또렷하게 보인다. (한 창에 -alpha와
#   -transparentcolor를 같이 걸면 서로 덮어써서 분리해야 한다.)
# 색상 키는 검정에 가까운 색이라 글자 안티앨리어싱 가장자리가 어둡게
# 남아 밝은 배경에서도 글자가 읽히고, 검정 글자 프리셋(#000000)과도
# 겹치지 않아 검정 글자가 사라지지 않는다.
OVERLAY_BG_COLOR = "black"
OVERLAY_KEY_COLOR = "#010203"

# 제어 창 색상 (ttk clam 테마 기준)
UI_BG = "#EEF1F5"
UI_SURFACE = "#FFFFFF"
UI_TEXT = "#1F2430"
UI_MUTED = "#6B7280"
UI_ACCENT = "#3B82F6"
UI_ACCENT_DARK = "#2563EB"
UI_BORDER = "#D8DEE8"


def overlay_exstyle(style: int, click_through: bool) -> int:
    """오버레이 확장 스타일 계산: 항상 도구 창 + 레이어드 창, 클릭 통과만 토글.

    배경 창의 -alpha와 글자 창의 색상 키 투명은 둘 다 레이어드 창
    (WS_EX_LAYERED)이어야 동작하므로 클릭 통과 여부와 무관하게 유지한다.
    WS_EX_NOACTIVATE로 자막을 건드려도 제어 창 포커스(단축키)를 뺏지 않는다.
    """
    style = (style | WS_EX_TOOLWINDOW | WS_EX_LAYERED
             | WS_EX_NOACTIVATE) & ~WS_EX_APPWINDOW
    if click_through:
        style |= WS_EX_TRANSPARENT
    else:
        style &= ~WS_EX_TRANSPARENT
    return style


# Gemini API 키 발급/복사 페이지 (설정 화면 링크)
AI_STUDIO_API_KEY_URL = "https://aistudio.google.com/apikey"

# 윈도우 시작 시 자동 실행: HKCU Run 키에 이 이름으로 등록한다.
AUTOSTART_VALUE_NAME = "반디가사 PC"
AUTOSTART_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def bundled_icon_path() -> Path:
    """모바일 앱과 같은 아이콘(bandi.ico) 경로.

    exe(PyInstaller onefile)에서는 --add-data로 넣은 파일이 _MEIPASS 아래
    풀리고, 소스 실행에서는 이 파일 옆 pc/bandi.ico를 쓴다.
    """
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / "bandi.ico"
    return Path(__file__).resolve().parent / "bandi.ico"


def autostart_command(executable: str, script_path: str, frozen: bool) -> str:
    """HKCU Run에 등록할 실행 명령. (순수 함수)

    exe로 빌드된 경우 실행 파일 자체를, 소스 실행이면 파이썬 인터프리터에
    스크립트 경로를 넘긴다. 공백 있는 경로가 깨지지 않게 항상 따옴표로 감싼다.
    """
    if frozen:
        return f'"{executable}"'
    return f'"{executable}" "{script_path}"'


def _current_autostart_command() -> str:
    return autostart_command(sys.executable, str(Path(__file__).resolve()),
                             bool(getattr(sys, "frozen", False)))


def autostart_registered() -> bool | None:
    """자동 실행이 레지스트리에 등록돼 있는지. 확인 불가(비Windows 등)면 None."""
    if sys.platform != "win32":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY) as key:
            winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return None


def set_autostart(enabled: bool) -> bool:
    """HKCU Run 등록/해제. 성공하면 True. (관리자 권한 불필요)"""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY) as key:
            if enabled:
                winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ,
                                  _current_autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def close_action(close_to_tray: bool, tray_available: bool) -> str:
    """닫기(X) 버튼 동작: "tray"(트레이로 숨김) / "quit"(종료). (순수 함수)

    트레이 아이콘을 만들 수 없는 환경에서는 숨기면 다시 열 방법이 없으므로
    종료로 폴백한다.
    """
    return "tray" if close_to_tray and tray_available else "quit"


# 트레이 콜백 lparam(마우스 메시지) → 실행할 명령. (순수 함수)
TRAY_MESSAGE_COMMANDS = {
    0x0203: "open",   # WM_LBUTTONDBLCLK
    0x0205: "menu",   # WM_RBUTTONUP
}


def tray_message_command(lparam: int) -> str | None:
    return TRAY_MESSAGE_COMMANDS.get(int(lparam))


class TrayIcon:
    """시스템 트레이 아이콘 (ctypes Shell_NotifyIcon, 외부 패키지 없음).

    숨은 Tk 창의 WNDPROC를 서브클래싱해 콜백(더블클릭/우클릭)을 받는다.
    WNDPROC 안에서는 Tk도, 메뉴(TrackPopupMenu 모달 루프)도 건드리지 않고
    순수 Python 큐에 명령만 넣는다. 실제 실행은 메인 루프의 poll()이 한다.
    (WNDPROC 안에서 root.after/TrackPopupMenu를 부르면 Tk 재진입으로
    다시 열 때 앱이 튕길 수 있다.)
    - 더블클릭: on_open
    - 우클릭 메뉴: 열기(on_open) / 종료(on_quit)
    """

    _WM_TRAYICON = 0x0400 + 1  # WM_APP + 1
    _MENU_OPEN = 1
    _MENU_QUIT = 2

    def __init__(self, root: tk.Tk, icon_path: Path, on_open, on_quit):
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self.root = root
        self.on_open = on_open
        self.on_quit = on_quit
        self._removed = False
        self._commands: queue.Queue = queue.Queue()
        self._own_icon = False

        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        self._user32 = user32
        self._shell32 = shell32

        class NOTIFYICONDATAW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT),
                ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT),
                ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128),
                ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD),
                ("szInfo", wintypes.WCHAR * 256),
                ("uTimeoutOrVersion", wintypes.UINT),
                ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD),
                ("guidItem", ctypes.c_byte * 16),
                ("hBalloonIcon", wintypes.HICON),
            ]

        self._nid_type = NOTIFYICONDATAW
        self._declare_signatures()

        # 콜백을 받을 숨은 창. 제어 창을 서브클래싱하면 Tk 동작과 얽히므로 분리.
        self._window = tk.Toplevel(root)
        self._window.withdraw()
        self._window.update_idletasks()
        hwnd = user32.GetParent(self._window.winfo_id()) or self._window.winfo_id()
        self._hwnd = hwnd

        wndproc_type = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
            wintypes.WPARAM, wintypes.LPARAM)
        self._wndproc = wndproc_type(self._on_message)  # 참조 유지 필수
        get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        self._set_long = set_long
        get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        get_long.restype = ctypes.c_ssize_t
        set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_long.restype = ctypes.c_ssize_t
        self._orig_wndproc = get_long(hwnd, -4)  # GWLP_WNDPROC
        if not self._orig_wndproc:
            # 원래 WNDPROC를 못 읽으면 체이닝이 불가능해 서브클래싱하면 안 된다.
            self._window.destroy()
            raise OSError("트레이 콜백 창을 준비할 수 없어요.")
        set_long(hwnd, -4, ctypes.cast(self._wndproc, ctypes.c_void_p).value)

        # 탐색기 재시작 시 트레이 아이콘이 사라지므로 다시 등록한다.
        self._taskbar_created_msg = user32.RegisterWindowMessageW("TaskbarCreated")

        try:
            self._hicon = self._load_icon(icon_path)
            if not self._add_icon():
                raise OSError("트레이 아이콘을 등록할 수 없어요.")
        except Exception:
            # 서브클래싱을 원복하지 않고 빠져나가면 죽은 콜백이 남는다.
            self.remove()
            raise

    def _declare_signatures(self) -> None:
        """64비트 핸들이 32비트로 잘리지 않게 모든 Win32 API 타입을 명시한다."""
        ctypes = self._ctypes
        from ctypes import wintypes
        user32, shell32 = self._user32, self._shell32
        void_p, uint, int_ = ctypes.c_void_p, ctypes.c_uint, ctypes.c_int
        signatures = [
            (user32.GetParent, [void_p], void_p),
            (user32.CallWindowProcW,
             [ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
              wintypes.WPARAM, wintypes.LPARAM], ctypes.c_ssize_t),
            (user32.RegisterWindowMessageW, [ctypes.c_wchar_p], uint),
            (user32.LoadImageW,
             [void_p, ctypes.c_wchar_p, uint, int_, int_, uint], void_p),
            (user32.LoadIconW, [void_p, void_p], void_p),
            (user32.DestroyIcon, [void_p], wintypes.BOOL),
            (user32.CreatePopupMenu, [], void_p),
            (user32.AppendMenuW,
             [void_p, uint, ctypes.c_size_t, ctypes.c_wchar_p], wintypes.BOOL),
            (user32.GetCursorPos, [ctypes.POINTER(wintypes.POINT)], wintypes.BOOL),
            (user32.SetForegroundWindow, [void_p], wintypes.BOOL),
            (user32.TrackPopupMenu,
             [void_p, uint, int_, int_, int_, void_p, void_p], int_),
            (user32.PostMessageW,
             [void_p, uint, ctypes.c_size_t, ctypes.c_ssize_t], wintypes.BOOL),
            (user32.DestroyMenu, [void_p], wintypes.BOOL),
            (shell32.Shell_NotifyIconW,
             [uint, ctypes.POINTER(self._nid_type)], wintypes.BOOL),
        ]
        for func, argtypes, restype in signatures:
            func.argtypes = argtypes
            func.restype = restype

    def _load_icon(self, icon_path: Path):
        ctypes = self._ctypes
        user32 = self._user32
        # IMAGE_ICON=1, LR_LOADFROMFILE=0x10, LR_DEFAULTSIZE=0x40
        hicon = user32.LoadImageW(None, str(icon_path), 1, 0, 0, 0x10 | 0x40)
        self._own_icon = bool(hicon)  # 파일에서 읽은 아이콘만 DestroyIcon 대상
        if not hicon:  # 아이콘 파일이 없으면 기본(공유) 아이콘으로 폴백
            hicon = user32.LoadIconW(None, ctypes.c_void_p(32512))  # IDI_APPLICATION
        return hicon

    def _notify_data(self):
        nid = self._nid_type()
        nid.cbSize = self._ctypes.sizeof(nid)
        nid.hWnd = self._hwnd
        nid.uID = 1
        nid.uFlags = 0x01 | 0x02 | 0x04  # NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = self._WM_TRAYICON
        nid.hIcon = self._hicon
        nid.szTip = "반디가사 PC"
        return nid

    def _add_icon(self) -> bool:
        # NIM_ADD = 0
        return bool(self._shell32.Shell_NotifyIconW(
            0, self._ctypes.byref(self._notify_data())))

    def _on_message(self, hwnd, msg, wparam, lparam):
        # WNDPROC 안에서는 큐에 넣기만 한다. Tk/메뉴를 여기서 건드리면
        # Tk 메시지 처리와 재진입해 다시 열 때 튕길 수 있다.
        try:
            if msg == self._WM_TRAYICON:
                command = tray_message_command(lparam)
                if command:
                    self._commands.put_nowait(command)
                return 0
            if msg == self._taskbar_created_msg and not self._removed:
                self._commands.put_nowait("readd")
                return 0
        except Exception:
            pass
        return self._user32.CallWindowProcW(
            self._orig_wndproc, hwnd, msg, wparam, lparam)

    def poll(self) -> None:
        """메인 루프(_tick)에서 큐에 쌓인 트레이 명령을 실행한다."""
        while True:
            try:
                command = self._commands.get_nowait()
            except queue.Empty:
                return
            if self._removed:
                continue
            if command == "open":
                self.on_open()
            elif command == "menu":
                self._show_menu()
            elif command == "readd":
                self._add_icon()

    def _show_menu(self) -> None:
        user32 = self._user32
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        chosen = 0
        try:
            # MF_STRING = 0
            user32.AppendMenuW(menu, 0, self._MENU_OPEN, "열기")
            user32.AppendMenuW(menu, 0, self._MENU_QUIT, "종료")
            point = self._ctypes.wintypes.POINT()
            user32.GetCursorPos(self._ctypes.byref(point))
            # 메뉴가 포커스를 잃으면 닫히도록 먼저 포그라운드로 올린다.
            user32.SetForegroundWindow(self._hwnd)
            # TPM_RIGHTBUTTON=0x2 | TPM_RETURNCMD=0x100
            chosen = user32.TrackPopupMenu(
                menu, 0x2 | 0x100, point.x, point.y, 0, self._hwnd, None)
            user32.PostMessageW(self._hwnd, 0, 0, 0)  # WM_NULL (메뉴 닫힘 정리)
        finally:
            user32.DestroyMenu(menu)
        # poll()은 이미 메인 루프 안이라 바로 실행해도 된다.
        if chosen == self._MENU_OPEN:
            self.on_open()
        elif chosen == self._MENU_QUIT:
            self.on_quit()

    def remove(self) -> None:
        if self._removed:
            return
        self._removed = True
        try:
            # NIM_DELETE = 2
            self._shell32.Shell_NotifyIconW(
                2, self._ctypes.byref(self._notify_data()))
        except Exception:
            pass
        restored = False
        try:
            restored = bool(self._set_long(self._hwnd, -4, self._orig_wndproc))
        except Exception:
            pass
        try:
            if self._own_icon and getattr(self, "_hicon", None):
                self._user32.DestroyIcon(self._hicon)
        except Exception:
            pass
        if restored:
            # 원복에 실패하면 콜백 참조가 살아 있어야 하므로 창을 남긴다.
            # (죽은 콜백으로 메시지가 가면 즉시 크래시)
            try:
                self._window.destroy()
            except Exception:
                pass


def clamp_alpha(value) -> float:
    """배경 투명도(불투명도) 값을 0.0~1.0으로 제한한다. 글자에는 적용 안 함."""
    try:
        alpha = float(value)
    except (TypeError, ValueError):
        return float(DEFAULT_CONFIG["alpha"])
    return max(0.0, min(1.0, alpha))


# 배경 알파가 정확히 0이면 Windows 레이어드 창이 클릭을 아래 창으로
# 통과시켜 버려, 글자 창의 투명 영역과 함께 드래그할 곳이 글자 픽셀뿐이
# 된다. 눈에 거의 안 보이는 1%는 남겨 배경 띠 전체로 드래그할 수 있게 한다.
MIN_BG_HIT_ALPHA = 0.01


def effective_bg_alpha(value) -> float:
    """실제로 배경 창에 거는 알파. 0이어도 클릭(드래그)은 받게 최소값을 둔다."""
    return max(MIN_BG_HIT_ALPHA, clamp_alpha(value))


def clamp_overlay_position(x: int, bottom: int, width: int, height: int,
                           screen_w: int, screen_h: int,
                           origin_x: int = 0, origin_y: int = 0) -> tuple[int, int]:
    """자막 띠 위치를 화면 범위 안으로 제한한다. (x, 아래쪽 y)

    origin은 가상 화면(모든 모니터를 합친 영역)의 왼쪽 위 좌표다.
    보조 모니터가 주 모니터 왼쪽/위에 있으면 음수가 될 수 있어,
    주 모니터 기준(0,0)으로 제한하면 옆 모니터로 드래그해 넘길 수 없다.
    """
    return (max(origin_x, min(int(x), origin_x + max(0, screen_w - width))),
            max(origin_y + height, min(int(bottom), origin_y + screen_h)))


def enable_dpi_awareness() -> None:
    """모니터별 DPI 배율이 달라도 좌표계가 어긋나지 않게 한다 (Tk 생성 전)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def move_window_win32(win, x: int, y: int, width: int, height: int) -> bool:
    """geometry 문자열 대신 SetWindowPos로 배치한다.

    음수 좌표를 geometry로 넘기면(+-500) Tk가 오른쪽 끝 기준 오프셋으로
    해석해 보조 모니터로 넘길 때 주 모니터로 튀는 문제가 있다.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = user32.GetAncestor(win.winfo_id(), 2)  # GA_ROOT
        if not hwnd:
            return False
        # SWP_NOZORDER | SWP_NOACTIVATE
        return bool(user32.SetWindowPos(hwnd, 0, int(x), int(y),
                                        int(width), int(height), 0x0004 | 0x0010))
    except Exception:
        return False


def virtual_screen_bounds(fallback_w: int, fallback_h: int) -> tuple[int, int, int, int]:
    """가상 화면 (origin_x, origin_y, 너비, 높이). 실패하면 주 모니터 기준."""
    if sys.platform == "win32":
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.GetSystemMetrics.argtypes = [ctypes.c_int]
            user32.GetSystemMetrics.restype = ctypes.c_int
            # SM_XVIRTUALSCREEN=76, SM_YVIRTUALSCREEN=77,
            # SM_CXVIRTUALSCREEN=78, SM_CYVIRTUALSCREEN=79
            origin_x = user32.GetSystemMetrics(76)
            origin_y = user32.GetSystemMetrics(77)
            width = user32.GetSystemMetrics(78)
            height = user32.GetSystemMetrics(79)
            if width > 0 and height > 0:
                return origin_x, origin_y, width, height
        except Exception:
            pass
    return 0, 0, fallback_w, fallback_h


def load_config(path: Path) -> dict:
    config = dict(DEFAULT_CONFIG)
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            config.update({k: v for k, v in saved.items() if k in DEFAULT_CONFIG})
    except (OSError, json.JSONDecodeError, ValueError):
        pass
    config["model"] = migrate_model(str(config.get("model") or ""))
    config["overlay_visible"] = bool(config.get("overlay_visible", True))
    config["alpha"] = clamp_alpha(config.get("alpha"))
    # 옛 기본 크기(22)는 너무 크다는 피드백으로 새 기본값 16으로 한 번만 낮춘다.
    # 사용자가 직접 바꾼 크기는 font_size_touched가 저장돼 있어 유지된다.
    if not config.get("font_size_touched") and config.get("font_size") == 22:
        config["font_size"] = DEFAULT_CONFIG["font_size"]
    try:
        config["font_size"] = max(10, min(32, int(config["font_size"])))
    except (TypeError, ValueError):
        config["font_size"] = DEFAULT_CONFIG["font_size"]
    return config


# 도트(픽셀) 글씨체 후보: Windows 기본 비트맵 폰트 돋움체/굴림체 우선.
# 돋움체(DotumChe)는 도트 매트릭스 산세리프라 자막 가독성이 가장 좋다.
DOT_FONT_CANDIDATES = (
    "DotumChe", "돋움체", "GulimChe", "굴림체", "GungsuhChe", "궁서체",
    "Courier New", "Consolas",
)


def pick_dot_font(families) -> str:
    available = set(families)
    for name in DOT_FONT_CANDIDATES:
        if name in available:
            return name
    return "TkFixedFont"


def should_seek_to_session(clock_raw_ms: int, session_position_ms: int,
                           awaiting_sync: bool) -> bool:
    """GSMTC 실제 위치로 시계를 교정할지.

    창 제목 감지로 시작한 곡은 시작 위치를 모르므로(감지 지연만큼 어긋남)
    첫 GSMTC 세션에서는 차이 크기와 무관하게 무조건 맞춘다.
    """
    if awaiting_sync:
        return True
    return abs(clock_raw_ms - session_position_ms) > MEDIA_DRIFT_THRESHOLD_MS


def session_action(playing: bool, is_same_track: bool) -> str:
    """GSMTC 세션을 어떻게 반영할지: "start" / "update" / "ignore".

    일시정지된 다른 곡 세션(다른 탭/앱에 남아 있는 세션 등)이 현재 곡을
    가로채면, 시계가 멈춘 채 창 제목 감지로도 재개되지 않아 자동 감지가
    죽은 것처럼 보인다. 그래서 일시정지 세션은 같은 곡일 때만 반영한다.
    """
    if is_same_track:
        return "update"
    return "start" if playing else "ignore"


def session_track(session) -> Track:
    """GSMTC 세션을 Track으로 변환한다."""
    from lyrics_core import clean_artist_name, clean_track_title
    return Track(title=clean_track_title(session.title),
                 artist=clean_artist_name(session.artist),
                 duration_sec=session.end_ms // 1000, source="media_session")


def choose_media_session(sessions, current: Track | None):
    """전체 GSMTC 세션 중 반영할 세션 1개 선택. 없으면 None.

    - 재생 중인 세션이 있으면 그걸 고른다. 배경 탭/창에서 재생 중이어도
      전체 세션 목록에는 들어 있으므로 포커스 없이 감지된다.
    - 현재 곡이 재생 중이면 다른 재생 세션보다 현재 곡을 유지한다
      (다른 앱이 재생을 시작했다고 가사가 갑자기 바뀌지 않게).
    - 재생 중인 게 없으면 현재 곡의 일시정지 세션을 골라 정지를 반영한다.
      일시정지된 다른 곡 세션은 고르지 않는다 (현재 곡 가로채기 방지).
    """
    if not sessions:
        return None
    playing = [s for s in sessions if s.playing and session_track(s).title]
    for session in playing:
        if same_track(current, session_track(session)):
            return session
    if playing:
        return playing[0]
    for session in sessions:
        if not session.playing and same_track(current, session_track(session)):
            return session
    return None


def title_resume_allowed(source: str) -> bool:
    """창 제목 감지만으로 일시정지된 시계를 재개해도 되는지.

    YouTube Music 탭 제목은 일시정지/정지해도 곡 제목 그대로라 재생 중이라는
    증거가 못 된다. 이걸로 재개하면 노래를 멈춰도 가사가 계속 나온다.
    일반 YouTube도 마찬가지다. Spotify처럼 일시정지 시 제목이 바뀌는
    소스만 제목을 증거로 쓴다.
    """
    return source not in BROWSER_SOURCES


def absence_should_hide(source: str, position_ms: int, end_ms: int,
                        absence_sec: float) -> bool:
    """감지 창이 사라졌을 때 가사를 숨길지. (순수 함수)

    브라우저(YouTube Music/YouTube)는 다른 탭을 보거나 창을 가리면
    재생 중이어도 창 제목에서 곡이 사라진다. 부재만으로 숨기면
    "다른 창을 봤더니 가사가 숨겨지는" 문제가 생기므로, 곡이 끝난
    시점(길이 또는 마지막 가사 줄 + 여유)을 지나야 숨긴다.
    전용 플레이어는 창을 닫으면 재생도 멈추므로 부재 유예 뒤 숨긴다.
    GSMTC로 시작한 곡(media_session)도 브라우저 세션일 수 있어 같은
    기준을 쓴다. 정지/일시정지 판단은 GSMTC 보고가 담당한다.
    """
    if source in BROWSER_SOURCES or source == "media_session":
        if end_ms > 0:
            return position_ms >= end_ms + ABSENCE_END_GRACE_MS
        return absence_sec > ABSENCE_UNKNOWN_END_CAP_SEC
    return absence_sec > ABSENCE_PAUSE_SEC


def idle_detection_should_hide(source: str) -> bool:
    """일시정지/대기 창 제목만으로 가사를 숨길지. (순수 함수)

    Spotify처럼 일시정지 시 제목이 바뀌는 전용 플레이어는 강한 신호지만,
    브라우저의 홈/대기 제목은 다른 탭에서 재생 중인 곡과 무관하게
    나타날 수 있어 숨김 근거로 쓰지 않는다.
    """
    return source not in BROWSER_SOURCES


def playing_signal_fresh(last_playing_at: float, now: float) -> bool:
    """재생 중 확인 신호가 아직 신선한지. (순수 함수)"""
    return last_playing_at > 0 and now - last_playing_at <= PLAYING_SIGNAL_FRESH_SEC


def gsmtc_absent_action(seen_for_track: bool, absent_sec: float | None,
                        title_signal_fresh: bool) -> str:
    """현재 곡 GSMTC 세션이 없을 때 할 일: "ignore" / "freeze" / "hide".

    세션이 사라졌거나 일시정지 세션만 남았으면, 숨김 유예가 끝날 때까지
    기다리지 말고 시계부터 멈춘다. 안 그러면 노래를 멈춰도 유예 시간
    내내 자막이 계속 진행된다. 재생이 다시 확인되면 GSMTC 위치로
    교정하며 재개하므로, 세션이 일시적으로 빠진 경우에도 싱크는 복구된다.
    창 제목이 재생 증거가 되는 소스(Spotify 등)가 최근 재생을 확인했으면
    신호가 엇갈리는 상태라 건드리지 않는다. 브라우저 제목은 멈춰도
    그대로라 이 증거로 쓰지 않는다(title_resume_allowed 참고).
    """
    if not seen_for_track or title_signal_fresh:
        return "ignore"
    if absent_sec is not None and absent_sec >= GSMTC_ABSENT_GRACE_SEC:
        return "hide"
    return "freeze"


def media_diagnosis(sessions, error: str = "") -> str:
    """GSMTC 조회 결과 진단 한 줄. (순수 함수)

    sessions가 None이면 조회 자체가 실패한 것이라, 창 제목 감지로만
    동작 중이라는 뜻이다. 이 경우 일반 YouTube처럼 창 제목 규칙에서
    제외된 소스는 재생 중이어도 감지가 안 되므로, 그 사실을 드러낸다.
    error(exit_code/timeout/empty_line/stderr 등)가 있으면 함께 보여줘
    왜 실패했는지 바로 알 수 있게 한다.
    """
    if sessions is None:
        reason = " ".join(str(error or "").split())[:200]
        detail = f" ({reason})" if reason else ""
        return (f"미디어 세션(GSMTC) 조회 실패{detail} — "
                "창 제목 감지로만 동작 중이에요. "
                "이 상태에서는 일반 YouTube 영상이 감지되지 않아요")
    if not sessions:
        return "미디어 세션 없음 — 재생 중인 앱이 세션을 등록하지 않았어요"
    playing = [s for s in sessions if s.playing]
    if playing:
        first = playing[0]
        return f"미디어 세션 감지: 재생 중 {len(playing)}개 — {first.title}"
    return (f"미디어 세션 {len(sessions)}개 있지만 재생 중인 게 없어요 "
            f"(예: {sessions[0].title})")


def _norm_track_part(text: str) -> str:
    """곡/아티스트 비교용 정규화: 대소문자·공백·구두점 차이를 없앤다."""
    return "".join(ch for ch in (text or "").casefold() if ch.isalnum())


def same_track(a: Track | None, b: Track | None) -> bool:
    """소스가 달라도 같은 곡인지 (GSMTC vs 창 제목 감지 충돌 방지).

    창 제목 파싱은 '곡 - 아티스트' 형태에서 아티스트/곡이 뒤집힐 수 있고,
    GSMTC는 정확한 곡/아티스트를 따로 준다. 뒤집힌 경우를 같은 곡으로
    인정하지 않으면 두 감지 경로가 번갈아 곡을 재시작해, 번역이 계속
    처음부터 다시 돌고 시계가 리셋돼 싱크가 다른 구간을 가리킨다.
    """
    if a is None or b is None:
        return False
    at, bt = _norm_track_part(a.title), _norm_track_part(b.title)
    aa, ba = _norm_track_part(a.artist), _norm_track_part(b.artist)
    if not at or not bt:
        return False
    if at == bt:
        return not aa or not ba or aa == ba or aa in ba or ba in aa
    # 아티스트/곡이 뒤집혀 파싱된 경우
    if aa and ba and at == ba and aa == bt:
        return True
    # 한쪽은 곡만, 다른 쪽은 '아티스트+곡'이 제목에 붙은 경우 등
    return bool(aa and ba and at + aa == bt + ba)


def window_detection_should_start(current_source: str | None,
                                  gsmtc_playing_fresh: bool,
                                  is_same: bool) -> bool:
    """창 제목 감지가 곡을 새로 시작해도 되는지. (순수 함수)

    GSMTC가 지금 곡의 재생을 최근 확인했으면 창 제목의 다른 곡 판정으로
    재시작하지 않는다. 실제 곡 변경은 GSMTC가 0.5초 폴링으로 먼저 잡고,
    GSMTC가 죽으면 신선도가 만료돼 창 제목이 다시 주도권을 갖는다.
    """
    if is_same:
        return False
    if current_source == "media_session" and gsmtc_playing_fresh:
        return False
    return True


class BandiPC:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.data_dir = default_data_dir()
        self.config_path = self.data_dir / "config.json"
        self.config = load_config(self.config_path)
        self.cache = LyricsCache(self.data_dir / "cache")

        self.track: Track | None = None
        self.lines = []
        self.status_note = ""
        self.clock = TrackClock()
        self.clock.offset_ms = int(self.config["sync_offset_ms"])
        self.generation = 0
        self._pron_attempted_key = ""  # 발음 재번역을 곡당 한 번만 시도
        self.manual_override = False
        # 창 제목 감지로 시작해 실제 위치를 아직 모르는 상태인지.
        # 첫 GSMTC 세션이 오면 무조건 그 위치로 맞춘다.
        self._awaiting_position_sync = False
        self._media_wake = threading.Event()  # 새 곡 감지 시 GSMTC 즉시 조회
        self.paused_by_source = False
        self.paused_by_absence = False
        self._manual_paused = False  # Space 수동 일시정지는 자동 재개로 풀지 않는다
        self._last_gsmtc_pause_at = 0.0  # GSMTC 일시정지 보고 시각 (monotonic)
        # 현재 곡을 GSMTC로 본 적이 있는지. 본 적 있으면 세션이 사라지는 것을
        # "재생 멈춤"으로 판단할 수 있고, 본 적 없으면(창 제목 폴백) 판단하지 않는다.
        self._gsmtc_seen_for_track = False
        self._gsmtc_absent_since: float | None = None  # 현재 곡 세션이 사라진 시각
        # 각 신호가 마지막으로 "재생 중"을 확인한 시각 (monotonic).
        # 한쪽이 최근 재생을 확인했으면 다른 쪽 부재만으로 숨기지 않는다.
        self._last_title_playing_at = 0.0
        self._last_gsmtc_playing_at = 0.0
        self.last_seen_at = 0.0
        self._last_topmost_at = 0.0  # 오버레이 topmost 재고정 시각 (monotonic)
        self.last_line_index = -2  # 강제 갱신용 센티넬
        self._last_position_text = None  # UI 틱에서 값 바뀔 때만 갱신
        self.result_queue: queue.Queue = queue.Queue()

        families = set(tkfont.families(root))
        self.font_family = "Malgun Gothic" if "Malgun Gothic" in families else "TkDefaultFont"
        self.overlay_font_family = pick_dot_font(families)
        self.song_detected = False  # 곡이 감지될 때만 자막 띠를 보여준다
        # 감지 진단 표시용: 창 제목 경로와 GSMTC 경로의 최근 결과.
        self._window_diagnosis = ""
        self._media_diagnosis = ""
        self._diagnosis_shown = ""

        self._build_control_window()
        self._build_overlay()
        self._apply_settings()
        self._refresh_overlay_visibility()  # 시작 시 곡이 없으면 숨김
        self._set_status(self._initial_status())

        self.media_queue: queue.Queue = queue.Queue()
        # winrt 네이티브 우선, 패키지가 없으면 PowerShell 폴백.
        self.media_reader = media_mod.create_media_session_reader()
        # 폴링 스레드는 여기서 딱 1개만 만든다. (_tick에서 만들면 0.2초마다 늘어남)
        threading.Thread(target=self._media_poll_loop, daemon=True,
                         name="media-poll").start()
        self.root.after(TICK_INTERVAL_MS, self._tick)
        self.root.after(0, self._poll_detection)  # 첫 감지는 바로 (초기 지연 제거)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.tray: TrayIcon | None = None
        self._apply_window_icon()
        if self.config.get("close_to_tray"):
            self._ensure_tray()
        if self.config.get("autostart"):
            # exe를 옮긴 경우에도 현재 경로로 다시 등록해 자가 복구한다.
            set_autostart(True)

    # ------------------------------------------------------------------ 설정
    @property
    def api_key(self) -> str:
        # 환경변수가 설정 파일보다 우선한다.
        return os.environ.get("GEMINI_API_KEY", "").strip() or str(self.config["api_key"]).strip()

    def _save_config(self) -> None:
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self.config_path.write_text(
                json.dumps(self.config, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def _initial_status(self) -> str:
        if not self.config.get("auto_detect", True):
            return "자동 감지가 꺼져 있어요. '자동 감지 켜기'를 체크하세요."
        if sys.platform != "win32":
            return "자동 감지는 Windows에서만 동작해요."
        if not self.api_key:
            return "곡을 감지하면 원문 가사를 표시해요. 번역을 원하면 Gemini API 키를 넣어주세요."
        return "재생 중인 곡을 감지하는 중… (음악 창을 포커스하지 않아도 돼요)"

    # ------------------------------------------------------------- 제어 창
    def _apply_theme(self) -> None:
        """제어 창 ttk 스타일 정리 (clam 테마라야 색상이 실제로 먹는다)."""
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        family = self.font_family
        style.configure(".", font=(family, 10), foreground=UI_TEXT, background=UI_BG)
        style.configure("TFrame", background=UI_BG)
        style.configure("TLabel", background=UI_BG, foreground=UI_TEXT)
        style.configure("Title.TLabel", font=(family, 14, "bold"), foreground=UI_TEXT)
        style.configure("Muted.TLabel", foreground=UI_MUTED)
        style.configure("Section.TLabel", font=(family, 11, "bold"),
                        foreground=UI_ACCENT_DARK)
        style.configure("TButton", padding=(9, 4), relief="flat",
                        background=UI_SURFACE, foreground=UI_TEXT,
                        bordercolor=UI_BORDER, lightcolor=UI_SURFACE,
                        darkcolor=UI_BORDER, focusthickness=0)
        style.map("TButton",
                  background=[("pressed", "#E2E8F0"), ("active", "#F1F5F9"),
                              ("disabled", UI_BG)],
                  foreground=[("disabled", UI_MUTED)])
        style.configure("Accent.TButton", background=UI_ACCENT, foreground="#FFFFFF",
                        bordercolor=UI_ACCENT, lightcolor=UI_ACCENT,
                        darkcolor=UI_ACCENT_DARK)
        style.map("Accent.TButton",
                  background=[("pressed", UI_ACCENT_DARK), ("active", UI_ACCENT_DARK),
                              ("disabled", UI_BORDER)],
                  foreground=[("disabled", UI_MUTED)])
        style.configure("TCheckbutton", background=UI_BG, foreground=UI_TEXT,
                        indicatorbackground=UI_SURFACE, indicatorforeground=UI_ACCENT,
                        focusthickness=0, padding=(2, 2))
        style.map("TCheckbutton", background=[("active", UI_BG)])
        style.configure("TEntry", fieldbackground=UI_SURFACE, foreground=UI_TEXT,
                        bordercolor=UI_BORDER, lightcolor=UI_SURFACE,
                        darkcolor=UI_BORDER, padding=(5, 3))
        style.configure("TCombobox", fieldbackground=UI_SURFACE, foreground=UI_TEXT,
                        background=UI_SURFACE, bordercolor=UI_BORDER,
                        arrowcolor=UI_MUTED, padding=(5, 3))
        style.map("TCombobox", fieldbackground=[("readonly", UI_SURFACE)])
        style.configure("TSeparator", background=UI_BORDER)
        style.configure("Horizontal.TScale", background=UI_BG,
                        troughcolor=UI_BORDER, slidercolor=UI_ACCENT,
                        lightcolor=UI_ACCENT, darkcolor=UI_ACCENT_DARK)
        self.root.configure(bg=UI_BG)

    def _build_control_window(self) -> None:
        root = self.root
        root.title("반디가사 PC")
        root.minsize(480, 520)
        self._apply_theme()

        pad = {"padx": 2, "pady": 3}
        frame = ttk.Frame(root)
        frame.pack(fill="both", expand=True, padx=16, pady=14)

        self.track_var = tk.StringVar(value="재생 중인 곡 없음")
        ttk.Label(frame, textvariable=self.track_var, style="Title.TLabel",
                  wraplength=440).pack(anchor="w", **pad)
        self.status_var = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.status_var, style="Muted.TLabel",
                  wraplength=440).pack(anchor="w", **pad)
        self.position_var = tk.StringVar(value="0:00")
        ttk.Label(frame, textvariable=self.position_var,
                  style="Muted.TLabel").pack(anchor="w", **pad)

        # 재생 제어/싱크 보정/위치 이동/수동 입력 버튼은 쓰지 않아 숨겼다.
        # 일시정지(Space)/처음부터(R)/싱크([ ])/다음 줄(N) 단축키는 그대로 동작한다.
        self.sync_var = tk.StringVar()
        self._refresh_sync_label()
        self.auto_detect_var = tk.BooleanVar(value=bool(self.config["auto_detect"]))
        ttk.Checkbutton(frame, text="자동 감지 켜기", variable=self.auto_detect_var,
                        command=self._on_auto_detect_toggle).pack(anchor="w", **pad)
        self.detect_youtube_var = tk.BooleanVar(
            value=bool(self.config.get("detect_youtube", False)))
        ttk.Checkbutton(frame, text="일반 YouTube 영상도 감지 (기본 끔)",
                        variable=self.detect_youtube_var,
                        command=self._on_auto_detect_toggle).pack(anchor="w", **pad)
        # 자동 실행 체크 상태는 레지스트리가 진실이다 (설정 파일과 어긋나면
        # 실제 등록 여부를 보여준다). 확인 불가하면 설정값을 쓴다.
        registered = autostart_registered()
        self.autostart_var = tk.BooleanVar(
            value=bool(self.config.get("autostart")) if registered is None
            else registered)
        autostart_check = ttk.Checkbutton(
            frame, text="윈도우 시작 시 자동 실행", variable=self.autostart_var,
            command=self._on_autostart_toggle)
        autostart_check.pack(anchor="w", **pad)
        self.close_to_tray_var = tk.BooleanVar(
            value=bool(self.config.get("close_to_tray")))
        tray_check = ttk.Checkbutton(
            frame, text="닫기 시 시스템 트레이로 최소화",
            variable=self.close_to_tray_var,
            command=self._on_close_to_tray_toggle)
        tray_check.pack(anchor="w", **pad)
        if sys.platform != "win32":
            autostart_check.state(["disabled"])
            tray_check.state(["disabled"])
        # 감지가 안 될 때 이유를 바로 볼 수 있게 진단 한 줄을 보여준다.
        self.diagnosis_var = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.diagnosis_var, style="Muted.TLabel",
                  wraplength=440).pack(anchor="w", **pad)

        ttk.Separator(frame).pack(fill="x", pady=10)

        # 표시 설정
        ttk.Label(frame, text="자막 표시", style="Section.TLabel").pack(anchor="w", **pad)
        self.show_pron_var = tk.BooleanVar(value=bool(self.config["show_pron"]))
        ttk.Checkbutton(frame, text="한글 발음 표시 (P)", variable=self.show_pron_var,
                        command=self._on_display_setting).pack(anchor="w", **pad)
        self.click_through_var = tk.BooleanVar(value=bool(self.config["click_through"]))
        ttk.Checkbutton(frame, text="클릭 통과 (T) — 켜면 자막 띠를 드래그할 수 없어요",
                        variable=self.click_through_var,
                        command=self._on_display_setting).pack(anchor="w", **pad)
        self.overlay_visible_var = tk.BooleanVar(value=bool(self.config["overlay_visible"]))
        ttk.Checkbutton(frame, text="자막 띠 표시 (H)", variable=self.overlay_visible_var,
                        command=self._on_overlay_visibility).pack(anchor="w", **pad)

        colors = ttk.Frame(frame)
        colors.pack(anchor="w", **pad)
        self.color_vars: dict[str, tk.StringVar] = {}
        for row, (label, key) in enumerate([
            ("원문 색", "color_original"),
            ("번역 색", "color_translation"),
            ("발음 색", "color_pronunciation"),
        ]):
            ttk.Label(colors, text=label).grid(row=row, column=0, sticky="e", padx=2, pady=2)
            var = tk.StringVar(value=str(self.config[key]))
            combo = ttk.Combobox(colors, textvariable=var, width=10, state="readonly",
                                 values=list(COLOR_PRESETS.keys()))
            combo.grid(row=row, column=1, pady=2)
            combo.bind("<<ComboboxSelected>>", lambda _e: self._on_display_setting())
            self.color_vars[key] = var

        sliders = ttk.Frame(frame)
        sliders.pack(anchor="w", **pad)
        ttk.Label(sliders, text="글자 크기 (- / +)").grid(row=0, column=0, sticky="e", padx=2)
        self.font_size_var = tk.IntVar(value=int(self.config["font_size"]))
        ttk.Scale(sliders, from_=10, to=32, variable=self.font_size_var, length=150,
                  command=lambda _v: self._on_font_size_changed()).grid(row=0, column=1)
        ttk.Button(sliders, text="-", width=3,
                   command=lambda: self._adjust_font_size(-1)).grid(row=0, column=2, padx=1)
        self.font_size_label_var = tk.StringVar(value=str(int(self.config["font_size"])))
        ttk.Label(sliders, textvariable=self.font_size_label_var, width=3,
                  anchor="center").grid(row=0, column=3)
        ttk.Button(sliders, text="+", width=3,
                   command=lambda: self._adjust_font_size(1)).grid(row=0, column=4, padx=1)
        # 왼쪽으로 갈수록 배경만 투명해지고 글자는 항상 또렷하다.
        ttk.Label(sliders, text="배경 투명도").grid(row=1, column=0, sticky="e", padx=2)
        self.alpha_var = tk.DoubleVar(value=clamp_alpha(self.config["alpha"]))
        ttk.Scale(sliders, from_=0.0, to=1.0, variable=self.alpha_var, length=180,
                  command=lambda _v: self._on_display_setting()).grid(row=1, column=1)

        ttk.Separator(frame).pack(fill="x", pady=10)

        # Gemini 설정
        ttk.Label(frame, text="Gemini 번역", style="Section.TLabel").pack(anchor="w", **pad)
        gemini = ttk.Frame(frame)
        gemini.pack(anchor="w", **pad)
        ttk.Label(gemini, text="API 키").grid(row=0, column=0, sticky="e", padx=2, pady=2)
        self.api_key_var = tk.StringVar(value=str(self.config["api_key"]))
        ttk.Entry(gemini, textvariable=self.api_key_var, width=40, show="*").grid(row=0, column=1, pady=2)
        ttk.Label(gemini, text="모델").grid(row=1, column=0, sticky="e", padx=2, pady=2)
        self.model_var = tk.StringVar(value=str(self.config["model"]))
        ttk.Entry(gemini, textvariable=self.model_var, width=40).grid(row=1, column=1, pady=2)
        ttk.Button(frame, text="API 키/모델 저장하고 다시 번역", style="Accent.TButton",
                   command=self._save_gemini_settings).pack(anchor="w", **pad)
        api_key_link = ttk.Label(
            frame, text="Google AI Studio에서 API 키 발급/복사하기 ↗",
            foreground=UI_ACCENT_DARK, cursor="hand2",
            font=(self.font_family, 10, "underline"))
        api_key_link.pack(anchor="w", **pad)
        api_key_link.bind(
            "<Button-1>", lambda _e: webbrowser.open(AI_STUDIO_API_KEY_URL))
        env_note = ("환경변수 GEMINI_API_KEY가 설정되어 있어 그 키를 사용 중이에요."
                    if os.environ.get("GEMINI_API_KEY", "").strip()
                    else "키는 이 PC의 설정 파일에만 저장돼요. 환경변수 GEMINI_API_KEY도 쓸 수 있어요.")
        ttk.Label(frame, text=env_note, style="Muted.TLabel", wraplength=440).pack(anchor="w", **pad)

        root.bind("<KeyPress>", self._on_key)

    # --------------------------------------------------------------- 오버레이
    def _build_overlay(self) -> None:
        # 배경 창 (검은 띠 전용, 투명도 슬라이더는 여기에만 적용)
        bg_window = tk.Toplevel(self.root)
        self.overlay_bg = bg_window
        bg_window.overrideredirect(True)
        bg_window.attributes("-topmost", True)
        bg_window.configure(bg=OVERLAY_BG_COLOR)
        self.overlay_bg_frame = tk.Frame(bg_window, bg=OVERLAY_BG_COLOR)
        self.overlay_bg_frame.pack(fill="both", expand=True)

        # 글자 창 (색상 키로 배경만 투명, 글자는 불투명하게 유지)
        overlay = tk.Toplevel(self.root)
        self.overlay = overlay
        overlay.overrideredirect(True)          # 제목 표시줄 없음
        overlay.attributes("-topmost", True)    # 항상 위
        overlay.configure(bg=OVERLAY_KEY_COLOR)
        try:
            overlay.attributes("-transparentcolor", OVERLAY_KEY_COLOR)
            self._bg_only_alpha = True
            text_bg = OVERLAY_KEY_COLOR
        except tk.TclError:
            # 색상 키 투명을 지원하지 않는 환경(비Windows 등)에서는
            # 기존처럼 한 창으로 폴백한다. 배경 창은 띄우지 않는다.
            self._bg_only_alpha = False
            text_bg = OVERLAY_BG_COLOR
            overlay.configure(bg=OVERLAY_BG_COLOR)
            bg_window.withdraw()

        screen_w = overlay.winfo_screenwidth()
        screen_h = overlay.winfo_screenheight()
        self.overlay_width = max(480, min(1200, int(screen_w * 0.8)))
        saved_x = self.config.get("overlay_x")
        saved_bottom = self.config.get("overlay_bottom")
        self.overlay_x = int(saved_x) if isinstance(saved_x, int) else (screen_w - self.overlay_width) // 2
        self.overlay_bottom = int(saved_bottom) if isinstance(saved_bottom, int) else screen_h - 70

        frame = tk.Frame(overlay, bg=text_bg, width=self.overlay_width)
        self.overlay_frame = frame
        frame.pack(fill="both", expand=True)
        frame.pack_propagate(False)  # 너비 고정, 높이는 _place_overlay에서 계산
        wrap = self.overlay_width - 32
        self.label_original = tk.Label(frame, bg=text_bg, wraplength=wrap, justify="center",
                                       text="반디가사 PC")
        self.label_translation = tk.Label(frame, bg=text_bg, wraplength=wrap, justify="center")
        self.label_pronunciation = tk.Label(frame, bg=text_bg, wraplength=wrap, justify="center")
        self.label_original.pack(pady=(8, 0), padx=16)
        self.label_translation.pack(pady=(2, 0), padx=16)
        self.label_pronunciation.pack(pady=(2, 8), padx=16)

        # 글자 창의 투명 영역을 클릭하면 배경 창이 클릭을 받으므로
        # 배경 창에도 같은 드래그/더블클릭 동작을 건다.
        for widget in (overlay, frame, self.label_original,
                       self.label_translation, self.label_pronunciation,
                       bg_window, self.overlay_bg_frame):
            widget.bind("<ButtonPress-1>", self._drag_start)
            widget.bind("<B1-Motion>", self._drag_move)
            widget.bind("<ButtonRelease-1>", self._drag_end)
            widget.bind("<Double-Button-1>", self._show_control_window)
        self._drag_offset = (0, 0)
        self._dragging = False
        self._drag_moved = False
        self._preview_after_id = None
        overlay.update_idletasks()
        bg_window.update_idletasks()
        self._apply_overlay_exstyle()
        self._place_overlay()

    def _show_control_window(self, _event=None) -> None:
        """자막 띠 더블클릭 → 설정(제어) 창을 앞으로 가져온다."""
        root = self.root
        try:
            root.deiconify()  # 최소화/숨김 상태면 복원
            root.lift()
            root.attributes("-topmost", True)
            root.focus_force()
            root.after(150, self._release_topmost)
        except tk.TclError:
            pass

    def _release_topmost(self) -> None:
        try:
            self.root.attributes("-topmost", False)
        except tk.TclError:
            pass  # 150ms 안에 종료된 경우

    def _overlay_height(self) -> int:
        """라벨 텍스트/폰트 기준 오버레이 높이 (줄바꿈 행 수 추정 포함)."""
        wrap = self.overlay_width - 32
        total = 8 + 8  # 위/아래 여백
        labels = [(self.label_original, 0), (self.label_translation, 2)]
        if self.show_pron_var.get():
            labels.append((self.label_pronunciation, 2))
        for label, pady_top in labels:
            font = tkfont.Font(font=label.cget("font"))
            text = label.cget("text") or " "
            rows = 1
            for part in text.split("\n"):
                width = font.measure(part)
                rows += max(0, (width - 1) // wrap) if width > wrap else 0
            total += pady_top + rows * font.metrics("linespace")
        return total

    def _restack_overlay(self) -> None:
        """글자 창이 배경 창보다 항상 위에 오게 한다.

        배경 영역을 클릭하면 배경 창이 앞으로 올라와 글자를 덮을 수 있어
        배치/표시 때마다 순서를 다시 맞춘다.
        """
        if not self._bg_only_alpha:
            return
        try:
            if self.overlay.winfo_ismapped() and self.overlay_bg.winfo_ismapped():
                self.overlay.lift(self.overlay_bg)
        except tk.TclError:
            pass

    def _place_overlay(self) -> None:
        height = self._overlay_height()
        self.overlay_frame.configure(height=height)
        # winfo_screenwidth/height는 주 모니터만이라, 듀얼 모니터에서는
        # 전체 가상 화면 범위로 제한해야 옆 모니터로 넘길 수 있다.
        origin_x, origin_y, screen_w, screen_h = virtual_screen_bounds(
            self.overlay.winfo_screenwidth(), self.overlay.winfo_screenheight())
        x, bottom = clamp_overlay_position(
            self.overlay_x, self.overlay_bottom, self.overlay_width,
            height, screen_w, screen_h, origin_x, origin_y)
        self.overlay_x, self.overlay_bottom = x, bottom
        # 음수 좌표는 geometry 문자열로 넘기면 Tk가 오프셋으로 해석해
        # 주 모니터로 튀므로, Windows에서는 SetWindowPos로 직접 배치한다.
        top = bottom - height
        if not (move_window_win32(self.overlay_bg, x, top, self.overlay_width, height)
                and move_window_win32(self.overlay, x, top, self.overlay_width, height)):
            geometry = f"{self.overlay_width}x{height}{x:+d}{top:+d}"
            self.overlay_bg.geometry(geometry)
            self.overlay.geometry(geometry)
        # 드래그 중에는 매 움직임마다 글자 창을 다시 올리지 않는다.
        # (Windows에서 implicit grab 중인 창 위로 다른 창을 올리면
        #  모션 이벤트가 끊길 수 있어, 순서는 드래그 시작/끝에만 맞춘다.)
        if not getattr(self, "_dragging", False):
            self._restack_overlay()

    def _drag_start(self, event) -> None:
        self._cancel_position_preview()  # 미리보기 타이머가 드래그 중 숨기지 않게
        self._restack_overlay()  # 배경 창 클릭으로 글자가 덮이지 않게
        self._dragging = True
        self._drag_moved = False
        self._drag_offset = (event.x_root - self.overlay.winfo_x(),
                             event.y_root - self.overlay.winfo_y())

    def _drag_move(self, event) -> None:
        if self.click_through_var.get():
            return
        self._drag_moved = True
        self.overlay_x = event.x_root - self._drag_offset[0]
        top = event.y_root - self._drag_offset[1]
        self.overlay_bottom = top + self.overlay.winfo_height()
        self._place_overlay()

    def _drag_end(self, _event=None) -> None:
        was_dragging = getattr(self, "_dragging", False)
        self._dragging = False
        if not was_dragging:
            return
        self._restack_overlay()
        if self._drag_moved:
            # 종료/설정 변경 전까지 기다리지 않고 바로 저장한다.
            # (exe 교체나 강제 종료 뒤 위치가 원래대로 돌아가는 문제 방지)
            self._collect_config()
            self._save_config()
        self._drag_moved = False
        self._show_position_preview()  # 곡이 없으면 잠깐 더 보여주고 숨김

    def _cancel_position_preview(self) -> None:
        after_id = getattr(self, "_preview_after_id", None)
        if after_id is not None:
            try:
                self.root.after_cancel(after_id)
            except tk.TclError:
                pass
            self._preview_after_id = None

    def _show_position_preview(self) -> None:
        """곡이 없어 자막이 숨겨진 상태에서도 위치를 확인할 수 있게 잠깐 띄운다."""
        self._cancel_position_preview()
        if self.overlay_visible_var.get() and self.song_detected:
            return  # 이미 표시 중이면 그대로 둔다
        self._apply_overlay_exstyle()
        if self._bg_only_alpha:
            self.overlay_bg.deiconify()
        self.overlay.deiconify()
        self._apply_overlay_exstyle()
        self.overlay_bg.attributes("-topmost", True)
        self.overlay.attributes("-topmost", True)
        self._place_overlay()
        self._preview_after_id = self.root.after(
            3000, self._end_position_preview)

    def _end_position_preview(self) -> None:
        self._preview_after_id = None
        self._refresh_overlay_visibility()

    def _apply_overlay_exstyle(self) -> None:
        """Windows: 오버레이를 도구 창으로 만들어 작업 보기/Alt+Tab에 안 뜨게 한다.

        Tk 최상위 창은 winfo_id()가 자식 HWND라, 실제 최상위인 부모 HWND에
        스타일을 적용해야 한다. 클릭 통과(WS_EX_TRANSPARENT)도 여기서 함께 건다.
        제어 창에는 적용하지 않는다.
        """
        if sys.platform != "win32":
            return
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.GetParent.argtypes = [ctypes.c_void_p]
            user32.GetParent.restype = ctypes.c_void_p
            get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            get_long.argtypes = [ctypes.c_void_p, ctypes.c_int]
            get_long.restype = ctypes.c_ssize_t
            set_long.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
            set_long.restype = ctypes.c_ssize_t
            user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                            ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int,
                                            ctypes.c_uint]
            user32.SetWindowPos.restype = ctypes.c_int
            click_through = bool(getattr(self, "click_through_var", None)
                                 and self.click_through_var.get())
            # 배경 창과 글자 창 둘 다 도구 창/클릭 통과 대상이다.
            for window in (self.overlay_bg, self.overlay):
                hwnd = user32.GetParent(window.winfo_id()) or window.winfo_id()
                style = overlay_exstyle(int(get_long(hwnd, GWL_EXSTYLE)), click_through)
                set_long(hwnd, GWL_EXSTYLE, style)
                # 스타일 변경을 즉시 반영 (이동/크기/순서/포커스는 건드리지 않음)
                swp = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|NOACTIVATE|FRAMECHANGED
                user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, swp)
        except Exception:
            pass

    def _repin_topmost(self) -> None:
        """오버레이를 topmost 계층 맨 위로 다시 고정한다.

        -topmost 속성은 표시 시점에만 걸려, 다른 앱(테두리 없는 전체화면,
        Alt+Tab 전환 등)을 클릭하면 자막이 뒤로 가려질 수 있다. 주기적으로
        SetWindowPos(HWND_TOPMOST, NOACTIVATE)로 순서를 되돌린다.
        배경 창 먼저, 글자 창 나중에 올려 글자가 배경 위에 오게 한다.
        """
        if sys.platform != "win32":
            try:
                self.overlay_bg.attributes("-topmost", True)
                self.overlay.attributes("-topmost", True)
            except tk.TclError:
                pass
            return
        try:
            import ctypes
            user32 = ctypes.windll.user32
            user32.GetParent.argtypes = [ctypes.c_void_p]
            user32.GetParent.restype = ctypes.c_void_p
            user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                            ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int,
                                            ctypes.c_uint]
            user32.SetWindowPos.restype = ctypes.c_int
            hwnd_topmost = ctypes.c_void_p(-1)  # HWND_TOPMOST
            # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
            swp = 0x0001 | 0x0002 | 0x0010
            for window in (self.overlay_bg, self.overlay):
                if not window.winfo_ismapped():
                    continue
                hwnd = user32.GetParent(window.winfo_id()) or window.winfo_id()
                user32.SetWindowPos(hwnd, hwnd_topmost, 0, 0, 0, 0, swp)
        except Exception:
            pass

    # ------------------------------------------------------------------ 설정 반영
    def _apply_settings(self) -> None:
        size = int(self.font_size_var.get())
        self.label_original.configure(
            font=(self.overlay_font_family, size, "bold"),
            fg=COLOR_PRESETS.get(self.color_vars["color_original"].get(), "#FFFFFF"))
        self.label_translation.configure(
            font=(self.overlay_font_family, max(9, size - 2)),
            fg=COLOR_PRESETS.get(self.color_vars["color_translation"].get(), "#F5E28A"))
        self.label_pronunciation.configure(
            font=(self.overlay_font_family, max(8, size - 5)),
            fg=COLOR_PRESETS.get(self.color_vars["color_pronunciation"].get(), "#B8D7FF"))
        if self.show_pron_var.get():
            if not self.label_pronunciation.winfo_ismapped():
                self.label_pronunciation.pack(pady=(2, 8), padx=16)
        else:
            self.label_pronunciation.pack_forget()
        # 투명도는 배경 창에만 적용한다. 글자 창은 -alpha를 건드리지
        # 않아야 색상 키 투명이 유지되고 글자가 항상 또렷하게 보인다.
        # 알파 0이면 클릭이 통과해 드래그가 안 잡히므로 최소 1%는 남긴다.
        alpha = effective_bg_alpha(self.alpha_var.get())
        try:
            if self._bg_only_alpha:
                self.overlay_bg.attributes("-alpha", alpha)
            else:
                self.overlay.attributes("-alpha", alpha)
        except tk.TclError:
            pass
        self._apply_overlay_exstyle()
        self.last_line_index = -2
        self._place_overlay()

    def _collect_config(self) -> None:
        self.config.update({
            "show_pron": bool(self.show_pron_var.get()),
            "click_through": bool(self.click_through_var.get()),
            "auto_detect": bool(self.auto_detect_var.get()),
            "detect_youtube": bool(self.detect_youtube_var.get()),
            "autostart": bool(self.autostart_var.get()),
            "close_to_tray": bool(self.close_to_tray_var.get()),
            "font_size": int(self.font_size_var.get()),
            "font_size_touched": bool(self.config.get("font_size_touched")),
            "alpha": round(clamp_alpha(self.alpha_var.get()), 2),
            "color_original": self.color_vars["color_original"].get(),
            "color_translation": self.color_vars["color_translation"].get(),
            "color_pronunciation": self.color_vars["color_pronunciation"].get(),
            "sync_offset_ms": int(self.clock.offset_ms),
            "overlay_visible": bool(self.overlay_visible_var.get()),
            "overlay_x": int(self.overlay_x),
            "overlay_bottom": int(self.overlay_bottom),
        })

    def _on_display_setting(self) -> None:
        self._apply_settings()
        self._collect_config()
        self._save_config()
        # 발음을 켰는데 현재 가사에 발음이 없으면(발음 없이 번역한 경우)
        # 한 번만 다시 불러 발음 포함으로 번역한다.
        if (self.config.get("show_pron") and self.track is not None
                and self.lines and any(l.ko for l in self.lines)
                and not any(l.pron for l in self.lines)
                and self._pron_attempted_key != self.track.key):
            self._pron_attempted_key = self.track.key
            self._reload_lyrics()

    def _on_font_size_changed(self) -> None:
        self.config["font_size_touched"] = True
        self.font_size_label_var.set(str(int(self.font_size_var.get())))
        self._on_display_setting()

    def _adjust_font_size(self, delta: int) -> None:
        size = max(10, min(32, int(self.font_size_var.get()) + delta))
        self.font_size_var.set(size)
        self._on_font_size_changed()

    def _on_overlay_visibility(self) -> None:
        # 설정 체크박스와 H 단축키가 같은 경로를 타므로 여기서 저장까지 한다.
        self._refresh_overlay_visibility()
        self._collect_config()
        self._save_config()

    def _refresh_overlay_visibility(self) -> None:
        """자막 띠는 (표시 켜짐) AND (곡 감지됨)일 때만 보인다.

        배경 창과 글자 창은 항상 함께 표시/숨김한다.
        """
        if self.overlay_visible_var.get() and self.song_detected:
            self._apply_overlay_exstyle()
            if self._bg_only_alpha:
                self.overlay_bg.deiconify()
            self.overlay.deiconify()
            self._apply_overlay_exstyle()  # deiconify가 스타일을 되돌리는 경우 대비
            self.overlay_bg.attributes("-topmost", True)
            self.overlay.attributes("-topmost", True)
            self._place_overlay()  # 배치 + 글자 창을 배경 위로
        else:
            self.overlay.withdraw()
            self.overlay_bg.withdraw()

    def _on_auto_detect_toggle(self) -> None:
        self._collect_config()
        self._save_config()
        if self.auto_detect_var.get():
            self.manual_override = False
            self._poll_detection_once()

    def _save_gemini_settings(self) -> None:
        self.config["api_key"] = self.api_key_var.get().strip()
        self.config["model"] = migrate_model(self.model_var.get())
        self.model_var.set(str(self.config["model"]))
        self._collect_config()
        self._save_config()
        self._set_status("설정을 저장했어요." if self.api_key else
                         "API 키가 비어 있어 원문만 표시해요.")
        if self.track is not None:
            self._reload_lyrics()

    # ------------------------------------------------------------------ 곡/가사
    def _set_status(self, text: str) -> None:
        self.status_note = text
        self.status_var.set(text)
        self.last_line_index = -2

    def _refresh_diagnosis(self) -> None:
        """감지 진단 한 줄 갱신. 곡이 없을 때 이유가 보이게 한다.

        일반 YouTube 제외처럼 창 제목 경로의 구체적인 이유가 있으면
        그걸 먼저 보여주고, 아니면 GSMTC 조회 상태를 보여준다.
        """
        window = self._window_diagnosis
        if self.track is None and "일반 YouTube" in window:
            text = window
        elif self._media_diagnosis:
            text = self._media_diagnosis
            if self.track is None and window and "감지:" not in window:
                text = f"{text} / {window}"
        else:
            text = window
        text = f"감지 진단: {text}" if text else ""
        if text != self._diagnosis_shown:  # 값 바뀔 때만 갱신 (틱 부담 방지)
            self._diagnosis_shown = text
            self.diagnosis_var.set(text)

    def _start_track(self, track: Track, *, manual: bool = False, position_ms: int = 0,
                     playing: bool = True, position_known: bool = False,
                     from_gsmtc: bool = False) -> None:
        self.track = track
        # 자막 띠는 재생 중일 때만 보인다. 일시정지 상태로 시작하면 숨긴다.
        self.song_detected = playing
        self._gsmtc_seen_for_track = from_gsmtc
        self._gsmtc_absent_since = None
        self._refresh_overlay_visibility()
        self.lines = []
        self.manual_override = manual
        # 창 제목 감지는 곡이 이미 시작된 뒤에야 알아채므로 position 0 가정이
        # 감지 지연만큼 틀어진다. GSMTC 실제 위치가 오면 무조건 맞추도록
        # 표시해 두고, 폴링 주기를 기다리지 않게 즉시 조회를 깨운다.
        # (시계 자체는 가사 로딩과 무관하게 지금부터 돌므로 로딩 지연은
        #  싱크에 영향을 주지 않는다.)
        self._awaiting_position_sync = not manual and not position_known
        if self._awaiting_position_sync:
            self._media_wake.set()
        # 일시정지 상태로 시작한 곡은 paused_by_source를 세워 둬야
        # 재생이 감지될 때 시계가 재개된다. (안 세우면 영영 멈춰 있다.)
        self.paused_by_source = not playing and not manual
        self.paused_by_absence = False
        self._manual_paused = False
        self.last_seen_at = time.monotonic()
        if playing and from_gsmtc:
            self._last_gsmtc_playing_at = self.last_seen_at
        elif playing and not manual and title_resume_allowed(track.source):
            # 브라우저 제목은 일시정지해도 그대로라 재생 증거가 못 된다.
            # 증거로 기록하면 GSMTC 세션이 사라져도 "제목이 재생을
            # 확인했다"며 숨김이 영원히 막혀 자막이 계속 진행된다.
            self._last_title_playing_at = self.last_seen_at
        self.clock.start(position_ms)
        if not playing:
            self.clock.pause()
        label = f"{track.artist} - {track.title}" if track.artist else track.title
        self.track_var.set(f"♪ {label}  ({track.source})")
        self._set_status("가사 불러오는 중…")
        self._load_lyrics_async()

    def _pause_and_hide(self, status: str) -> None:
        """재생이 멈추면 시계를 멈추고 가사도 숨긴다.

        예전에는 일시정지해도 자막 띠가 그대로 남아 있어, 노래를 멈춰도
        가사가 계속 출력되는 것처럼 보였다.
        """
        if self.clock.playing:
            self.clock.pause()
        self.paused_by_source = True
        self.song_detected = False
        self._refresh_overlay_visibility()
        self._set_status(status)

    def _reload_lyrics(self) -> None:
        if self.track is None:
            self._set_status("먼저 곡이 감지돼야 해요.")
            return
        self._set_status("가사 다시 불러오는 중…")
        self._load_lyrics_async()

    def _load_lyrics_async(self) -> None:
        assert self.track is not None
        self.generation += 1
        generation = self.generation
        track = self.track
        api_key = self.api_key
        model = str(self.config["model"])
        # 발음을 표시하지 않으면 생성도 하지 않는다 (출력 절반, 번역 빠름).
        need_pron = bool(self.config.get("show_pron"))

        def on_raw_ready(resolved: ResolvedLyrics) -> None:
            self.result_queue.put((generation, resolved))

        def worker() -> None:
            try:
                resolved = load_lyrics(track, api_key, model, self.cache,
                                       on_raw_ready=on_raw_ready,
                                       need_pron=need_pron)
            except Exception as exc:  # 네트워크 등 예상 밖 오류도 UI에 표시
                resolved = ResolvedLyrics(status_note=f"가사 로딩 실패: {exc}")
            self.result_queue.put((generation, resolved))

        threading.Thread(target=worker, daemon=True).start()

    def _drain_results(self) -> None:
        while True:
            try:
                generation, resolved = self.result_queue.get_nowait()
            except queue.Empty:
                return
            if generation != self.generation:
                continue  # 곡이 바뀐 뒤 도착한 옛 결과는 버린다
            if resolved.lines:
                self.lines = resolved.lines
            self._set_status(resolved.status_note)

    # ------------------------------------------------------- 미디어 세션(GSMTC)
    def _media_poll_loop(self) -> None:
        while True:
            started = time.monotonic()
            try:
                # 현재 세션 하나가 아니라 전체 세션을 읽는다. 배경 탭/창에서
                # 재생 중인 세션도 포함돼 포커스 없이 감지할 수 있다.
                sessions = self.media_reader.read_all()
            except Exception as exc:
                sessions = None  # 조회 오류로 폴링 스레드가 죽으면 안 된다
                self.media_reader.last_error = f"poll_error: {exc}"[:300]
            self.media_queue.put(sessions)
            # 조회에 걸린 시간만큼 빼고 기다려 실제 간격을 MEDIA_POLL_SEC로
            # 유지한다 (안 그러면 조회 시간 + 대기 시간이 돼 seek 반영이 늦다).
            # 새 곡이 감지되면 깨워서 즉시 조회한다.
            remaining = MEDIA_POLL_SEC - (time.monotonic() - started)
            self._media_wake.wait(max(0.0, remaining))
            self._media_wake.clear()

    def _drain_media_session(self) -> None:
        sessions = None
        last_item = ...  # 진단용: 조회 실패(None)도 최근 결과로 기록한다
        try:
            while True:
                item = self.media_queue.get_nowait()
                last_item = item
                if item is not None:
                    sessions = item  # 조회 실패(None)가 직전 결과를 덮지 않게.
                    # 빈 목록([])은 "재생 중인 세션 없음"이라는 실제 정보다.
        except queue.Empty:
            pass
        if last_item is not ...:
            error = (getattr(self.media_reader, "last_error", "")
                     if last_item is None else "")
            self._media_diagnosis = media_diagnosis(last_item, error)
            self._refresh_diagnosis()
        if sessions is None or self.manual_override or not self.auto_detect_var.get():
            return
        now = time.monotonic()
        session = choose_media_session(sessions, self.track)
        if session is None:
            # 재생 중인 세션도, 현재 곡의 일시정지 세션도 없다.
            # 현재 곡을 GSMTC로 본 적이 있으면 세션이 사라진 것이므로
            # (탭/앱을 닫거나 재생을 멈춤) 유예 뒤 가사를 숨긴다.
            # 본 적 없으면 창 제목 폴백 중이라 판단하지 않는다.
            # 단, 창 제목이 최근 재생 중을 확인했으면 신호가 엇갈리는
            # 상태이므로 세션 부재만으로 숨기지 않는다. (브라우저 제목은
            # 멈춰도 그대로라 재생 증거로 기록하지 않으므로 여기 걸리지
            # 않는다. 안 그러면 탭 제목이 남아 있는 한 영원히 안 숨겨진다.)
            # 숨김 유예 동안에도 시계는 바로 멈춘다. 노래를 멈췄는데
            # 유예 시간 내내 자막이 진행되면 안 되고, 세션이 일시적으로
            # 빠진 경우라면 재생 재확인 때 GSMTC 위치로 교정해 재개한다.
            if self.track is not None:
                absent_sec = (None if self._gsmtc_absent_since is None
                              else now - self._gsmtc_absent_since)
                title_fresh = playing_signal_fresh(
                    self._last_title_playing_at, now)
                action = gsmtc_absent_action(
                    self._gsmtc_seen_for_track, absent_sec, title_fresh)
                if action == "ignore" and title_fresh:
                    # 제목이 재생을 확인하는 동안은 부재 시간을 쌓지 않는다.
                    self._gsmtc_absent_since = None
                if action != "ignore":
                    if self._gsmtc_absent_since is None:
                        self._gsmtc_absent_since = now
                    if action == "hide":
                        if self.clock.playing or self.song_detected:
                            self._last_gsmtc_pause_at = now
                            self._pause_and_hide("재생이 멈춰 가사를 숨겼어요.")
                    elif self.clock.playing:
                        self.clock.pause()
                        self.paused_by_absence = True
            return
        track = session_track(session)
        if not track.title:
            return
        self._gsmtc_absent_since = None
        # 위치값은 GSMTC가 계산한 시점 기준이라, 전송/큐/틱 동안
        # 지난 시간만큼 더해 현재 위치로 보정한다.
        position_ms = session.effective_position_ms()
        action = session_action(session.playing, same_track(self.track, track))
        if action == "ignore":
            return  # 일시정지된 다른 곡 세션은 현재 곡을 가로채지 않는다
        if action == "start":
            self._start_track(track, position_ms=position_ms,
                              playing=session.playing, position_known=True,
                              from_gsmtc=True)
            self._set_status("실제 재생 위치로 싱크를 맞췄어요.")
            return
        # 같은 곡: 창 제목 감지로 시작했으면 첫 세션에서 무조건 맞추고,
        # 이후에는 실제 위치와 기준 이상 벌어질 때만 교정한다.
        self._gsmtc_seen_for_track = True
        self.last_seen_at = now
        if session.playing:
            self._last_gsmtc_playing_at = now
            self.paused_by_source = False
            self.paused_by_absence = False
            if not self.clock.playing and not self._manual_paused:
                self.clock.resume()
            if not self.song_detected:
                self.song_detected = True
                self._refresh_overlay_visibility()
        else:
            # 일시정지/정지: 시계만 멈추지 말고 가사도 숨긴다.
            # YouTube Music 창 제목은 멈춰도 그대로라, 창 제목 감지가
            # 다시 켜지 않도록 paused_by_source를 세워 둔다.
            self._last_gsmtc_pause_at = now
            self._pause_and_hide("일시정지 감지 — 가사를 숨겼어요.")
        if should_seek_to_session(self.clock.raw_position_ms(), position_ms,
                                  self._awaiting_position_sync):
            self.clock.seek(position_ms)
        self._awaiting_position_sync = False

    def _snap_to_next_line(self) -> None:
        if not self.lines:
            return
        position = self.clock.position_ms()
        for line in self.lines:
            if line.time_ms > position + 100:
                self.clock.seek(max(0, line.time_ms - self.clock.offset_ms))
                self.last_line_index = -2
                return

    # ------------------------------------------------------------------ 감지
    def _poll_detection(self) -> None:
        try:
            self._poll_detection_once()
        except Exception:
            pass  # 한 번의 오류로 자동 감지 체인이 영영 끊기면 안 된다
        finally:
            try:
                self.root.after(DETECT_INTERVAL_MS, self._poll_detection)
            except tk.TclError:
                pass  # 종료 중

    def _poll_detection_once(self) -> None:
        if self.manual_override or not self.auto_detect_var.get():
            return
        # 재생 중인 현재 곡은 다른 포그라운드 창이 가로채지 않게 넘긴다.
        current = (self.track if (self.track is not None
                                  and self.clock.playing
                                  and self.song_detected) else None)
        detection, diagnosis = detect_mod.detect_with_diagnosis(
            include_youtube=bool(self.detect_youtube_var.get()),
            current=current)
        self._window_diagnosis = diagnosis
        self._refresh_diagnosis()
        now = time.monotonic()

        if detection is not None and detection.playing and detection.track is not None:
            is_same = same_track(self.track, detection.track)
            if window_detection_should_start(
                    self.track.source if self.track is not None else None,
                    playing_signal_fresh(self._last_gsmtc_playing_at, now),
                    is_same):
                self._start_track(detection.track)
            else:
                self.last_seen_at = now
                if title_resume_allowed(detection.source):
                    # 브라우저 제목은 멈춰도 그대로라 재생 증거가 못 된다.
                    # 매 폴링 증거로 갱신하면 GSMTC 세션이 사라져도
                    # 숨김이 영원히 막혀 노래를 멈춰도 자막이 진행된다.
                    self._last_title_playing_at = now
                if self.paused_by_source or self.paused_by_absence:
                    # 멈춘 뒤 재개 판단: YouTube Music 제목은 멈춰도 그대로라
                    # 제목만으로는 재개하지 않는다 (노래를 멈춰도 가사가
                    # 계속 나오던 원인). 재개는 GSMTC 재생 보고로만 한다.
                    # Spotify처럼 제목이 바뀌는 소스는 제목이 증거가 된다.
                    if (not self._manual_paused
                            and title_resume_allowed(detection.source)):
                        self.paused_by_source = False
                        self.paused_by_absence = False
                        self.clock.resume()
                        self.song_detected = True
                        self._refresh_overlay_visibility()
                        self._set_status("재생 재개 감지")
                elif not self.song_detected and self.clock.playing:
                    self.song_detected = True
                    self._refresh_overlay_visibility()
            return

        if detection is not None and not detection.playing:
            # Spotify 일시정지 등: 같은 소스의 곡이면 시계를 멈추고 가사를 숨긴다.
            # 브라우저 홈/대기 제목은 다른 탭 재생과 무관할 수 있어 근거로
            # 쓰지 않고, GSMTC가 최근 재생을 확인했으면 역시 숨기지 않는다.
            if (self.track is not None and detection.source == self.track.source
                    and idle_detection_should_hide(detection.source)
                    and not playing_signal_fresh(self._last_gsmtc_playing_at, now)
                    and (self.clock.playing or self.song_detected)):
                self._pause_and_hide("일시정지 감지 — 가사를 숨겼어요.")
            return

        # 아무 창도 감지되지 않음. 브라우저는 다른 탭/창을 보면 재생
        # 중이어도 제목이 사라지므로 부재만으로 숨기지 않는다. 곡이
        # 끝난 뒤에야 숨기고, 그 전까지는 시계와 가사를 유지한다.
        # (일시정지/정지는 GSMTC 보고가 판단한다.)
        # 전용 플레이어는 창을 닫으면 재생도 멈추므로 유예 뒤 숨긴다.
        if self.track is not None and self.clock.playing:
            if playing_signal_fresh(self._last_gsmtc_playing_at, now):
                self.last_seen_at = now  # GSMTC 재생 확인 중이면 부재가 아니다
                return
            end_ms = self.track.duration_sec * 1000
            if end_ms <= 0 and self.lines:
                end_ms = self.lines[-1].time_ms
            absence_sec = now - self.last_seen_at
            if absence_should_hide(self.track.source,
                                   self.clock.raw_position_ms(),
                                   end_ms, absence_sec):
                self.clock.pause()
                self.paused_by_absence = True
                self.song_detected = False
                self._refresh_overlay_visibility()
                if (self.track.source in BROWSER_SOURCES
                        or self.track.source == "media_session"):
                    self._set_status("재생이 끝나 가사를 숨겼어요.")
                else:
                    self._set_status(
                        "재생 창이 사라져 가사를 숨겼어요. Space로 수동 재개할 수 있어요.")

    # ------------------------------------------------------------------ 조작
    def _toggle_pause(self) -> None:
        if self.track is None:
            return
        self.paused_by_source = False
        self.paused_by_absence = False
        if self.clock.playing:
            self.clock.pause()
            self._manual_paused = True
            self._set_status("수동 일시정지")
        else:
            self._manual_paused = False
            self.clock.resume()
            self.last_seen_at = time.monotonic()
            self.song_detected = True
            self._refresh_overlay_visibility()
            self._set_status("수동 재개")

    def _restart(self) -> None:
        if self.track is None:
            return
        self.clock.seek(0)
        if not self.clock.playing:
            self.clock.resume()
        self.last_seen_at = time.monotonic()

    def _adjust_sync(self, delta_ms: int) -> None:
        self._set_sync(self.clock.offset_ms + delta_ms)

    def _set_sync(self, offset_ms: int) -> None:
        self.clock.offset_ms = max(-30_000, min(30_000, offset_ms))
        self._refresh_sync_label()
        self._collect_config()
        self._save_config()
        self.last_line_index = -2

    def _refresh_sync_label(self) -> None:
        seconds = self.clock.offset_ms / 1000
        direction = "가사 앞당김" if seconds > 0 else "가사 늦춤" if seconds < 0 else "보정 없음"
        self.sync_var.set(f"{seconds:+.1f}초 ({direction})")

    def _on_key(self, event) -> None:
        focus = self.root.focus_get()
        if focus is not None and focus.winfo_class() in ("Entry", "TEntry", "TCombobox"):
            return  # 입력 중에는 단축키를 가로채지 않는다
        key = event.keysym
        if key == "space":
            self._toggle_pause()
        elif key in ("bracketleft",):
            self._adjust_sync(-500)
        elif key in ("bracketright",):
            self._adjust_sync(500)
        elif key in ("n", "N"):
            self._snap_to_next_line()
        elif key in ("r", "R"):
            self._restart()
        elif key in ("p", "P"):
            self.show_pron_var.set(not self.show_pron_var.get())
            self._on_display_setting()
        elif key in ("t", "T"):
            self.click_through_var.set(not self.click_through_var.get())
            self._on_display_setting()
        elif key in ("h", "H"):
            self.overlay_visible_var.set(not self.overlay_visible_var.get())
            self._on_overlay_visibility()
        elif key in ("plus", "equal", "KP_Add"):
            self._adjust_font_size(1)
        elif key in ("minus", "underscore", "KP_Subtract"):
            self._adjust_font_size(-1)

    # ------------------------------------------------------------------ 표시 갱신
    def _tick(self) -> None:
        try:
            if self.tray is not None:
                self.tray.poll()  # 트레이 명령은 메인 루프에서만 실행
            self._drain_media_session()
            self._drain_results()
            position = self.clock.position_ms()
            state = "재생 중" if self.clock.playing else "정지"
            total = f" / {format_ms(self.lines[-1].time_ms)}" if self.lines else ""
            position_text = f"{format_ms(position)}{total} · {state}"
            if position_text != self._last_position_text:
                self._last_position_text = position_text
                self.position_var.set(position_text)
            index = find_active_index(self.lines, position) if self.lines else -1
            if index != self.last_line_index:
                self.last_line_index = index
                self._render_line(index)
            # 자막이 보이는 동안 topmost를 주기적으로 재고정한다.
            # (다른 창을 클릭하면 자막이 뒤로 가려지는 문제 방지, 드래그 중 제외)
            now = time.monotonic()
            if (self.song_detected and self.overlay_visible_var.get()
                    and not getattr(self, "_dragging", False)
                    and now - self._last_topmost_at
                    >= TOPMOST_REPIN_INTERVAL_SEC):
                self._last_topmost_at = now
                self._repin_topmost()
        except Exception:
            pass  # 한 번의 오류로 표시 갱신 체인이 끊기면 안 된다
        finally:
            try:
                self.root.after(TICK_INTERVAL_MS, self._tick)
            except tk.TclError:
                pass  # 종료 중

    def _render_line(self, index: int) -> None:
        if self.track is None:
            texts = ("반디가사 PC", self.status_note, "")
        elif not self.lines:
            label = (f"♪ {self.track.artist} - {self.track.title}"
                     if self.track.artist else f"♪ {self.track.title}")
            texts = (label, self.status_note, "")
        elif index < 0:
            label = (f"♪ {self.track.artist} - {self.track.title}"
                     if self.track.artist else f"♪ {self.track.title}")
            texts = (label,
                     self.status_note if "번역 중" in self.status_note else "", "")
        else:
            line = self.lines[index]
            # 번역이 원문과 같으면(한국어 곡) 중복 표시하지 않는다.
            texts = (line.text, "" if line.ko == line.text else line.ko, line.pron)
        changed = False
        for label, text in zip(
                (self.label_original, self.label_translation,
                 self.label_pronunciation), texts):
            if label.cget("text") != text:
                label.configure(text=text)
                changed = True
        if changed:
            self._place_overlay()

    # ------------------------------------------------------- 자동 실행/트레이
    def _apply_window_icon(self) -> None:
        """제어 창 아이콘을 모바일 앱과 같은 아이콘으로 바꾼다."""
        icon = bundled_icon_path()
        if icon.exists():
            try:
                self.root.iconbitmap(str(icon))
            except tk.TclError:
                pass

    def _ensure_tray(self) -> bool:
        """트레이 아이콘 생성. 이미 있거나 만들 수 없으면 그 여부를 반환."""
        if self.tray is not None:
            return True
        if sys.platform != "win32":
            return False
        try:
            self.tray = TrayIcon(self.root, bundled_icon_path(),
                                 on_open=self._show_control_window,
                                 on_quit=self._quit)
            return True
        except Exception:
            self.tray = None
            return False

    def _remove_tray(self) -> None:
        if self.tray is not None:
            self.tray.remove()
            self.tray = None

    def _on_autostart_toggle(self) -> None:
        enabled = bool(self.autostart_var.get())
        if not set_autostart(enabled):
            self.autostart_var.set(not enabled)  # 실패하면 체크를 되돌린다
            self._set_status("자동 실행 설정을 바꾸지 못했어요.")
            return
        self._collect_config()
        self._save_config()
        self._set_status("윈도우 시작 시 자동으로 실행돼요." if enabled
                         else "자동 실행을 껐어요.")

    def _on_close_to_tray_toggle(self) -> None:
        if self.close_to_tray_var.get():
            if not self._ensure_tray():
                self.close_to_tray_var.set(False)
                self._set_status("트레이 아이콘을 만들 수 없어요.")
                return
        else:
            self._remove_tray()
        self._collect_config()
        self._save_config()

    def _on_close(self) -> None:
        """닫기(X): 트레이 최소화 켜짐이면 제어 창만 숨기고 자막은 계속 표시."""
        tray_available = self._ensure_tray() if self.close_to_tray_var.get() else False
        if close_action(bool(self.close_to_tray_var.get()), tray_available) == "tray":
            self._collect_config()
            self._save_config()
            self.root.withdraw()
            return
        self._quit()

    def _quit(self) -> None:
        self._remove_tray()
        self.media_reader.close()
        self._collect_config()
        self._save_config()
        self.root.destroy()


def main(argv: list[str]) -> int:
    if "--self-check" in argv:
        print(f"platform={sys.platform}")
        print(f"auto-detect available={detect_mod.detection_available()}")
        print(f"gsmtc backend={media_mod.media_backend_name()}")
        print(f"data dir={default_data_dir()}")
        print(f"gemini key from env={'yes' if os.environ.get('GEMINI_API_KEY') else 'no'}")
        return 0
    enable_dpi_awareness()
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"GUI를 열 수 없어요 (디스플레이 필요): {exc}", file=sys.stderr)
        return 1
    BandiPC(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
