"""Overlay host 的事件轮询、窗口目标同步与渲染调度。"""

from __future__ import annotations

import hashlib
import logging
import json
import time
import tkinter as tk
from copy import deepcopy
from typing import Any, Mapping

from hextech.contracts import GameSessionState, PresentationMode, VisionSlotState
from hextech.interfaces.overlay.gameflow import GameflowState
from hextech.interfaces.overlay.display_contract import selection_kind, trusted_slot_layout
from hextech.interfaces.overlay.host_common import (
    WindowTargetPoller, _drain_hotkey_requests as _drain_hotkey_requests, _draw_waiting_status as _draw_waiting_status,
)
from hextech.interfaces.overlay.host_platform import (
    _is_game_window_foreground,
    _root_hwnd,
)
from hextech.interfaces.overlay.host_presentation import (
    ensure_overlay_presentation,
    hide_overlay_presentation,
    presentation_status,
)
from hextech.interfaces.overlay.host_visibility import (
    _log_visibility_diagnostic,
    _normalize_gameflow_state,
    _query_gameflow_in_progress,
    _refresh_gameflow_in_progress,
    _snapshot_has_complete_ready_slots,
    _snapshot_ready_slot_count,
    _snapshot_selection_window_active,
    _write_host_visibility_status,
    decide_visibility,
)
from hextech.interfaces.overlay.report_writer import OverlayReportWriter
from hextech.interfaces.overlay.host_render_state import render_diagnostic_payload
from hextech.modules.session.build_identity import (
    OVERLAY_SESSION_REPORT_SCHEMA_VERSION,
    current_build_id,
)
from hextech.modules.session.evidence import build_evidence_bundle, build_render_signature
from hextech.modules.data.ports.paths import get_var_dir
from hextech.modules.vision.events import event_slot_count
from hextech.modules.vision.window import is_window_renderable
from .host_geometry import refresh_bound_geometry


logger = logging.getLogger(__name__)

STALE_EVENT_HOLD_SECONDS = 1.0

# 兼容旧测试/诊断对该符号的 patch；render tick 只读取缓存，不会调用它。
__all__ = ["_query_gameflow_in_progress"]


def _string_key_mapping(value: object) -> dict[str, Any]:
    """将 JSON 边界的任意 Mapping 收窄为本模块可写的字符串键字典。"""

    if not isinstance(value, Mapping):
        return {}
    return {str(key): item for key, item in value.items()}


