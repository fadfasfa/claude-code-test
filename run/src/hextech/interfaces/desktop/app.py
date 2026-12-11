"""Desktop UI 组合类与进程入口。"""
from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
import queue
from .responsive_view import DesktopResponsiveMixin
from .responsive_layout import DesktopLayout

from hextech.interfaces.desktop.app_shared import (  # noqa: F401 - 保留历史 app 模块导入面
    DesktopBuildConflict,
    DesktopInstanceAlreadyRunning,
    DesktopInstanceOwner,
    StartupTimingProbe,
    UI_COLORS,
    WINDOW_BASE_HEIGHT,
    WINDOW_EXPANDED_WIDTH,
    _format_game_overlay_host_reason,
    _format_runtime_game_overlay_status,
    ctypes,
    load_ui_feature_flags,
    logger,
    os,
    save_ui_feature_flags,
    scaled,
    show_build_conflict_message,
    sys,
    threading,
    time,
    tk,
    window_dpi_scale,
)
from hextech.interfaces.desktop.app_bootstrap import DesktopBootstrapMixin
from hextech.interfaces.desktop.background_runtime import DesktopBackgroundRuntimeMixin
from hextech.interfaces.desktop.app_controls import DesktopControlsMixin
from hextech.interfaces.desktop.app_view import DesktopViewMixin
from hextech.interfaces.desktop.service_manager import ServiceManager
# 保留 app.ui_runtime 兼容注入点，集成测试和嵌入方可替换进程启动函数。
from hextech.interfaces.desktop import runtime as ui_runtime  # noqa: F401
from hextech.interfaces.desktop.window_activation import (
    TkDesktopRestoreError, initialize_tk_without_foreground_activation, run_owned_tk_job,
)
from hextech.interfaces.desktop.window_presentation import DesktopWindowPresentation
from hextech.modules.vision.window import configure_process_dpi_awareness


