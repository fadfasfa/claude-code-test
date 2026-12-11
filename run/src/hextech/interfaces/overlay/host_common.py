# ruff: noqa: F401
"""独立游戏内 overlay 的 Tk/Win32 窗口宿主。

本模块只负责透明置顶窗口、点击穿透、热键、游戏窗口跟随和本地事件渲染。
真实识别由 Vision sidecar 写入本地事件文件，host 不截图、不识别、不访问远端。

调用方: hextech_ui、tests.test_overlay_host_visibility、collect_runtime_diagnostics; 关键依赖: support.python_runtime、overlay.window、overlay.window_titles。
"""

from __future__ import annotations

from hextech.modules.session.python_environment import ensure_python_311_for_source


if __name__ == "__main__":
    ensure_python_311_for_source(module_name="hextech.interfaces.overlay.host")

import argparse
import ctypes
import json
import logging
import os
import queue
import threading
import tkinter as tk
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from hextech.modules.vision.window import (
    WindowProbeResult,
    configure_process_dpi_awareness,
    find_lol_game_window,
    is_scoreboard_key_down,
    is_window_foreground,
    is_window_renderable,
    probe_lol_game_window,
)
from hextech.modules.vision.window_titles import LOL_GAME_WINDOW_TITLE
from hextech.modules.data.ports.atomic import atomic_write_json
from hextech.interfaces.overlay.session_adapter import build_runtime_session
from hextech.contracts import GameSessionState, PresentationMode, VisionSlotState
from hextech.modules.session.evidence import build_evidence_bundle, write_evidence_bundle

from hextech.modules.data.overlay_source import (
    OverlayDataSource,
    SharedOverlayDataSource,
    apply_overlay_display_policy,
    prepare_shared_overlay_data,
    source_has_private_stats,
)
from .gameflow import GameflowState, lcu_scanner_configured, probe_gameflow_state
from .renderer import build_render_model, build_render_model_from_session, draw_overlay_frame
from hextech.modules.vision.runtime_paths import overlay_runtime_state_path


logger = logging.getLogger(__name__)

GWL_EXSTYLE = -20
GWL_WNDPROC = -4
GA_ROOT = 2
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
SW_SHOWNOACTIVATE = 4
HOTKEY_MODE_ID = 0x484A
MOD_ALT = 0x0001
VK_MENU = 0x12
WM_HOTKEY = 0x0312
WM_MOUSEACTIVATE = 0x0021
WM_QUIT = 0x0012
MA_NOACTIVATE = 3
HOTKEY_FALLBACK_POLL_SECONDS = 0.05
HOTKEY_FALLBACK_DEBOUNCE_SECONDS = 0.3
OVERLAY_EXIT_POLL_MS = 100
RENDER_ERROR_BACKOFF_AFTER = 3
RENDER_ERROR_BACKOFF_MAX_MS = 30_000
RECENT_CONTEXT_HOLD_SECONDS = 8.0
VISIBILITY_FALLBACK_POLL_MS = 250
GAMEFLOW_REFRESH_SECONDS = 1.0
FOREGROUND_EVENT_DRAIN_MS = 100
VISIBILITY_DIAGNOSTIC_LOG_SECONDS = 30.0
HOST_VISIBILITY_STATUS_HEARTBEAT_SECONDS = 2.0
EVENT_SYSTEM_FOREGROUND = 0x0003
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002
LRESULT = getattr(wintypes, "LRESULT", ctypes.c_ssize_t)
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
WINEVENTPROC = ctypes.WINFUNCTYPE(
    None,
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.HWND,
    wintypes.LONG,
    wintypes.LONG,
    wintypes.DWORD,
    wintypes.DWORD,
)
OVERLAY_READY_FILE_ENV = "HEXTECH_OVERLAY_READY_FILE"
OVERLAY_READY_TOKEN_ENV = "HEXTECH_OVERLAY_READY_TOKEN"
OVERLAY_EXIT_FILE_ENV = "HEXTECH_OVERLAY_EXIT_FILE"
GAME_OVERLAY_VISIBILITY_FILE = Path(overlay_runtime_state_path("game_overlay_visibility.v1.json"))

class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


def _draw_waiting_status(canvas: tk.Canvas, reason: str) -> None:
    """非选择态只显示轻量提示，不能把空事件重新解释为三张检测中卡片。"""

    message = {
        "selection_completed": "海克斯选择已完成，等待下一次选择",
        "waiting_context": "等待英雄上下文",
        "waiting_gameflow": "等待游戏状态",
    }.get(reason, "等待海克斯选择")
    canvas.delete("all")
    canvas.create_rectangle(8, 8, 420, 42, fill="#010A13", outline="#785A28")
    canvas.create_text(
        20,
        25,
        text=message,
        fill="#F0E6D2",
        anchor="w",
        font=("Microsoft YaHei UI", 11, "bold"),
    )