def _sync_event_visibility(
    root: tk.Tk,
    config: dict[str, Any],
    visibility: dict[str, Any],
    snapshot: dict[str, Any],
    *,
    apply_window: bool = True,
    resolved_should_show: bool | None = None,
    canvas: tk.Canvas | None = None,
) -> bool:
    now = time.time()
    event_visible = bool(snapshot.get("visible"))
    overlay_hwnd = _root_hwnd(root) if bool(config.get("no_activate", True)) else None
    game_hwnd = visibility.get("target_hwnd")
    game_rect = visibility.get("target_rect") if isinstance(visibility.get("target_rect"), tuple) else None
    game_renderable = bool(game_hwnd and is_window_renderable(game_hwnd))
    game_foreground = _is_game_window_foreground(game_hwnd, overlay_hwnd=overlay_hwnd) if game_renderable else False
    gameflow_state = _normalize_gameflow_state(_refresh_gameflow_in_progress(visibility))
    user_enabled = bool(visibility.get("user_enabled"))
    content_ready = _snapshot_has_complete_ready_slots(snapshot)
    ready_slots = _snapshot_ready_slot_count(snapshot)
    selection_window_active = _snapshot_selection_window_active(snapshot)
    event_error = str(snapshot.get("error") or "").strip()
    source = _string_key_mapping(snapshot.get("source"))
    layout_trusted = trusted_slot_layout(snapshot, game_hwnd, game_rect)
    blocking_modal = bool(source.get("blocking_modal"))
    transient_pause = bool(source.get("transient_pause"))
    stale_hold_active = bool(source.get("stale_event_hold_active"))

    if (
        selection_window_active is True
        and ready_slots > 0
        and not event_error
        and not blocking_modal
        and not transient_pause
        and layout_trusted
    ):
        if not stale_hold_active:
            visibility["last_active_event"] = deepcopy(snapshot)
            visibility.pop("event_stale_hold_until", None)
    elif selection_window_active is False or blocking_modal or not layout_trusted or (
        selection_window_active is True and ready_slots <= 0
    ):
        visibility.pop("last_active_event", None)
        visibility.pop("event_stale_hold_until", None)
        stale_hold_active = False
    elif event_error and not stale_hold_active:
        cached = visibility.get("last_active_event")
        try:
            hold_until = float(visibility.get("event_stale_hold_until") or 0.0)
        except (TypeError, ValueError):
            hold_until = 0.0
        if isinstance(cached, Mapping):
            if hold_until <= 0.0:
                hold_until = now + STALE_EVENT_HOLD_SECONDS
                visibility["event_stale_hold_until"] = hold_until
            if now <= hold_until:
                held_snapshot = deepcopy(dict(cached))
                held_source = _string_key_mapping(held_snapshot.get("source"))
                held_snapshot["source"] = {
                    **held_source,
                    "stale_event_hold_active": True,
                    "stale_event_error": event_error,
                    "reason": "stale_event_hold",
                }
                held_snapshot["ok"] = True
                held_snapshot["error"] = ""
                snapshot.clear()
                snapshot.update(held_snapshot)
                event_visible = bool(snapshot.get("visible"))
                selection_window_active = _snapshot_selection_window_active(snapshot)
                event_error = ""
                source = _string_key_mapping(snapshot.get("source"))
                layout_trusted = trusted_slot_layout(snapshot, game_hwnd, game_rect)
                ready_slots = _snapshot_ready_slot_count(snapshot)
                content_ready = _snapshot_has_complete_ready_slots(snapshot)
                stale_hold_active = True
            else:
                visibility.pop("last_active_event", None)
                visibility.pop("event_stale_hold_until", None)
        else:
            visibility.pop("event_stale_hold_until", None)
    scoreboard_key_down = bool(visibility.get("scoreboard_key_down"))
    try:
        generated_at = float(snapshot.get("generated_at") or 0.0)
    except (TypeError, ValueError):
        generated_at = 0.0
    tab_released_at = float(visibility.get("tab_released_at") or 0.0)
    event_fresh_after_tab = not tab_released_at or generated_at >= tab_released_at
    should_show = resolved_should_show
    reason = str(visibility.get("visibility_reason") or "")
    if should_show is None:
        should_show, reason = decide_visibility(
            user_enabled=user_enabled,
            event_visible=event_visible,
            game_foreground=game_foreground,
            content_ready=content_ready,
            selection_window_active=selection_window_active,
            gameflow_in_progress=gameflow_state,
            game_hwnd=game_hwnd,
            game_rect=game_rect,
            game_renderable=game_renderable,
            ready_slots=ready_slots,
            scoreboard_key_down=scoreboard_key_down,
            event_fresh_after_tab=event_fresh_after_tab,
            event_error=event_error,
            blocking_modal=blocking_modal,
            transient_pause=transient_pause,
            diagnostic_mode=bool(config.get("diagnostic_mode")),
            stale_event_hold=stale_hold_active,
            selection_type=str(snapshot.get("selection_type") or ""),
            game_window_mode_status=str(
                visibility.get("game_window_mode_status") or "supported"
            ),
            slot_count=event_slot_count(snapshot),
            layout_trusted=layout_trusted,
        )
    elif should_show and not layout_trusted:
        should_show, reason = False, "slot_layout_unavailable"
    capture_exclusion = visibility.get("capture_exclusion")
    if (
        bool(config.get("capture_exclusion_required", False))
        and isinstance(capture_exclusion, Mapping)
        and str(capture_exclusion.get("status") or "") != "applied"
    ):
        should_show = False
        reason = "capture_exclusion_unavailable"
    visibility["event_visible"] = event_visible
    visibility["gameflow_state"] = gameflow_state.value
    visibility["gameflow_in_progress"] = gameflow_state is GameflowState.IN_PROGRESS
    visibility["game_renderable"] = game_renderable
    visibility["game_foreground"] = game_foreground
    visibility["content_ready"] = content_ready
    visibility["ready_slots"] = ready_slots
    visibility["slot_count"] = event_slot_count(snapshot)
    visibility["selection_window_active"] = selection_window_active
    visibility["event_error"] = event_error
    visibility["blocking_modal"] = blocking_modal
    visibility["transient_pause"] = transient_pause
    visibility["event_stale_hold_active"] = stale_hold_active
    visibility["visibility_reason"] = reason
    if selection_window_active is True and not game_hwnd and not transient_pause:
        visibility.setdefault("active_target_missing_since", time.time())
    else:
        visibility.pop("active_target_missing_since", None)
    visibility["render_full_overlay"] = bool(should_show)
    if not apply_window:
        _write_host_visibility_status(visibility, snapshot, now=now, should_show=should_show, reason=reason)
        _log_visibility_diagnostic(visibility, snapshot, now=now, should_show=should_show, reason=reason)
        return should_show
    if should_show:
        ensure_overlay_presentation(root, canvas, config, visibility)
    else:
        hide_overlay_presentation(root, visibility)
    # 兼容旧字段：它只表示本 tick 的显示请求，不代表用户实际看见像素。
    visibility["window_visible"] = should_show
    _write_host_visibility_status(visibility, snapshot, now=now, should_show=should_show, reason=reason)
    _log_visibility_diagnostic(visibility, snapshot, now=now, should_show=should_show, reason=reason)
    return should_show