class HextechUI(DesktopBackgroundRuntimeMixin, DesktopBootstrapMixin, DesktopControlsMixin, DesktopViewMixin, DesktopResponsiveMixin):
    """桌面伴生主界面，负责持有 UI 状态并协调后台运行时任务。"""

    def __init__(self):
        self.startup_timing = StartupTimingProbe()
        self.startup_timing.mark("init_start")
        self._seed_initializer: Callable[[], None] = lambda: None
        self._data_runtime_factory = None
        self._runtime_owner_factory = None
        configure_process_dpi_awareness()
        initialize_tk_without_foreground_activation()

        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.threads = []
        self._threads_lock = threading.Lock()
        self.feature_flags = load_ui_feature_flags()
        self.runtime_owner = None
        self.data_service = None
        self.service_manager: ServiceManager | None = None
        self._service_manager_lock = threading.Lock()
        self._service_manager_shutdown_in_progress: ServiceManager | None = None
        self._service_manager_shutdown_completed: ServiceManager | None = None
        self._pending_process_jobs: dict[int, object] = {}
        self._pending_process_jobs_lock = threading.Lock()
        self.session = None
        self.core_data = {}
        self._snapshot_client = None
        self._snapshot_generation_id = ""
        self._snapshot_watch_started = False
        self.champions: list[dict] = []
        self._runtime_services_ready = False
        self._post_visible_bootstrap_started = False
        self._post_visible_bootstrap_done = False
        self._control_instance_id = f"ui-{os.getpid()}-{int(time.time() * 1000)}"
        self.current_hero_ids = set()
        self.current_candidate_groups = {"selected_champion_ids": [], "bench_champion_ids": []}
        # champ-select 结束瞬间的己方/队友角色短暂保留缓存，见 _preserve_recent_selection_roles。
        self._last_known_selection_roles: dict | None = None
        self.image_cache = {}
        self._lcu_port = None
        self._lcu_token = None
        self._client_context_provider = None

        self.img_write_lock = threading.Lock()
        self.downloading_imgs = set()
        self._champions_lock = threading.Lock()
        self._window_topmost = False
        self._window_visible = False
        self._auto_follow_enabled = True
        self._manual_move_timestamp = 0.0
        self._last_client_rect = None
        self._last_overlay_target_pos = None
        # 首次显示是否已完成吸附定位，用于解决"必须先移动客户端窗口才会跟随"的体感问题
        self._overlay_position_initialized = False
        self._last_live_state_version = -1
        self._last_live_state_updated_at = 0.0
        self._last_live_state_source = ""
        self._ui_render_in_progress = False
        self._pending_ui_refresh = None
        self._overlay_status_after_id = None
        self._overlay_status_text = ""
        self._overlay_status_color = UI_COLORS["muted"]
        # 单行状态栏的双通道缓存：service 承接原主状态（按钮反馈/错误），
        # overlay 承接游戏内显示摘要；渲染时按 error 置顶 → service 新鲜窗口 →
        # overlay → 回落 service 的优先级合成一行。
        self._status_channels = {
            "service": {"text": "系统初始化中...", "color": UI_COLORS["muted"], "at": time.monotonic()},
            "overlay": {"text": "", "color": UI_COLORS["muted"], "at": 0.0},
            "refresh": {
                "text": "",
                "color": UI_COLORS["muted"],
                "state": "idle",
                "at": 0.0,
                "signature": (),
            },
        }
        # 当前 generation created_at 的 epoch 秒；0 表示未知，状态行不显示时效后缀。
        self._data_created_ts = 0.0
        self._roster_summary = None
        self._ranking_patch = ""
        self._overlay_watchdog_lock = threading.Lock()
        self._overlay_operation_lock = threading.Lock()
        self._game_overlay_desired_enabled = bool(self.feature_flags.get("game_overlay_enabled"))
        self._feature_toggle_busy: set[str] = set()
        self._feature_toggle_lock = threading.Lock()
        self._closing = False
        self._windows_session_end_pending = False
        self._windows_session_end_epoch = 0
        self._shutdown_done_event = threading.Event()
        self._initialize_background_runtime()

        self._ui_callbacks = queue.Queue(maxsize=256)
        self._desktop_layout = DesktopLayout(logical_width=320)
        self._avatar_revision = 0
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("Hextech 伴生系统")
        # 隐藏壳仅供初始化；有效客户区/DPI 到来后统一应用响应式物理尺寸。
        self._ui_scale = 1.0
        self._window_height_px = WINDOW_BASE_HEIGHT
        self._overlay_pixel_width = WINDOW_EXPANDED_WIDTH
        self.root.geometry(f"{self._overlay_pixel_width}x{self._window_height_px}")
        self.root.configure(bg=UI_COLORS["base"])
        self.root.attributes("-alpha", 1.0, "-topmost", False)
        self.root.overrideredirect(True)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_to_tray)

        self._build_ui()
        # 首次绑定前必须建立隐藏wrapper；直接给尚无wrapper的Tk child写-8会重设父窗口。
        from .window_activation import suppress_desktop_activation
        from .client_layer import desktop_wrapper_hwnd
        with suppress_desktop_activation():
            self.root.update_idletasks()
        self._desktop_hwnd = desktop_wrapper_hwnd(self.root)
        from .session_end import install_windows_session_end_bridge
        self._session_end_hwnd = install_windows_session_end_bridge(
            self.root,
            on_query=self._on_windows_query_end_session,
            on_end=self._on_windows_end_session,
        )
        self._desktop_wrapper_revision = 1
        self._desktop_window_presentation = DesktopWindowPresentation(self)
        self._desktop_window_presentation.start()
        self.root.bind("<Destroy>", self._on_desktop_root_destroy, add="+")
        self._start_desktop_tray()
        ui_runtime.initialize_window_threads(self)
        self.startup_timing.mark("tk_shell_built")
        self.root.after_idle(self._mark_first_idle_visible)
        self.root.after(50, self._schedule_post_visible_bootstrap)

    def _on_windows_query_end_session(self) -> bool:
        """快速允许注销/关机；只有随后确认结束才进入统一退出。"""

        self._windows_session_end_epoch += 1
        self._windows_session_end_pending = True
        service_manager = getattr(self, "service_manager", None)
        set_shutdown_requested = getattr(service_manager, "set_shutdown_requested", None)
        if callable(set_shutdown_requested):
            set_shutdown_requested(True)
        return True

    def _on_windows_end_session(self, ending: bool) -> None:
        if ending:
            self._windows_session_end_pending = True
            # WM_ENDSESSION(TRUE) is the final confirmation.  The system may
            # tear down the desktop immediately after this WndProc returns, so
            # do the idempotent UI-side shutdown initiation synchronously;
            # exit_application itself keeps slow process cleanup on a worker.
            self._finish_windows_session_end(self._windows_session_end_epoch)
            return
        self._windows_session_end_pending = False
        self._windows_session_end_epoch += 1
        service_manager = getattr(self, "service_manager", None)
        set_shutdown_requested = getattr(service_manager, "set_shutdown_requested", None)
        if callable(set_shutdown_requested):
            set_shutdown_requested(False)

    def _finish_windows_session_end(self, epoch: int | None = None) -> None:
        if not self._windows_session_end_pending or (
            epoch is not None and epoch != self._windows_session_end_epoch
        ):
            return
        self.exit_application()

    def _on_desktop_root_destroy(self, event) -> None:
        """直接销毁/Tcl 关闭也必须停止早期观察，不能把 UI 留给后台线程回收。"""
        if event.widget is not self.root:
            return
        self._closing = True
        from .avatar_loading import close_avatar_loader
        close_avatar_loader(self)
        self.stop_event.set()
        self._desktop_window_presentation.close()
        for thread in self.threads:
            if thread.name in {"desktop-client-context", "desktop-window-probe", "desktop-candidates"} and thread.is_alive():
                thread.join(timeout=1.2)

