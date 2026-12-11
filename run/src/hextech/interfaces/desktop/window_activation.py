"""约束当前 GUI 线程的 Tk 首次初始化与后续窗口重建。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import gc
import sys
from threading import local
import time
import traceback
from typing import ParamSpec, TypeVar
from uuid import uuid4


_retained_hooks: dict[int, object] = {}
_tk_thread = local()
_GuiArgs = ParamSpec("_GuiArgs")
_GuiResult = TypeVar("_GuiResult")


class TkDesktopRestoreError(RuntimeError):
    """Tk GUI 线程仍在临时桌面，必须结束启动。"""


def run_owned_tk_job(callback: Callable[_GuiArgs, _GuiResult], /,
                     *args: _GuiArgs.args, **kwargs: _GuiArgs.kwargs) -> _GuiResult:
    """让 Tcl 解释器及引用它的循环对象在 GUI 线程离开前完成析构。"""
    import tkinter as tk

    existing_root = getattr(tk, "_default_root", None)
    try:
        return callback(*args, **kwargs)
    except BaseException as exc:
        # Future 保留 traceback。释放其帧里的 Tk 引用，同时保留错误类型、原因和位置。
        traceback.clear_frames(exc.__traceback__)
        raise
    finally:
        root = getattr(tk, "_default_root", None)
        if root is not None and root is not existing_root:
            try:
                root.destroy()
            except tk.TclError:
                # 窗口已原生销毁时 Tcl 可能先拒绝重复 destroy。
                pass
        del root
        gc.collect()


def _restore_tk_thread_desktop(desktop) -> None:
    import pywintypes
    import win32gui
    from winerror import ERROR_BUSY

    deadline = time.monotonic() + 0.1
    while True:
        try:
            desktop.SetThreadDesktop()
            return
        except pywintypes.error as exc:
            if exc.winerror != ERROR_BUSY or time.monotonic() >= deadline:
                raise TkDesktopRestoreError("无法恢复 Tk GUI 线程的 Windows 桌面") from exc
            # Tk 解释器已销毁，处理其临时桌面队列中尚待收尾的原生消息。
            win32gui.PumpWaitingMessages()
            time.sleep(0.01)


def initialize_tk_without_foreground_activation() -> None:
    """在未显示的桌面初始化 Tk 的线程级窗口管理器。"""
    if sys.platform != "win32" or getattr(_tk_thread, "initialized", False):
        return
    import tkinter as tk
    import win32api
    import win32con
    import win32service

    original = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
    try:
        private = win32service.CreateDesktop(
            f"HextechTkBootstrap_{uuid4().hex}", 0,
            win32con.DESKTOP_CREATEWINDOW | win32con.DESKTOP_READOBJECTS | win32con.DESKTOP_WRITEOBJECTS,
            None,
        )
        attached = False
        try:
            private.SetThreadDesktop()
            attached = True
            try:
                # Tk 8.6.12 的首个 UpdateWrapper 会直接调用 SetActiveWindow。
                # 该标记按线程保存。先在临时桌面映射并销毁一个根，再创建真实 UI。
                root = tk.Tk()
                try:
                    root.geometry("1x1+0+0")
                    root.update_idletasks()
                finally:
                    try:
                        root.destroy()
                    finally:
                        # Tcl 解释器析构后，Tk 才释放隐含主题和输入窗口。
                        del root
            finally:
                _restore_tk_thread_desktop(original)
                attached = False
        finally:
            if attached:
                # Windows 会拒绝关闭仍有线程绑定的桌面，句柄交给进程退出回收。
                private.Detach()
            else:
                private.CloseDesktop()
    finally:
        # GetThreadDesktop 返回借用句柄，由 Windows 管理其生命周期。
        original.Detach()
    _tk_thread.initialized = True


@contextmanager
def suppress_desktop_activation() -> Iterator[None]:
    if not hasattr(ctypes, "WinDLL"):
        yield
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    next_hook = user32.CallNextHookEx
    next_hook.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    next_hook.restype = ctypes.c_ssize_t

    class CreateStruct(ctypes.Structure):
        _fields_ = [("params", ctypes.c_void_p), ("instance", wintypes.HINSTANCE),
                    ("menu", wintypes.HMENU), ("parent", wintypes.HWND),
                    ("cy", ctypes.c_int), ("cx", ctypes.c_int), ("y", ctypes.c_int), ("x", ctypes.c_int),
                    ("style", wintypes.LONG), ("name", ctypes.c_void_p), ("class_name", ctypes.c_void_p),
                    ("ex_style", wintypes.DWORD)]

    class CreateWindow(ctypes.Structure):
        _fields_ = [("create", ctypes.POINTER(CreateStruct)), ("insert_after", wintypes.HWND)]
    created: list[tuple[int, bool, bool]] = []
    get_style = user32.GetWindowLongPtrW
    get_style.argtypes = [wintypes.HWND, ctypes.c_int]
    get_style.restype = ctypes.c_ssize_t
    set_style = user32.SetWindowLongPtrW
    set_style.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    set_style.restype = ctypes.c_ssize_t

    @callback_type
    def callback(code, wparam, lparam):
        if code == 3 and lparam:
            creation = ctypes.cast(lparam, ctypes.POINTER(CreateWindow)).contents.create.contents
            if not creation.style & 0x40000000:  # 新顶层在创建时就获得保护。
                created.append((int(wparam), bool(creation.style & 0x08000000), bool(creation.ex_style & 0x08000000)))
                creation.style |= 0x08000000
                creation.ex_style |= 0x08000000
                set_style(wparam, -16, get_style(wparam, -16) | 0x08000000)
                set_style(wparam, -20, get_style(wparam, -20) | 0x08000000)
        # 不否决已经开始的HCBT_ACTIVATE，否则Windows可能把旧前台清空为NULL。
        return next_hook(None, code, wparam, lparam)

    install = user32.SetWindowsHookExW
    install.argtypes = [ctypes.c_int, callback_type, wintypes.HINSTANCE, wintypes.DWORD]
    install.restype = wintypes.HANDLE
    remove = user32.UnhookWindowsHookEx
    remove.argtypes = [wintypes.HANDLE]
    remove.restype = wintypes.BOOL
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    handle = install(5, callback, None, kernel32.GetCurrentThreadId())
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    _retained_hooks[int(handle)] = callback
    try:
        yield
    finally:
        if not remove(handle):
            # 若OS未释放hook，保留回调地址，避免悬空的native callback。
            raise ctypes.WinError(ctypes.get_last_error())
        _retained_hooks.pop(int(handle), None)
        import win32gui
        for window, disabled, no_activate in created:
            if win32gui.IsWindow(window):
                if not disabled:
                    win32gui.EnableWindow(window, True)
                if not no_activate:
                    style = win32gui.GetWindowLong(window, -20)
                    win32gui.SetWindowLong(window, -20, style & ~0x08000000)