def _write_real_session_evidence(
    root: tk.Tk,
    state: GameSessionState,
    snapshot: Mapping[str, Any],
    model: Mapping[str, Any],
    visibility: dict[str, Any],
    *,
    diagnostic: bool = False,
) -> None:
    """首个 composed READY revision 立即写 JSON；显式截图仍等待两个稳定 tick。"""

    vision = state.vision
    if (
        state.visibility.presentation_mode is not PresentationMode.CONTENT
        or state.context is None
        or state.context.local_champion_id is None
        or state.recommendation is None
        or vision is None
        or len(vision.slots) != event_slot_count(snapshot)
        or (event_slot_count(snapshot) == 4 and not _snapshot_has_complete_ready_slots(snapshot))
        or any(slot.state is not VisionSlotState.READY for slot in vision.slots)
    ):
        return
    presentation = presentation_status(visibility)
    if presentation.get("state") != "composed" or (
        event_slot_count(snapshot) == 4 and (
            not presentation.get("ready_frame")
            or presentation.get("event_slot_count") != 4
            or presentation.get("event_selection_epoch") != int(vision.epoch)
            or presentation.get("event_selection_revision") != int(vision.selection_revision)
        )
    ):
        return
    revision = max(1, int(vision.selection_revision))
    rows = [dict(item) for item in model.get("stats", []) if isinstance(item, Mapping)]
    render_signature = build_render_signature(state, rows)
    if visibility.get("current_render_signature") == render_signature:
        visibility["stable_render_ticks"] = int(visibility.get("stable_render_ticks") or 0) + 1
    else:
        visibility["current_render_signature"] = render_signature
        visibility["stable_render_ticks"] = 1
    if diagnostic and int(visibility.get("stable_render_ticks") or 0) < 2:
        return
    key = (str(state.session_id), str(state.generation_id), int(vision.epoch), revision, render_signature)
    if visibility.get("last_evidence_key") == key:
        return
    source = _string_key_mapping(snapshot.get("source"))
    client_rect = source.get("client_rect") if isinstance(source.get("client_rect"), list) else []
    capture_size = source.get("capture_size") if isinstance(source.get("capture_size"), list) else []
    if len(client_rect) != 4 or len(capture_size) != 2:
        return
    writer = visibility.get("report_writer")
    if not isinstance(writer, OverlayReportWriter):
        return
    context = state.context
    safe_session = "".join(char for char in str(state.session_id) if char.isalnum())[:32] or "session"
    context_revision = max(1, int(context.context_revision or 0))
    stem = (
        f"overlay-{safe_session}-e{int(vision.epoch)}-r{revision}"
        f"-c{context_revision}-{render_signature[:12]}"
    )
    client_size = [int(client_rect[2]) - int(client_rect[0]), int(client_rect[3]) - int(client_rect[1])]
    event_slots = snapshot.get("slots") if isinstance(snapshot.get("slots"), list) else []
    render_rows = [dict(item) for item in model.get("stats", []) if isinstance(item, Mapping)]
    bundle = build_evidence_bundle(
        state,
        lcu_summary={
            "local_champion_id": str(context.local_champion_id),
            "teammate_champion_ids": [str(value) for value in context.teammate_champion_ids],
            "bench_champion_ids": [str(value) for value in context.bench_champion_ids],
            "source": str(context.source or ""),
            "game_instance_id": str(context.game_instance_id or ""),
            "window_hwnd": int(context.window_hwnd or 0),
            "context_revision": int(context.context_revision or 0),
            "publication_seq": int(context.publication_seq or 0),
            "publisher_instance_id": str(context.publisher_instance_id or ""),
        },
        window_summary={
            "hwnd": int(source.get("window_hwnd") or 0),
            "client_size": client_size,
            "capture_size": [int(value) for value in capture_size],
            "dpi_scale": float(source.get("dpi_scale") or 0.0),
        },
        render_summary={
            "rows": render_rows,
            "slot_count": event_slot_count(snapshot),
            "drawn_stat_slots": list(presentation.get("drawn_stat_slots") or []),
            "synergies": [dict(item) for item in model.get("synergies", []) if isinstance(item, Mapping)],
            "event_slots": [dict(item) for item in event_slots if isinstance(item, Mapping)],
            "acceptance_rules": [
                str(item)
                for item in (
                    snapshot.get("_acceptance_rules")
                    if isinstance(snapshot.get("_acceptance_rules"), list)
                    else []
                )
            ],
        },
        render_signature=render_signature,
    )
    bbox = None
    screenshot_name = ""
    screenshot_epoch_key = (str(state.session_id), int(vision.epoch))
    captured_epochs = visibility.setdefault("diagnostic_screenshot_epochs", set())
    screenshot_allowed = isinstance(captured_epochs, set) and screenshot_epoch_key not in captured_epochs
    if diagnostic and screenshot_allowed:
        left, top = root.winfo_rootx(), root.winfo_rooty()
        bbox = (left, top, left + root.winfo_width(), top + root.winfo_height())
        screenshot_name = f"{stem}.png"
    if writer.submit_evidence(
        bundle,
        key=render_signature,
        target_name=f"{stem}.v2.json",
        screenshot_name=screenshot_name,
        screenshot_bbox=bbox,
    ):
        visibility["last_evidence_key"] = key
        if screenshot_name and isinstance(captured_epochs, set):
            captured_epochs.add(screenshot_epoch_key)
    status = writer.status()
    visibility["report_queue_depth"] = status["queue_depth"]
    visibility["report_dropped_count"] = status["dropped_count"]