def run_desktop(*, seed_initializer: Callable[[], None] | None = None, data_runtime_factory=None, runtime_owner_factory=None):
    """启动桌面伴生窗口。"""

    console_stop = threading.Event()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="hextech-gui") as executor:
        finished = executor.submit(run_owned_tk_job, _run_desktop_ui, console_stop, seed_initializer,
                                   data_runtime_factory, runtime_owner_factory)
        while not finished.done():
            try:
                wait((finished,), timeout=0.1)
            except KeyboardInterrupt:
                console_stop.set()
        finished.result()


def _run_desktop_ui(console_stop, seed_initializer, data_runtime_factory, runtime_owner_factory):
    try:
        with DesktopInstanceOwner() as instance_owner:
            ui = HextechUI()
            ui._data_runtime_factory = data_runtime_factory
            ui._runtime_owner_factory = runtime_owner_factory
            if seed_initializer is not None:
                ui._seed_initializer = seed_initializer
            ui.attach_instance_owner(instance_owner)

            def check_console_stop() -> None:
                if console_stop.is_set():
                    ui.exit_application()
                elif not ui._closing:
                    ui.root.after(100, check_console_stop)

            try:
                check_console_stop()
                ui.root.mainloop()
            except KeyboardInterrupt:
                # Windows 控制台退出属于正常关闭请求，不能把 Tk mainloop 误报成崩溃。
                ui.exit_application()
            ui.wait_for_shutdown(timeout_seconds=8.0)
    except DesktopInstanceAlreadyRunning as exc:
        # 第二次点击快捷方式只唤醒已存在的托盘实例；GUI 模式不能依赖 stderr。
        raise SystemExit(0 if exc.activation_sent else 2) from exc
    except DesktopBuildConflict as exc:
        show_build_conflict_message(exc.owner, exc.requester)
        raise SystemExit(3) from exc
    except TkDesktopRestoreError as exc:
        # 当前线程仍绑定到不可见的桌面，启动失败对话框无法接收用户操作。
        logger.exception("Windows 桌面恢复失败，终止控制面启动。")
        raise SystemExit(1) from exc


if __name__ == "__main__":
    run_desktop()