def _drain_hotkey_requests(request_queue: "queue.Queue[str]", visibility: dict[str, Any]) -> None:
    while True:
        try:
            request = request_queue.get_nowait()
        except queue.Empty:
            return
        if request == "toggle_mode":
            visibility["display_mode"] = (
                "compact" if visibility.get("display_mode") == "expanded" else "expanded"
            )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Hextech game overlay host。")
    parser.add_argument("--game-overlay", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--diagnostic", action="store_true", help="记录去重诊断日志，不绘制状态 UI。")
    parser.add_argument("--self-check", action="store_true", help="执行无 GUI overlay 入口自检后退出。")
    parser.add_argument("--presentation-smoke", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--acceptance-screenshot", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--acceptance-width", type=int, default=1280, help=argparse.SUPPRESS)
    parser.add_argument("--acceptance-height", type=int, default=720, help=argparse.SUPPRESS)
    parser.add_argument(
        "--acceptance-display-mode",
        choices=("compact", "expanded"),
        help=argparse.SUPPRESS,
    )
    return parser


class HotkeyController:
    """保存全局热键线程状态，便于主线程退出时发 WM_QUIT 收尾。"""

    def __init__(self, request_queue: "queue.Queue[str]") -> None:
        self.request_queue = request_queue
        self.thread_id = 0
        self.ready = threading.Event()
        self.stop_requested = threading.Event()
        self.mode = "starting"
        self.thread: threading.Thread | None = None


@dataclass(frozen=True)
class OverlayVisibilitySnapshot:
    """host 自有的窗口生命周期快照；不包含视觉识别结果。"""

    user_enabled: bool
    gameflow_in_progress: bool
    gameflow_state: str
    game_hwnd: int | None
    game_rect: tuple[int, int, int, int] | None
    game_renderable: bool
    game_foreground: bool
    visible: bool
    reason: str
    updated_at: float


class GameflowPoller:
    """后台刷新 gameflow 缓存，避免 Tk render tick 发起 HTTP/进程扫描。"""

    def __init__(
        self,
        *,
        probe: Callable[[], GameflowState | bool] = probe_gameflow_state,
        interval_seconds: float = GAMEFLOW_REFRESH_SECONDS,
    ) -> None:
        self._probe = probe
        self._interval_seconds = max(0.2, float(interval_seconds))
        self._lock = threading.Lock()
        self._stop_requested = threading.Event()
        self._thread: threading.Thread | None = None
        self._state = GameflowState.UNKNOWN
        self._checked_at = 0.0
        self._last_error_type = ""
        self._consecutive_failures = 0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_requested.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="hextech-gameflow-poller")
        self._thread.start()

    def stop(self, timeout_seconds: float = 2.0) -> None:
        self._stop_requested.set()
        if self._thread is not None:
            self._thread.join(timeout=max(0.0, float(timeout_seconds)))

    def current(self) -> tuple[GameflowState, float]:
        with self._lock:
            return self._state, self._checked_at

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self._state.value,
                "checked_at": self._checked_at,
                "last_error_type": self._last_error_type,
                "consecutive_failures": self._consecutive_failures,
            }

    def _run(self) -> None:
        while not self._stop_requested.is_set():
            try:
                raw_state = self._probe()
                state = raw_state if isinstance(raw_state, GameflowState) else (
                    GameflowState.IN_PROGRESS if raw_state else GameflowState.NOT_IN_PROGRESS
                )
                error_type = ""
                consecutive_failures = 0
            except Exception as exc:
                logger.debug("刷新 gameflow 缓存失败。", exc_info=True)
                state = GameflowState.UNKNOWN
                error_type = exc.__class__.__name__
                consecutive_failures = self._consecutive_failures + 1
            checked_at = time.time()
            with self._lock:
                self._state = state
                self._checked_at = checked_at
                self._last_error_type = error_type
                self._consecutive_failures = consecutive_failures
            self._stop_requested.wait(self._interval_seconds)