def _write_overlay_session_report(
    snapshot: Mapping[str, Any],
    model: Mapping[str, Any] | None,
    visibility: dict[str, Any],
    *,
    context: Mapping[str, Any] | None = None,
    state: GameSessionState | None = None,
    diagnostic: bool = False,
) -> bool:
    """记录每种真实 Overlay 会话结果，包含缺失原因而不默认保存截图。

    同一事件签名只落盘一次；`latest.json` 始终指向最新结构化结果，历史严格保留
    最近 200 条（约 3 局），便于真机问题复现而不无限增长运行态。
    """

    slots = snapshot.get("slots") if isinstance(snapshot.get("slots"), list) else []
    source = snapshot.get("source") if isinstance(snapshot.get("source"), Mapping) else {}
    rows = model.get("stats") if isinstance(model, Mapping) and isinstance(model.get("stats"), list) else []
    recommendation_rows = (
        list(state.recommendation.augment_slots)
        if state is not None and state.recommendation is not None
        else []
    )
    def _safe_slot_number(value: object, fallback: int) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return fallback

    # vision 事件槽从不携带数据层字段；报告在此处把三份来源并到一起：
    # vision 槽（识别身份）、render model 行（数据状态与命中 hint）、context
    # （当前英雄）。否则这些字段恒为空串，无法从报告诊断“识别到但无数据”。
    context_champion_id = str(context.get("champion_id") or "") if isinstance(context, Mapping) else ""
    vision_pool_generation_id = str(
        source.get("vision_pool_generation_id")
        or source.get("data_generation_id")
        or visibility.get("vision_pool_generation_id")
        or ""
    )
    vision_pool_fingerprint = str(source.get("vision_pool_fingerprint") or "")
    stats_generation_id = str(
        visibility.get("stats_generation_id")
        or (state.generation_id if state is not None else "")
        or source.get("stats_generation_id")
        or source.get("generation_id")
        or ""
    )
    observed_data_generation_id = str(
        source.get("observed_data_generation_id") or stats_generation_id
    )

    def _model_row(index: int) -> Mapping[str, Any]:
        row = rows[index] if index < len(rows) else None
        return row if isinstance(row, Mapping) else {}

    def _recommendation_row(index: int) -> Mapping[str, Any]:
        row = recommendation_rows[index] if index < len(recommendation_rows) else None
        return row if isinstance(row, Mapping) else {}

    safe_slots = [
        {
            "slot": _safe_slot_number(item.get("slot"), index),
            "state": str(item.get("state") or ""),
            "name": str(item.get("name") or "")[:80],
            "data_status": str(
                item.get("data_status")
                or _recommendation_row(index).get("data_status")
                or _model_row(index).get("status_code")
                or ""
            ),
            "data_reason": str(
                item.get("data_reason")
                or _recommendation_row(index).get("data_reason")
                or _model_row(index).get("status_text")
                or ""
            ),
            "generation_id": str(item.get("generation_id") or stats_generation_id),
            "vision_pool_generation_id": vision_pool_generation_id,
            "stats_generation_id": stats_generation_id,
            "vision_id": str(item.get("vision_id") or item.get("augment_id") or ""),
            "canonical_id": str(
                item.get("canonical_id")
                or _recommendation_row(index).get("canonical_id")
                or _model_row(index).get("hint_id")
                or ""
            ),
            "champion_id": str(item.get("champion_id") or context_champion_id),
            "visual_variant_id": str(item.get("visual_variant_id") or ""),
            "acceptance_rule": str(item.get("acceptance_rule") or ""),
            "evidence_grade": str(item.get("evidence_grade") or ""),
            "required_frames": item.get("required_frames"),
            "observed_frames": item.get("observed_frames"),
            "slot_generation": item.get("slot_generation"),
            "temporal_state": str(item.get("temporal_state") or ""),
            "replacement_reason": str(item.get("replacement_reason") or ""),
            "rejection_reason": str(item.get("rejection_reason") or ""),
            "diagnostic": str(item.get("diagnostic") or ""),
            "channel_margins": {
                str(channel_name): channel.get("margin")
                for channel_name, channel in (
                    item.get("channels") if isinstance(item.get("channels"), Mapping) else {}
                ).items()
                if isinstance(channel, Mapping) and channel.get("margin") is not None
            },
            "candidates": [
                {
                    "vision_id": str(candidate.get("visual_variant_id") or candidate.get("augment_id") or ""),
                    "name": str(candidate.get("name") or "")[:80],
                    "confidence": candidate.get("confidence"),
                }
                for candidate in (
                    item.get("top_candidates") if isinstance(item.get("top_candidates"), list) else []
                )[:3]
                if isinstance(candidate, Mapping)
            ],
        }
        for index, item in enumerate(slots[:event_slot_count(snapshot)])
        if isinstance(item, Mapping)
    ]
    safe_rows = [
        {
            "slot": _safe_slot_number(item.get("slot"), index),
            "status_code": str(item.get("status_code") or ""),
            "status_text": str(item.get("status_text") or "")[:80],
            "stats_text": str(item.get("stats_text") or "")[:160],
            "stats_source": str(_recommendation_row(index).get("stats_source") or ""),
            "stats_scope": str(_recommendation_row(index).get("stats_scope") or ""),
            "stats_generation_id": str(
                _recommendation_row(index).get("stats_generation_id")
                or stats_generation_id
            ),
            "source_run_id": str(_recommendation_row(index).get("source_run_id") or ""),
            "source_freshness": str(_recommendation_row(index).get("source_freshness") or ""),
            "data_reason": str(_recommendation_row(index).get("data_reason") or "")[:80],
            "source_data_at": str(_recommendation_row(index).get("source_data_at") or ""),
            "requested_stage": _recommendation_row(index).get("requested_stage"),
            "fallback_reason": str(
                _recommendation_row(index).get("stats_fallback_reason") or ""
            )[:80],
            "sample_count": (
                (_recommendation_row(index).get("stats") or {}).get("sample_count")
                if isinstance(_recommendation_row(index).get("stats"), Mapping)
                else None
            ),
            "sample_quality": (
                str((_recommendation_row(index).get("stats") or {}).get("sample_quality") or "")
                if isinstance(_recommendation_row(index).get("stats"), Mapping)
                else ""
            ),
            "stats_tone": str(item.get("stats_tone") or "default"),
            "low_sample_outline": bool(item.get("low_sample_outline")),
        }
        for index, item in enumerate(rows[:event_slot_count(snapshot)])
        if isinstance(item, Mapping)
    ]
    session_id = str(source.get("session_id") or (state.session_id if state is not None else "") or "")
    generation_id = stats_generation_id
    presentation = presentation_status(visibility)
    try:
        dpi_scale = float(source.get("dpi_scale") or 0.0)
    except (TypeError, ValueError):
        dpi_scale = 0.0
    typography = (
        dict(visibility.get("typography") or {})
        if isinstance(visibility.get("typography"), Mapping)
        else {}
    )
    composition_probe = (
        presentation.get("composition_probe")
        if isinstance(presentation.get("composition_probe"), Mapping)
        else {}
    )
    signature_payload = {
        "session_id": session_id,
        "generation_id": generation_id,
        "vision_pool_generation_id": vision_pool_generation_id,
        "vision_pool_fingerprint": vision_pool_fingerprint,
        "observed_data_generation_id": observed_data_generation_id,
        "stats_generation_id": stats_generation_id,
        "selection_epoch": int(source.get("selection_epoch") or 0),
        "selection_revision": int(source.get("selection_revision") or 0),
        "slot_count": event_slot_count(snapshot),
        "selection_kind": selection_kind(snapshot),
        "dpi_scale": dpi_scale,
        "typography": typography,
        "visible_reason": str(visibility.get("visibility_reason") or ""),
        "event_error": str(snapshot.get("error") or ""),
        "slots": safe_slots,
        "rows": safe_rows,
        "context": str((context or {}).get("error") or "") if isinstance(context, Mapping) else "",
        "context_input_error": str(visibility.get("context_input_error") or ""),
        "context_input_game_instance_id": str(
            visibility.get("context_input_game_instance_id") or ""
        ),
        "presentation": {
            "state": str(presentation.get("state") or "hidden"),
            "failure_reason": str(presentation.get("failure_reason") or ""),
            "composition_probe": str(composition_probe.get("state") or "not_run"),
            "mapped_at": float(presentation.get("mapped_at") or 0.0),
            "presented_at": float(presentation.get("presented_at") or 0.0),
        },
    }
    signature = json.dumps(signature_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if visibility.get("last_overlay_session_report_signature") == signature:
        return False
    writer = visibility.get("report_writer")
    if not isinstance(writer, OverlayReportWriter):
        return False
    enqueued_at = time.time()
    event_timing = snapshot.get("timing") if isinstance(snapshot.get("timing"), Mapping) else {}
    diagnostic_contract_error = ""
    if (
        str(event_timing.get("observation_kind") or "recognition") == "recognition"
        and str(event_timing.get("capture_status") or "captured") == "captured"
        and time.time() - float(event_timing.get("event_written_at") or 0.0) >= 1.0
    ):
        epoch = int(source.get("selection_epoch") or 0)
        sidecar_instance_id = str(source.get("sidecar_instance_id") or "")
        build_id = str(source.get("build_id") or snapshot.get("build_id") or current_build_id())
        if session_id and epoch > 0 and sidecar_instance_id:
            session_key = hashlib.sha256(session_id.encode("utf-8", errors="replace")).hexdigest()[:12]
            build_key = hashlib.sha256(build_id.encode("utf-8", errors="replace")).hexdigest()[:8]
            instance_key = hashlib.sha256(
                sidecar_instance_id.encode("utf-8", errors="replace")
            ).hexdigest()[:8]
            timeline = (
                get_var_dir()
                / "state"
                / "overlay_vision_timelines"
                / f"selection-{session_key}-{build_key}-{instance_key}-e{epoch:04d}.jsonl"
            )
            if not timeline.is_file():
                diagnostic_contract_error = "timeline_missing"
    report = {
        "schema_version": OVERLAY_SESSION_REPORT_SCHEMA_VERSION,
        "build_id": str(snapshot.get("build_id") or current_build_id()),
        "recorded_at": enqueued_at,
        "diagnostic": bool(diagnostic),
        "diagnostic_contract_error": diagnostic_contract_error,
        "game_window_mode": {
            "status": str(visibility.get("game_window_mode_status") or "unknown"),
            "mode": str(visibility.get("game_window_mode") or "unknown"),
            "reason": str(visibility.get("game_window_mode_reason") or ""),
            "source": str(visibility.get("game_window_mode_source") or "game_cfg"),
            "observed_at": float(visibility.get("game_window_mode_observed_at") or 0.0),
        },
        "session_id": session_id,
        "generation_id": generation_id,
        "vision_pool_generation_id": vision_pool_generation_id,
        "vision_pool_fingerprint": vision_pool_fingerprint,
        "observed_data_generation_id": observed_data_generation_id,
        "stats_generation_id": stats_generation_id,
        "generation_roles": {
            "vision_pool_generation_id": "sidecar_template_runtime",
            "stats_generation_id": "host_game_session",
            "generation_id": "legacy_stats_compat",
        },
        "event": {
            "schema_version": int(snapshot.get("schema_version") or 0),
            "ok": bool(snapshot.get("ok")),
            "visible": bool(snapshot.get("visible")),
            "active": bool(snapshot.get("active")),
            "error": str(snapshot.get("error") or ""),
            "selection_type": str(snapshot.get("selection_type") or ""),
            "slot_count": event_slot_count(snapshot),
            "cursor_over_slots": list(source.get("cursor_over_slots"))
            if isinstance(source.get("cursor_over_slots"), list)
            else [],
        },
        "source": {
            "tag": str(source.get("tag") or ""),
            "reason": str(source.get("reason") or ""),
            "generation_id": generation_id,
            "vision_pool_generation_id": vision_pool_generation_id,
            "vision_pool_fingerprint": vision_pool_fingerprint,
            "observed_data_generation_id": observed_data_generation_id,
            "stats_generation_id": stats_generation_id,
            "selection_epoch": int(source.get("selection_epoch") or 0),
            "selection_revision": int(source.get("selection_revision") or 0),
            "selection_kind": selection_kind(snapshot),
            "layout_id": str(source.get("layout_id") or ""),
            "dpi_scale": dpi_scale,
            "scene_state": str(source.get("scene_state") or ""),
            "selection_window_active": bool(source.get("selection_window_active")),
            "scene_temporal_state": str(source.get("scene_temporal_state") or ""),
            "transition_source": str(source.get("transition_source") or ""),
            "transition_slot": source.get("transition_slot"),
            "mouse_event_sequence": int(source.get("mouse_event_sequence") or 0),
            "mouse_event_observed_at": float(source.get("mouse_event_observed_at") or 0.0),
        },
        "visibility": {
            "reason": str(visibility.get("visibility_reason") or ""),
            "should_show": bool(visibility.get("window_visible")),
            "context_gate_state": str(visibility.get("context_gate_state") or ""),
            "context_gate_reason": str(visibility.get("context_gate_reason") or ""),
            "vision_pool_generation_id": vision_pool_generation_id,
            "stats_generation_id": stats_generation_id,
        },
        "context": {
            "ok": bool((context or {}).get("ok")) if isinstance(context, Mapping) else False,
            "champion_id": str((context or {}).get("champion_id") or "") if isinstance(context, Mapping) else "",
            "error": str((context or {}).get("error") or "") if isinstance(context, Mapping) else "",
            "player_level": (context or {}).get("player_level") if isinstance(context, Mapping) else None,
        },
        "drawn_statistics": dict(visibility.get("drawn_statistics") or {}) if visibility.get("window_visible") else {},
        "stats_scope": dict(visibility.get("pinned_stats_scope") or {})
        if isinstance(visibility.get("pinned_stats_scope"), Mapping)
        else {},
        "presentation": presentation,
        "slots": safe_slots,
        "render": {
            "rows": safe_rows,
            "draw_phases_ms": dict(visibility.get("presentation", {}).get("bound_draw_phases_ms") or {}),
            "stage_indicator": dict(model.get("stage_indicator") or {})
            if isinstance(model, Mapping) and isinstance(model.get("stage_indicator"), Mapping)
            else {},
            "data_notice": dict(model.get("data_notice") or {})
            if isinstance(model, Mapping) and isinstance(model.get("data_notice"), Mapping)
            else {},
            "typography": typography,
            **render_diagnostic_payload(model, visibility),
        },
        "timing": {
            **{str(key): value for key, value in event_timing.items()},
            "host_read_at": float(visibility.get("host_read_at") or 0.0),
            "event_read_started_at": float(visibility.get("event_read_started_at") or 0.0),
            "event_read_completed_at": float(visibility.get("event_read_completed_at") or 0.0),
            "input_sequence": int(visibility.get("input_sequence") or 0),
            "input_age_seconds": visibility.get("input_age_seconds"),
            "input_error": str(visibility.get("input_error") or ""),
            "context_requested_at": float(visibility.get("context_requested_at") or 0.0),
            "context_read_started_at": float(visibility.get("context_read_started_at") or 0.0),
            "context_read_completed_at": float(visibility.get("context_read_completed_at") or 0.0),
            "context_input_sequence": int(visibility.get("context_input_sequence") or 0),
            "context_input_error": str(visibility.get("context_input_error") or ""),
            "context_input_game_instance_id": str(
                visibility.get("context_input_game_instance_id") or ""
            ),
            "context_input_age_seconds": visibility.get("context_input_age_seconds"),
            "context_gate_evaluated_at": float(
                visibility.get("context_gate_evaluated_at") or 0.0
            ),
            "context_confirmed_at": float(visibility.get("context_confirmed_at") or 0.0),
            "draw_started_at": float(visibility.get("draw_started_at") or 0.0),
            "draw_completed_at": float(visibility.get("draw_completed_at") or 0.0),
            **(dict(presentation.get("bound_timing") or {}) if presentation.get("state") != "hidden" else {}),
            "mapped_at": float(presentation.get("mapped_at") or 0.0),
            "composition_checked_at": float(
                presentation.get("composition_checked_at") or 0.0
            ),
            "presented_at": float(presentation.get("presented_at") or 0.0),
            "presented_event_written_at": float(
                presentation.get("event_written_at") or 0.0
            ),
            "report_enqueued_at": enqueued_at,
        },
        "screenshot": "",
    }
    accepted = writer.submit_session(report, key=signature)
    if accepted:
        visibility["last_overlay_session_report_signature"] = signature
    status = writer.status()
    visibility["report_queue_depth"] = status["queue_depth"]
    visibility["report_dropped_count"] = status["dropped_count"]
    return accepted


def _snapshot_window_target(snapshot: Mapping[str, Any]) -> tuple[int, tuple[int, int, int, int]] | None:
    """只接受 canonical reader 判定为新鲜的 Sidecar 窗口观察。"""

    if snapshot.get("ok") is not True:
        return None
    source = snapshot.get("source") if isinstance(snapshot.get("source"), Mapping) else {}
    raw_hwnd = source.get("window_hwnd")
    raw_rect = source.get("client_rect")
    if not raw_hwnd or not isinstance(raw_rect, list) or len(raw_rect) != 4:
        return None
    try:
        hwnd = int(raw_hwnd)
        rect = tuple(int(value) for value in raw_rect)
    except (TypeError, ValueError):
        return None
    if rect[2] <= rect[0] or rect[3] <= rect[1] or not is_window_renderable(hwnd):
        return None
    return hwnd, rect


def _refresh_target_window(
    root: tk.Tk,
    config: Mapping[str, Any],
    visibility: dict[str, Any],
    snapshot: Mapping[str, Any] | None = None,
) -> None:
    """Sidecar 优先绑定身份；几何在绘制前查询同一 HWND，不能沿用事件旧坐标。"""

    poller = visibility.get("window_target_poller")
    if isinstance(poller, WindowTargetPoller):
        host_target = poller.current()
        poller_status = poller.status()
    else:
        hwnd = visibility.get("target_hwnd")
        rect = visibility.get("target_rect")
        host_target = (int(hwnd), rect) if hwnd and isinstance(rect, tuple) and len(rect) == 4 else None
        poller_status = {}
    sidecar_target = _snapshot_window_target(snapshot or {})
    sidecar_hwnd = int(sidecar_target[0]) if sidecar_target is not None else 0
    host_hwnd = int(host_target[0]) if host_target is not None else 0
    target = sidecar_target or host_target
    visibility["sidecar_hwnd"] = sidecar_hwnd
    visibility["host_scan_hwnd"] = host_hwnd
    visibility["window_target_desync"] = bool(sidecar_hwnd and host_hwnd and sidecar_hwnd != host_hwnd)
    visibility["window_source"] = "sidecar" if sidecar_target is not None else (
        "host_scan" if host_target is not None else "none"
    )
    visibility["window_probe"] = dict(poller_status)
    visibility["game_window_mode_status"] = str(
        poller_status.get("game_window_mode_status") or "supported"
    )
    visibility["game_window_mode"] = str(
        poller_status.get("game_window_mode") or "borderless"
    )
    visibility["game_window_mode_reason"] = str(
        poller_status.get("game_window_mode_reason") or ""
    )
    visibility["game_window_mode_source"] = str(
        poller_status.get("game_window_mode_source") or "game_cfg"
    )
    visibility["game_window_mode_observed_at"] = float(
        poller_status.get("game_window_mode_observed_at")
        or poller_status.get("last_probe_at")
        or 0.0
    )
    snapshot_source = (snapshot or {}).get("source") if isinstance((snapshot or {}).get("source"), Mapping) else {}
    sidecar_game_instance = str(snapshot_source.get("game_instance_id") or "")
    host_game_instance = str(poller_status.get("game_instance_id") or "")
    visibility["sidecar_game_instance_id"] = sidecar_game_instance
    visibility["host_game_instance_id"] = host_game_instance
    visibility["game_instance_id"] = sidecar_game_instance or host_game_instance
    visibility["game_identity_desync"] = bool(
        sidecar_game_instance and host_game_instance and sidecar_game_instance != host_game_instance
    )
    refresh_bound_geometry(root, config, visibility, target)
