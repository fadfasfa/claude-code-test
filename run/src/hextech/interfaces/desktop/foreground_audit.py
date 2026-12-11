"""原生烟测的前台观测，仅记录窗口句柄和所属进程。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from typing import Any


FOREGROUND_CONTRACT = "desktop-owned-no-activate-v1"
EVENT_SYSTEM_FOREGROUND = 0x0003
_retained_hooks: dict[int, object] = {}
CHECKPOINT_PHASES = (
    "before_fixture", "fixtures_shown", "ui_initialized", "panel_mapped",
    "blocker_shown", "blocker_recovered", "topmost_blocker_shown", "topmost_blocker_recovered",
    "panel_hidden", "after_teardown",
)


def verified_foreground_report(report: object, *, owner_pid: object, foreground_unchanged: object) -> bool:
    if (not isinstance(report, dict) or report.get("contract") != FOREGROUND_CONTRACT
        or type(owner_pid) is not int or owner_pid <= 0 or report.get("owned_pid") != owner_pid
        or report.get("verified") is not True or report.get("foreground_lost") is not False
        or report.get("owned_foreground_count") != 0 or report.get("first_owned_foreground") is not None
        or type(foreground_unchanged) is not bool or report.get("foreground_unchanged") is not foreground_unchanged):
        return False
    checkpoints, transitions = report.get("checkpoints"), report.get("transitions")
    if (not isinstance(checkpoints, list) or len(checkpoints) != len(CHECKPOINT_PHASES)
        or not isinstance(transitions, list) or len(transitions) > 48
        or type(report.get("transition_count")) is not int or report["transition_count"] < len(transitions)):
        return False
    for item in (*checkpoints, *transitions):
        if (not isinstance(item, dict) or item.get("owned") is not False
            or type(item.get("hwnd")) is not int or item["hwnd"] < 0
            or type(item.get("pid")) is not int or item["pid"] < 0 or item["pid"] == owner_pid):
            return False
    if tuple(item.get("phase") for item in checkpoints) != CHECKPOINT_PHASES:
        return False
    before, after = checkpoints[0], checkpoints[-1]
    return (report.get("before") == before and report.get("after") == after
            and not (before["hwnd"] and not after["hwnd"]))


class DesktopForegroundAudit:
    def __init__(self) -> None:
        self.pid = os.getpid()
        self.checkpoints: list[dict[str, Any]] = []
        self.transitions: list[dict[str, Any]] = []
        self.transition_count = 0
        self.owned_foreground_count = 0
        self.first_owned_foreground: dict[str, Any] | None = None
        self._owned_windows: set[int] = set()

    def own(self, hwnd: int) -> None:
        if hwnd:
            self._owned_windows.add(hwnd)

    def record(self, hwnd: int, pid: int, *, phase: str = "") -> None:
        owned = bool(hwnd and (pid == self.pid or not pid and hwnd in self._owned_windows))
        record = {"hwnd": hwnd, "pid": pid, "owned": owned}
        if owned:
            self.owned_foreground_count += 1
            if self.first_owned_foreground is None:
                self.first_owned_foreground = {**record, "phase": phase or "native_foreground_event"}
        if phase:
            self.checkpoints.append({**record, "phase": phase})
        else:
            self.transition_count += 1
            if len(self.transitions) < 48:
                self.transitions.append(record)

    def summary(self) -> dict[str, Any]:
        before, after = self.checkpoints[0], self.checkpoints[-1]
        baseline = (before["hwnd"], before["pid"])
        external_changed = any(
            record["hwnd"] and record["pid"] and not record["owned"] and (record["hwnd"], record["pid"]) != baseline
            for record in (*self.checkpoints, *self.transitions)
        )
        foreground_lost = bool(before["hwnd"] and not after["hwnd"])
        return {
            "contract": FOREGROUND_CONTRACT,
            "owned_pid": self.pid,
            "before": before,
            "after": after,
            "checkpoints": list(self.checkpoints),
            "transitions": list(self.transitions),
            "transition_count": self.transition_count,
            "external_foreground_changed": external_changed,
            "foreground_unchanged": not self.transition_count and all(
                (record["hwnd"], record["pid"]) == baseline for record in self.checkpoints
            ),
            "owned_foreground_count": self.owned_foreground_count,
            "first_owned_foreground": self.first_owned_foreground,
            "foreground_lost": foreground_lost,
            "verified": self.owned_foreground_count == 0 and not foreground_lost,
        }


class NativeDesktopForegroundAudit(DesktopForegroundAudit):
    """用 WinEvent 收集检查点之间的短暂激活，查询函数独立于 fixture 注入。"""

    def __init__(self, *, gui_thread_id: int | None = None) -> None:
        super().__init__()
        import win32gui

        self._read_foreground = win32gui.GetForegroundWindow
        self._read_active = win32gui.GetActiveWindow
        self._pump = win32gui.PumpWaitingMessages
        self._win32 = ctypes.WinDLL("user32", use_last_error=True)
        get_thread_process = self._win32.GetWindowThreadProcessId
        get_thread_process.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        get_thread_process.restype = wintypes.DWORD
        self._get_thread_process = get_thread_process
        self._thread_id = gui_thread_id or ctypes.windll.kernel32.GetCurrentThreadId()
        callback_type = ctypes.WINFUNCTYPE(
            None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND,
            wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD,
        )

        @callback_type
        def on_foreground(_hook, _event, hwnd, object_id, child_id, thread_id, _time_ms):
            if hwnd and object_id == 0 and child_id == 0:
                self.record(int(hwnd), self._window_pid(hwnd) or (self.pid if thread_id == self._thread_id else 0))

        self._callback = on_foreground
        install = self._win32.SetWinEventHook
        install.argtypes = [
            wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, callback_type,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
        ]
        install.restype = wintypes.HANDLE
        self._remove = self._win32.UnhookWinEvent
        self._remove.argtypes = [wintypes.HANDLE]
        self._remove.restype = wintypes.BOOL
        self._hook = install(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None, self._callback, 0, 0, 0)
        if not self._hook:
            raise ctypes.WinError(ctypes.get_last_error())
        _retained_hooks[int(self._hook)] = self._callback

    def _window_pid(self, hwnd: int) -> int:
        if not hwnd:
            return 0
        pid = wintypes.DWORD()
        self._get_thread_process(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def checkpoint(self, phase: str, *, active_hwnd: int | None = None) -> None:
        self._pump()
        hwnd = int(self._read_foreground() or 0)
        self.record(hwnd, self._window_pid(hwnd), phase=phase)
        active = int(self._read_active() or 0) if active_hwnd is None else active_hwnd
        if active and active != hwnd and self._window_pid(active) == self.pid:
            self.owned_foreground_count += 1
            if self.first_owned_foreground is None:
                self.first_owned_foreground = {"hwnd": active, "pid": self.pid, "owned": True, "phase": phase}

    def close(self) -> None:
        if not self._remove(self._hook):
            raise ctypes.WinError(ctypes.get_last_error())
        _retained_hooks.pop(int(self._hook), None)
