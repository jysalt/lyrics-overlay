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
    parse_time_input,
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
MEDIA_POLL_SEC = 2.0  # GSMTC 실제 재생 위치 폴링
# GSMTC 실제 위치와 시계가 이만큼 벌어지면 교정한다. 예전 1.5초 기준은
# 감지 지연(최대 1.2초)으로 생긴 초기 오차를 그대로 남겨 곡 내내 틀어졌다.
MEDIA_DRIFT_THRESHOLD_MS = 600
TICK_INTERVAL_MS = 100  # 줄 전환 표시 지연을 줄인다 (값 바뀔 때만 갱신하므로 가볍다)
ABSENCE_PAUSE_SEC = 15.0  # 감지 창이 사라진 지 이만큼 지나면 시계 일시정지

# Windows 확장 창 스타일 (자막 오버레이 전용)
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080   # 작업 표시줄/Alt+Tab/작업 보기에 안 뜸
WS_EX_APPWINDOW = 0x00040000    # 작업 표시줄에 강제로 뜨게 함 (오버레이에선 제거)
WS_EX_TRANSPARENT = 0x00000020  # 클릭 통과
WS_EX_LAYERED = 0x00080000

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
    """
    style = (style | WS_EX_TOOLWINDOW | WS_EX_LAYERED) & ~WS_EX_APPWINDOW
    if click_through:
        style |= WS_EX_TRANSPARENT
    else:
        style &= ~WS_EX_TRANSPARENT
    return style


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
                           screen_w: int, screen_h: int) -> tuple[int, int]:
    """자막 띠 위치를 화면 안으로 제한한다. (x, 아래쪽 y)"""
    return (max(0, min(int(x), max(0, screen_w - width))),
            max(height, min(int(bottom), screen_h)))


def moved_overlay_position(x: int, bottom: int, dx: int, dy: int, width: int,
                           height: int, screen_w: int,
                           screen_h: int) -> tuple[int, int]:
    """위치 조정 버튼용: dx/dy만큼 옮긴 뒤 화면 안으로 제한한다."""
    return clamp_overlay_position(x + dx, bottom + dy, width, height,
                                  screen_w, screen_h)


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


def same_track(a: Track | None, b: Track | None) -> bool:
    """소스가 달라도 같은 곡인지 (GSMTC vs 창 제목 감지 충돌 방지)."""
    if a is None or b is None:
        return False
    if a.title.strip().lower() != b.title.strip().lower():
        return False
    aa, bb = a.artist.strip().lower(), b.artist.strip().lower()
    return not aa or not bb or aa == bb or aa in bb or bb in aa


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
        self.manual_override = False
        # 창 제목 감지로 시작해 실제 위치를 아직 모르는 상태인지.
        # 첫 GSMTC 세션이 오면 무조건 그 위치로 맞춘다.
        self._awaiting_position_sync = False
        self._media_wake = threading.Event()  # 새 곡 감지 시 GSMTC 즉시 조회
        self.paused_by_source = False
        self.paused_by_absence = False
        self._manual_paused = False  # Space 수동 일시정지는 자동 재개로 풀지 않는다
        self._last_gsmtc_pause_at = 0.0  # GSMTC 일시정지 보고 시각 (monotonic)
        self.last_seen_at = 0.0
        self.last_line_index = -2  # 강제 갱신용 센티넬
        self._last_position_text = None  # UI 틱에서 값 바뀔 때만 갱신
        self._last_pause_text = None
        self.result_queue: queue.Queue = queue.Queue()

        families = set(tkfont.families(root))
        self.font_family = "Malgun Gothic" if "Malgun Gothic" in families else "TkDefaultFont"
        self.overlay_font_family = pick_dot_font(families)
        self.song_detected = False  # 곡이 감지될 때만 자막 띠를 보여준다

        self._build_control_window()
        self._build_overlay()
        self._apply_settings()
        self._refresh_overlay_visibility()  # 시작 시 곡이 없으면 숨김
        self._set_status(self._initial_status())

        self.media_queue: queue.Queue = queue.Queue()
        self.media_reader = media_mod.MediaSessionReader()
        # 폴링 스레드는 여기서 딱 1개만 만든다. (_tick에서 만들면 0.2초마다 늘어남)
        threading.Thread(target=self._media_poll_loop, daemon=True,
                         name="media-poll").start()
        self.root.after(TICK_INTERVAL_MS, self._tick)
        self.root.after(0, self._poll_detection)  # 첫 감지는 바로 (초기 지연 제거)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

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
            return "자동 감지는 Windows에서만 동작해요. 수동 입력으로 곡을 지정하세요."
        if not self.api_key:
            return "곡을 감지하면 원문 가사를 표시해요. 번역을 원하면 Gemini API 키를 넣어주세요."
        return "Spotify / YouTube Music 창 제목으로 현재 곡을 감지하는 중…"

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
        root.minsize(480, 580)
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

        # 재생 제어
        controls = ttk.Frame(frame)
        controls.pack(anchor="w", **pad)
        self.pause_button = ttk.Button(controls, text="일시정지 (Space)", style="Accent.TButton",
                                       command=self._toggle_pause)
        self.pause_button.pack(side="left", padx=2)
        ttk.Button(controls, text="처음부터 (R)", command=self._restart).pack(side="left", padx=2)
        ttk.Button(controls, text="가사 다시 불러오기", command=self._reload_lyrics).pack(side="left", padx=2)

        sync = ttk.Frame(frame)
        sync.pack(anchor="w", **pad)
        ttk.Label(sync, text="싱크 보정").pack(side="left")
        ttk.Button(sync, text="-0.5초 [", width=9,
                   command=lambda: self._adjust_sync(-500)).pack(side="left", padx=2)
        ttk.Button(sync, text="+0.5초 ]", width=9,
                   command=lambda: self._adjust_sync(500)).pack(side="left", padx=2)
        self.sync_var = tk.StringVar()
        ttk.Label(sync, textvariable=self.sync_var).pack(side="left", padx=4)
        ttk.Button(sync, text="초기화", width=7,
                   command=lambda: self._set_sync(0)).pack(side="left")
        self._refresh_sync_label()
        big_sync = ttk.Frame(frame)
        big_sync.pack(anchor="w", **pad)
        for label, delta in (("-5초", -5000), ("-1초", -1000), ("+1초", 1000), ("+5초", 5000)):
            ttk.Button(big_sync, text=label, width=7,
                       command=lambda d=delta: self._adjust_sync(d)).pack(side="left", padx=2)
        ttk.Button(big_sync, text="다음 줄 시작에 맞추기 (N)",
                   command=self._snap_to_next_line).pack(side="left", padx=6)

        seek = ttk.Frame(frame)
        seek.pack(anchor="w", **pad)
        ttk.Label(seek, text="위치 이동 (분:초)").pack(side="left")
        self.seek_var = tk.StringVar()
        ttk.Entry(seek, textvariable=self.seek_var, width=9).pack(side="left", padx=4)
        ttk.Button(seek, text="이동", command=self._seek).pack(side="left")

        ttk.Separator(frame).pack(fill="x", pady=10)

        # 수동 입력
        ttk.Label(frame, text="수동 곡 입력 (자동 감지가 안 될 때)", style="Section.TLabel").pack(anchor="w", **pad)
        manual = ttk.Frame(frame)
        manual.pack(anchor="w", **pad)
        ttk.Label(manual, text="아티스트").grid(row=0, column=0, sticky="e", padx=2, pady=2)
        self.manual_artist_var = tk.StringVar()
        ttk.Entry(manual, textvariable=self.manual_artist_var, width=34).grid(row=0, column=1, pady=2)
        ttk.Label(manual, text="곡 제목").grid(row=1, column=0, sticky="e", padx=2, pady=2)
        self.manual_title_var = tk.StringVar()
        title_entry = ttk.Entry(manual, textvariable=self.manual_title_var, width=34)
        title_entry.grid(row=1, column=1, pady=2)
        title_entry.bind("<Return>", lambda _e: self._start_manual())
        ttk.Label(manual, text="길이(초, 선택)").grid(row=2, column=0, sticky="e", padx=2, pady=2)
        self.manual_duration_var = tk.StringVar()
        ttk.Entry(manual, textvariable=self.manual_duration_var, width=10).grid(
            row=2, column=1, sticky="w", pady=2)
        manual_buttons = ttk.Frame(frame)
        manual_buttons.pack(anchor="w", **pad)
        ttk.Button(manual_buttons, text="이 곡으로 시작 (지금부터 0초)", style="Accent.TButton",
                   command=self._start_manual).pack(side="left", padx=2)
        ttk.Button(manual_buttons, text="자동 감지로 복귀",
                   command=self._resume_auto).pack(side="left", padx=2)
        self.auto_detect_var = tk.BooleanVar(value=bool(self.config["auto_detect"]))
        ttk.Checkbutton(frame, text="자동 감지 켜기", variable=self.auto_detect_var,
                        command=self._on_auto_detect_toggle).pack(anchor="w", **pad)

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

        # 위치 조정: 클릭 통과가 켜져 있거나 배경이 투명해 드래그가
        # 안 잡힐 때도 여기서 옮길 수 있다. 곡이 없을 때는 잠깐 미리 보여준다.
        position_row = ttk.Frame(frame)
        position_row.pack(anchor="w", **pad)
        ttk.Label(position_row, text="자막 위치").pack(side="left", padx=2)
        for label, dx, dy in (("←", -20, 0), ("↑", 0, -20),
                              ("↓", 0, 20), ("→", 20, 0)):
            ttk.Button(position_row, text=label, width=3,
                       command=lambda dx=dx, dy=dy: self._move_overlay(dx, dy)
                       ).pack(side="left", padx=1)
        ttk.Button(position_row, text="가운데 아래로",
                   command=self._reset_overlay_position).pack(side="left", padx=4)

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
            root.after(150, lambda: root.attributes("-topmost", False))
        except tk.TclError:
            pass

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
        screen_w = self.overlay.winfo_screenwidth()
        screen_h = self.overlay.winfo_screenheight()
        x, bottom = clamp_overlay_position(
            self.overlay_x, self.overlay_bottom, self.overlay_width,
            height, screen_w, screen_h)
        self.overlay_x, self.overlay_bottom = x, bottom
        geometry = f"{self.overlay_width}x{height}+{x}+{bottom - height}"
        self.overlay_bg.geometry(geometry)  # 배경/글자 창 위치·크기 동기화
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

    def _move_overlay(self, dx: int, dy: int) -> None:
        """설정 창 위치 버튼으로 자막 띠를 옮기고 바로 저장한다."""
        height = self._overlay_height()
        self.overlay_x, self.overlay_bottom = moved_overlay_position(
            self.overlay_x, self.overlay_bottom, dx, dy, self.overlay_width,
            height, self.overlay.winfo_screenwidth(),
            self.overlay.winfo_screenheight())
        self._place_overlay()
        self._collect_config()
        self._save_config()
        self._show_position_preview()

    def _reset_overlay_position(self) -> None:
        screen_w = self.overlay.winfo_screenwidth()
        screen_h = self.overlay.winfo_screenheight()
        self.overlay_x = (screen_w - self.overlay_width) // 2
        self.overlay_bottom = screen_h - 70
        self._place_overlay()
        self._collect_config()
        self._save_config()
        self._show_position_preview()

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

    def _start_track(self, track: Track, *, manual: bool = False, position_ms: int = 0,
                     playing: bool = True, position_known: bool = False) -> None:
        self.track = track
        self.song_detected = True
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
        self.clock.start(position_ms)
        if not playing:
            self.clock.pause()
        label = f"{track.artist} - {track.title}" if track.artist else track.title
        self.track_var.set(f"♪ {label}  ({track.source})")
        self._set_status("가사 불러오는 중…")
        self._load_lyrics_async()

    def _reload_lyrics(self) -> None:
        if self.track is None:
            self._set_status("먼저 곡을 감지하거나 수동으로 입력하세요.")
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

        def on_raw_ready(resolved: ResolvedLyrics) -> None:
            self.result_queue.put((generation, resolved))

        def worker() -> None:
            try:
                resolved = load_lyrics(track, api_key, model, self.cache,
                                       on_raw_ready=on_raw_ready)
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
            try:
                session = self.media_reader.read()
            except Exception:
                session = None  # 조회 오류로 폴링 스레드가 죽으면 안 된다
            self.media_queue.put(session)
            # 평소엔 MEDIA_POLL_SEC 간격, 새 곡이 감지되면 깨워서 즉시 조회.
            self._media_wake.wait(MEDIA_POLL_SEC)
            self._media_wake.clear()

    def _drain_media_session(self) -> None:
        session = None
        try:
            while True:
                item = self.media_queue.get_nowait()
                if item is not None:
                    session = item  # 실패(None)가 직전 성공을 덮지 않게
        except queue.Empty:
            pass
        if session is None or self.manual_override or not self.auto_detect_var.get():
            return
        from lyrics_core import clean_artist_name, clean_track_title
        track = Track(title=clean_track_title(session.title),
                      artist=clean_artist_name(session.artist),
                      duration_sec=session.end_ms // 1000, source="media_session")
        if not track.title:
            return
        # 위치값은 PowerShell이 계산한 시점 기준이라, 전송/큐/틱 동안
        # 지난 시간만큼 더해 현재 위치로 보정한다.
        position_ms = session.effective_position_ms()
        action = session_action(session.playing, same_track(self.track, track))
        if action == "ignore":
            return  # 일시정지된 다른 곡 세션은 현재 곡을 가로채지 않는다
        if action == "start":
            self._start_track(track, position_ms=position_ms,
                              playing=session.playing, position_known=True)
            self._set_status("실제 재생 위치로 싱크를 맞췄어요.")
            return
        # 같은 곡: 창 제목 감지로 시작했으면 첫 세션에서 무조건 맞추고,
        # 이후에는 실제 위치와 기준 이상 벌어질 때만 교정한다.
        self.last_seen_at = time.monotonic()
        if not self.song_detected:
            self.song_detected = True
            self._refresh_overlay_visibility()
        if session.playing:
            self.paused_by_source = False
            if not self.clock.playing and not self._manual_paused:
                self.clock.resume()
        else:
            # YouTube Music 창 제목은 일시정지해도 그대로라, 일시정지
            # 판단은 GSMTC가 우선이다. 보고 시각을 남겨 창 제목 감지가
            # 곧바로 재개해 버리지 않게 한다.
            self._last_gsmtc_pause_at = time.monotonic()
            self.paused_by_source = True
            if self.clock.playing:
                self.clock.pause()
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
        detection = detect_mod.detect_current()
        now = time.monotonic()

        if detection is not None and detection.playing and detection.track is not None:
            if not same_track(self.track, detection.track):
                self._start_track(detection.track)
            else:
                self.last_seen_at = now
                if not self.song_detected:
                    self.song_detected = True
                    self._refresh_overlay_visibility()
                # GSMTC가 방금 일시정지를 보고했으면 창 제목만으로 재개하지
                # 않는다. (제목은 일시정지해도 그대로라 재생 증거가 못 된다.
                #  GSMTC가 죽은 경우를 위해 4초 지나면 재개를 허용한다.)
                gsmtc_recently_paused = now - self._last_gsmtc_pause_at < 4.0
                if ((self.paused_by_source or self.paused_by_absence)
                        and not self._manual_paused
                        and not gsmtc_recently_paused):
                    self.paused_by_source = False
                    self.paused_by_absence = False
                    self.clock.resume()
                    self._set_status("재생 재개 감지")
            return

        if detection is not None and not detection.playing:
            # Spotify 일시정지 등: 같은 소스의 곡이 재생 중이면 시계를 멈춘다.
            if (self.track is not None and detection.source == self.track.source
                    and self.clock.playing):
                self.clock.pause()
                self.paused_by_source = True
                self._set_status("일시정지 감지 (시계 정지)")
            # 일시정지여도 곡이 감지된 상태이므로 자막 띠는 유지한다.
            if self.track is not None and not self.song_detected:
                self.song_detected = True
                self._refresh_overlay_visibility()
            return

        # 아무 창도 감지되지 않음: 음악 창을 닫은 경우 등으로 보고
        # 일정 시간 뒤 시계를 멈춘다 (다시 나타나면 재개).
        if (self.track is not None and self.clock.playing
                and now - self.last_seen_at > ABSENCE_PAUSE_SEC):
            self.clock.pause()
            self.paused_by_absence = True
            self.song_detected = False
            self._refresh_overlay_visibility()
            self._set_status("재생 창이 사라져 시계를 멈췄어요. Space로 수동 재개할 수 있어요.")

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

    def _seek(self) -> None:
        position = parse_time_input(self.seek_var.get())
        if position is None:
            self._set_status("위치는 '1:23' 형식으로 입력하세요.")
            return
        self.clock.seek(position)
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

    def _start_manual(self) -> None:
        title = self.manual_title_var.get().strip()
        artist = self.manual_artist_var.get().strip()
        if not title:
            self._set_status("곡 제목을 입력하세요.")
            return
        try:
            duration = int(self.manual_duration_var.get().strip() or 0)
        except ValueError:
            duration = 0
        self._start_track(
            Track(title=title, artist=artist, duration_sec=max(0, duration), source="manual"),
            manual=True,
        )

    def _resume_auto(self) -> None:
        self.manual_override = False
        self.auto_detect_var.set(True)
        self._set_status("자동 감지로 복귀했어요.")
        self._poll_detection_once()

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
            self._drain_media_session()
            self._drain_results()
            position = self.clock.position_ms()
            state = "재생 중" if self.clock.playing else "정지"
            total = f" / {format_ms(self.lines[-1].time_ms)}" if self.lines else ""
            position_text = f"{format_ms(position)}{total} · {state}"
            if position_text != self._last_position_text:
                self._last_position_text = position_text
                self.position_var.set(position_text)
            pause_text = ("재개 (Space)" if not self.clock.playing and self.track
                          else "일시정지 (Space)")
            if pause_text != self._last_pause_text:
                self._last_pause_text = pause_text
                self.pause_button.configure(text=pause_text)

            index = find_active_index(self.lines, position) if self.lines else -1
            if index != self.last_line_index:
                self.last_line_index = index
                self._render_line(index)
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

    def _on_close(self) -> None:
        self.media_reader.close()
        self._collect_config()
        self._save_config()
        self.root.destroy()


def main(argv: list[str]) -> int:
    if "--self-check" in argv:
        print(f"platform={sys.platform}")
        print(f"auto-detect available={detect_mod.detection_available()}")
        print(f"data dir={default_data_dir()}")
        print(f"gemini key from env={'yes' if os.environ.get('GEMINI_API_KEY') else 'no'}")
        return 0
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