class WindowTargetPoller:
    """后台刷新 LoL 游戏窗口缓存，避免 Tk render tick 枚举进程窗口。"""

    def __init__(
        self,
        window_titles: list[str],
        *,
        finder: Callable[..., WindowProbeResult | tuple[int, tuple[int, int, int, int]] | None] = probe_lol_game_window,
        initial_target: tuple[int, tuple[int, int, int, int]] | None = None,
        interval_seconds: float = 0.35,
    ) -> None:
        self._window_titles = list(window_titles)
        self._finder = finder
        self._interval_seconds = max(0.1, float(interval_seconds))
        self._lock = threading.Lock()
        self._stop_requested = threading.Event()
        self._thread: threading.Thread | None = None
        self._target = initial_target
        self._probe_status = "found" if initial_target is not None else "missing"
        self._last_probe_at = 0.0
        self._last_success_at = 0.0
        self._last_error_type = ""
        self._consecutive_failures = 0
        self._game_instance_id = ""
        self._process_id = 0
        self._process_started_at = 0.0
        self._identity_quality = "unavailable"
        self._game_window_mode_status = "unknown"
        self._game_window_mode = "unknown"
        self._game_window_mode_reason = "game_window_mode_unknown"
        self._game_window_mode_source = "game_cfg"
        self._game_window_mode_observed_at = 0.0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_requested.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="hextech-window-target-poller")
        self._thread.start()

    def stop(self, timeout_seconds: float = 2.0) -> None:
        self._stop_requested.set()
        if self._thread is not None:
            self._thread.join(timeout=max(0.0, float(timeout_seconds)))

    def current(self) -> tuple[int, tuple[int, int, int, int]] | None:
        with self._lock:
            return self._target

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "probe_status": self._probe_status,
                "target": self._target,
                "last_probe_at": self._last_probe_at,
                "last_success_at": self._last_success_at,
                "last_error_type": self._last_error_type,
                "consecutive_failures": self._consecutive_failures,
                "game_instance_id": self._game_instance_id,
                "process_id": self._process_id,
                "process_started_at": self._process_started_at,
                "identity_quality": self._identity_quality,
                "game_window_mode_status": self._game_window_mode_status,
                "game_window_mode": self._game_window_mode,
                "game_window_mode_reason": self._game_window_mode_reason,
                "game_window_mode_source": self._game_window_mode_source,
                "game_window_mode_observed_at": self._game_window_mode_observed_at,
            }

    @staticmethod
    def _normalize_probe(
        value: WindowProbeResult | tuple[int, tuple[int, int, int, int]] | None,
    ) -> WindowProbeResult:
        if isinstance(value, WindowProbeResult):
            return value
        if value is None:
            return WindowProbeResult(status="missing", observed_at=time.time())
        return WindowProbeResult(
            status="found",
            hwnd=int(value[0]),
            client_rect=value[1],
            observed_at=time.time(),
            # 兼容测试/旧 finder 的 tuple 返回；真实 finder 必须携带显式模式。
            game_window_mode_status="supported",
            game_window_mode="borderless",
            game_window_mode_reason="",
        )

    def _run(self) -> None:
        while not self._stop_requested.is_set():
            try:
                probe = self._normalize_probe(self._finder(window_titles=self._window_titles))
            except Exception as exc:
                logger.debug("刷新 LoL 游戏窗口缓存失败。", exc_info=True)
                probe = WindowProbeResult(
                    status="error",
                    observed_at=time.time(),
                    error_type=exc.__class__.__name__,
                )
            with self._lock:
                self._last_probe_at = float(probe.observed_at or time.time())
                self._probe_status = probe.status
                if probe.status == "error":
                    self._last_error_type = probe.error_type or "WindowProbeError"
                    self._consecutive_failures += 1
                else:
                    self._last_success_at = self._last_probe_at
                    self._last_error_type = ""
                    self._consecutive_failures = 0
                    self._target = probe.target
                    self._game_instance_id = str(probe.game_instance_id or "")
                    self._process_id = int(probe.process_id or 0)
                    self._process_started_at = float(probe.process_started_at or 0.0)
                    self._identity_quality = str(probe.identity_quality or "unavailable")
                    mode_status = str(probe.game_window_mode_status or "unknown")
                    mode_reason = str(probe.game_window_mode_reason or "")
                    if not mode_reason and mode_status == "unsupported":
                        mode_reason = "unsupported_fullscreen_mode"
                    elif not mode_reason and mode_status in {"unknown", "error"}:
                        mode_reason = "game_window_mode_unknown"
                    self._game_window_mode_status = mode_status
                    self._game_window_mode = str(probe.game_window_mode or "unknown")
                    self._game_window_mode_reason = mode_reason
                    self._game_window_mode_source = str(
                        probe.game_window_mode_source or "game_cfg"
                    )
                    self._game_window_mode_observed_at = float(
                        probe.game_window_mode_observed_at or self._last_probe_at
                    )
            self._stop_requested.wait(self._interval_seconds)


class ForegroundEventHook:
    """保存 WinEvent hook 回调引用，防止 ctypes callback 被回收。"""

    def __init__(self, handle: int, callback: Any) -> None:
        self.handle = int(handle or 0)
        self.callback = callback
