"""游戏内 overlay 本地事件通道。

本模块只定义本机 JSON 文件事件的读写与规范化。它不截图、不识别、不抓取远端，
用于把 Vision 或手工探针产生的选择结果送进 overlay host。

调用方: display.desktop.service_manager、overlay.data_source、overlay.lifecycle; 关键依赖: overlay.hints、overlay.runtime_paths、support.atomic_io。
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from hextech.modules.recommendation.hints import normalize_augment_id, normalize_augment_name
from hextech.modules.vision.runtime_paths import overlay_runtime_state_path
from hextech.modules.data.ports.atomic import atomic_write_json
from hextech.modules.session.build_identity import current_build_id


SCHEMA_VERSION = 3
ACCEPTED_SCHEMA_VERSIONS = {1, 2, 3}
SLOT_COUNT = 3
MAX_SLOT_COUNT = 4
FOUR_CARD_LAYOUT_ID = "four-card-observed"
# sidecar 默认每 1s 写一次 heartbeat；2.5 个 heartbeat 后才判旧事件，host 侧
# 还会额外做短暂 stale hold，避免单次 I/O 抖动直接让 overlay 闪烁。
EVENT_HEARTBEAT_SECONDS = 1.0
EVENT_STALE_HEARTBEAT_BUDGET = 2.5
EVENT_MAX_AGE_SECONDS = EVENT_HEARTBEAT_SECONDS * EVENT_STALE_HEARTBEAT_BUDGET
ALLOWED_SELECTION_TYPES = {"hextech", "body_shard"}
VISIBLE_SELECTION_TYPES = {"hextech"}
ALLOWED_SLOT_STATES = {"ready", "low_confidence", "detecting", "failed", "empty"}
DATA_REASONS = {
    "recognition_missing",
    "identity_unresolved",
    "source_stat_missing",
    "champion_stat_missing",
    "context_missing",
    "snapshot_unavailable",
}
_LEGACY_DATA_REASON_MAP = {
    "DETECTION_FAILED": "recognition_missing",
    "IDENTITY_UNRESOLVED": "identity_unresolved",
    "SOURCE_STATS_MISSING": "source_stat_missing",
    "NO_STATS": "champion_stat_missing",
    "CONTEXT_MISSING": "context_missing",
    "CONTEXT_EXPIRED": "context_missing",
    "DATA_NOT_READY": "snapshot_unavailable",
}
DIAGNOSTIC_CHANNELS = {
    "icon",
    "text",
    "text_alt",
    "icon_shortlist",
    "text_narrowed",
    "text_alt_narrowed",
    "observed_name",
}
SELECTION_TYPE_LABELS = {
    "hextech": "海克斯选择",
    "body_shard": "锻体碎片选择",
}
_SELECTION_TYPE_ALIASES = {
    "hextech": "hextech",
    "augment": "hextech",
    "海克斯": "hextech",
    "海克斯选择": "hextech",
    "body_shard": "body_shard",
    "body-shard": "body_shard",
    "bodyshard": "body_shard",
    "锻体碎片": "body_shard",
    "锻体碎片选择": "body_shard",
}


OVERLAY_EVENT_FILE = Path(overlay_runtime_state_path("game_overlay_slots.v1.json"))


def event_slot_count(event: Mapping[str, Any]) -> int:
    """旧事件缺字段时仍使用三槽；无效声明返回 0。"""
    count = event.get("slot_count", SLOT_COUNT)
    return count if type(count) is int and count in (SLOT_COUNT, MAX_SLOT_COUNT) else 0


def observed_slot_panels(source: Mapping[str, Any]) -> tuple[tuple[float, float, float, float], ...]:
    """校验实际客户区中已经定位的四个卡面，坐标从左到右排列。"""
    raw = source.get("slot_panels")
    if source.get("layout_id") != FOUR_CARD_LAYOUT_ID or not isinstance(raw, (list, tuple)) or len(raw) != MAX_SLOT_COUNT:
        return ()
    panels: list[tuple[float, float, float, float]] = []
    previous_right = 0.0
    for box in raw:
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            return ()
        if any(type(value) not in (int, float) or not 0 <= value <= 1 for value in box):
            return ()
        left, top, right, bottom = map(float, box)
        if not (previous_right <= left < right and top < bottom):
            return ()
        panels.append((left, top, right, bottom))
        previous_right = right
    return tuple(panels)


def _event_layout_error(event: Mapping[str, Any]) -> str:
    count = event_slot_count(event)
    raw = event.get("slots")
    source = event.get("source") if isinstance(event.get("source"), Mapping) else {}
    if not count or (isinstance(raw, list) and len(raw) > count):
        return "slot_count_invalid"
    if bool(event.get("active")) or source.get("selection_window_active"):
        if count == MAX_SLOT_COUNT and not observed_slot_panels(source):
            return "selection_layout_unverified"
        if count == SLOT_COUNT and source.get("layout_id") == FOUR_CARD_LAYOUT_ID:
            return "slot_count_invalid"
    return ""


def _normalize_slots(raw: list[Any], count: int, *, hint_cache: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    normalized = []
    for index in range(count):
        item = raw[index] if index < len(raw) and isinstance(raw[index], Mapping) else None
        if item is not None and count == MAX_SLOT_COUNT:
            # 四槽契约以从左至右的位置编号，拒绝重复或挪用其他槽的记录。
            raw_index = item.get("slot", index)
            if type(raw_index) is not int or raw_index != index:
                item = None
        slot = normalize_overlay_slot(item, index, hint_cache=hint_cache)
        if slot["slot"] >= count:
            slot["slot"] = index
        normalized.append(slot)
    return normalized


def _clean_text(value: Any, *, limit: int = 160) -> str:
    text = " ".join(str(value or "").split()).strip()
    return text[:limit]


def normalize_selection_type(value: Any) -> str:
    text = _clean_text(value, limit=32).lower()
    return _SELECTION_TYPE_ALIASES.get(text, text if text in ALLOWED_SELECTION_TYPES else "")


def _coerce_slot_index(value: Any, fallback: int) -> int:
    try:
        index = int(value)
    except (TypeError, ValueError):
        return fallback
    return index if 0 <= index < MAX_SLOT_COUNT else fallback


def _empty_slot(index: int, *, state: str = "empty") -> dict[str, Any]:
    return {
        "slot": index,
        "state": state,
        "augment_id": "",
        "recognition_key": "",
        "visual_variant_id": "",
        "name": "",
        "tier": "",
        "summary": "",
        "confidence": None,
        "diagnostic": "",
        "top_candidates": [],
        "channels": {},
        "acceptance_rule": "",
        "evidence_grade": "",
        "required_frames": 0,
        "observed_frames": 0,
        "slot_generation": 0,
        "replacement_reason": "",
        "candidate_identity": "",
        "rejection_reason": "",
        "temporal_state": "",
        "evidence_hits": 0,
        "evidence_window": 0,
        "required_hits": 0,
        "observed_at": 0.0,
        "elapsed_seconds": 0.0,
        "data_status": "",
        "data_reason": "",
        "generation_id": "",
        "vision_id": "",
        "canonical_id": "",
        "champion_id": "",
    }


def _empty_event(error: str = "") -> dict[str, Any]:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": 0.0,
        "source": {"tag": "local", "kind": "overlay_event"},
        "active": False,
        "selection_type": "",
        "slots": [_empty_slot(index) for index in range(SLOT_COUNT)],
    }
    if error:
        payload["error"] = error
    return payload


def _lookup_hint(augment_id: str, name: str, hint_cache: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if hint_cache is None:
        return {}
    hints = hint_cache.get("hints") if isinstance(hint_cache, Mapping) else None
    if not isinstance(hints, Mapping):
        return {}
    id_candidates = [augment_id, normalize_augment_id(augment_id), normalize_augment_name(augment_id)]
    hint = next((hints.get(candidate) for candidate in id_candidates if candidate and isinstance(hints.get(candidate), Mapping)), None)
    if not isinstance(hint, Mapping) and name:
        name_index = hint_cache.get("name_index")
        if isinstance(name_index, Mapping):
            hinted_id = next(
                (
                    name_index.get(candidate)
                    for candidate in (name, normalize_augment_id(name), normalize_augment_name(name))
                    if candidate and name_index.get(candidate)
                ),
                "",
            )
            if hinted_id:
                hint = hints.get(str(hinted_id)) or hints.get(normalize_augment_id(hinted_id))
    return hint if isinstance(hint, Mapping) else {}


def _normalize_slot_state(value: Any, *, has_name: bool) -> str:
    state = _clean_text(value, limit=24)
    if state in ALLOWED_SLOT_STATES:
        return state
    return "ready" if has_name else "empty"


def _normalize_data_reason(value: Any, legacy_status: Any, *, state: str) -> str:
    """v3 保留精确原因，v2 仅把已知旧码映射到最接近语义。"""

    reason = _clean_text(value, limit=48).lower()
    if reason in DATA_REASONS:
        return reason
    legacy = _clean_text(legacy_status, limit=48).upper()
    if legacy in _LEGACY_DATA_REASON_MAP:
        return _LEGACY_DATA_REASON_MAP[legacy]
    return "recognition_missing" if state == "failed" else ""


def _normalize_top_candidates(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    candidates: list[dict[str, Any]] = []
    for item in list(value)[:3]:
        if not isinstance(item, Mapping):
            continue
        candidate_name = _clean_text(item.get("name"), limit=48)
        candidate_id = _clean_text(item.get("augment_id") or item.get("id"), limit=80)
        try:
            confidence = float(item.get("confidence"))
        except (TypeError, ValueError):
            confidence = 0.0
        candidates.append(
            {
                "augment_id": candidate_id,
                "name": candidate_name,
                "recognition_key": _clean_text(item.get("recognition_key"), limit=80),
                "visual_variant_id": _clean_text(item.get("visual_variant_id") or candidate_id, limit=80),
                "confidence": max(0.0, min(1.0, confidence)),
            }
        )
    return candidates


def _normalize_channels(value: Any) -> dict[str, dict[str, Any]]:
    """保留有限的匹配诊断，避免把无界 sidecar 数据写入长期证据。"""

    if not isinstance(value, Mapping):
        return {}
    channels: dict[str, dict[str, Any]] = {}
    for name in DIAGNOSTIC_CHANNELS:
        raw = value.get(name)
        if not isinstance(raw, Mapping):
            continue
        channel: dict[str, Any] = {"top_candidates": _normalize_top_candidates(raw.get("top_candidates"))}
        for field in ("crop_std", "margin"):
            try:
                channel[field] = round(float(raw.get(field) or 0.0), 4)
            except (TypeError, ValueError):
                channel[field] = 0.0
        if name == "icon_shortlist":
            try:
                channel["group_count"] = max(0, int(raw.get("group_count") or 0))
            except (TypeError, ValueError):
                channel["group_count"] = 0
        channels[name] = channel
    return channels


def normalize_overlay_slot(
    raw_slot: Mapping[str, Any] | None,
    index: int,
    *,
    hint_cache: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """把外部槽位事件收口成 overlay host 可直接渲染的稳定结构。"""

    if not isinstance(raw_slot, Mapping):
        return _empty_slot(index)

    slot_index = _coerce_slot_index(raw_slot.get("slot"), index)
    raw_name = _clean_text(raw_slot.get("name"), limit=48)
    augment_id = _clean_text(raw_slot.get("augment_id") or raw_slot.get("id"), limit=80)
    layered_identity = "recognition_key" in raw_slot or "visual_variant_id" in raw_slot
    hint = _lookup_hint(augment_id, raw_name, hint_cache)
    # 新分层事件显式允许视觉版本为空。只有旧事件完全没有分层字段时，才沿用
    # hint 反填 augment_id 的兼容行为，避免把同名统计 ID 误当成视觉版本。
    if hint and not augment_id and not layered_identity:
        augment_id = _clean_text(hint.get("augment_id"), limit=80)
    # 分层事件的视觉版本只认显式字段：augment_id 现在承载规范文本身份
    # （text_icon_disagree 也会填），不能再反填成"视觉版本"冒充图标证据。
    visual_variant_id = _clean_text(
        raw_slot.get("visual_variant_id") or ("" if layered_identity else augment_id), limit=80
    )

    name = _clean_text(raw_name or hint.get("name"), limit=48)
    tier = _clean_text(raw_slot.get("tier") or hint.get("tier"), limit=24)
    summary = _clean_text(raw_slot.get("summary") or hint.get("summary"), limit=120)
    state = _normalize_slot_state(raw_slot.get("state"), has_name=bool(name))
    diagnostic = _clean_text(raw_slot.get("diagnostic") or raw_slot.get("reason"), limit=80)
    data_reason = _normalize_data_reason(raw_slot.get("data_reason"), raw_slot.get("status_code"), state=state)

    confidence = raw_slot.get("confidence")
    try:
        confidence_value = None if confidence is None else max(0.0, min(1.0, float(confidence)))
    except (TypeError, ValueError):
        confidence_value = None
    try:
        elapsed_seconds = max(0.0, float(raw_slot.get("elapsed_seconds") or 0.0))
    except (TypeError, ValueError):
        elapsed_seconds = 0.0
    try:
        required_frames = max(0, int(raw_slot.get("required_frames") or 0))
    except (TypeError, ValueError):
        required_frames = 0
    try:
        observed_frames = max(0, int(raw_slot.get("observed_frames") or 0))
    except (TypeError, ValueError):
        observed_frames = 0
    def non_negative_int(key: str) -> int:
        try:
            return max(0, int(raw_slot.get(key) or 0))
        except (TypeError, ValueError):
            return 0

    try:
        observed_at = max(0.0, float(raw_slot.get("observed_at") or 0.0))
    except (TypeError, ValueError):
        observed_at = 0.0

    return {
        "slot": slot_index,
        "state": state,
        "augment_id": augment_id,
        "recognition_key": _clean_text(
            raw_slot.get("recognition_key") or normalize_augment_id(name), limit=80
        ),
        "visual_variant_id": visual_variant_id,
        "name": name,
        "tier": tier,
        "summary": summary,
        "confidence": confidence_value,
        "diagnostic": diagnostic,
        "top_candidates": _normalize_top_candidates(raw_slot.get("top_candidates")),
        "channels": _normalize_channels(raw_slot.get("channels")),
        "acceptance_rule": _clean_text(raw_slot.get("acceptance_rule"), limit=80),
        "evidence_grade": _clean_text(raw_slot.get("evidence_grade"), limit=16),
        "required_frames": required_frames,
        "observed_frames": observed_frames,
        "slot_generation": non_negative_int("slot_generation"),
        "replacement_reason": _clean_text(raw_slot.get("replacement_reason"), limit=80),
        "candidate_identity": _clean_text(raw_slot.get("candidate_identity"), limit=80),
        "rejection_reason": _clean_text(raw_slot.get("rejection_reason"), limit=80),
        "temporal_state": _clean_text(raw_slot.get("temporal_state"), limit=32),
        "evidence_hits": non_negative_int("evidence_hits"),
        "evidence_window": non_negative_int("evidence_window"),
        "required_hits": non_negative_int("required_hits"),
        "observed_at": observed_at,
        "elapsed_seconds": elapsed_seconds,
        "data_status": _clean_text(raw_slot.get("data_status"), limit=32),
        "data_reason": data_reason,
        "generation_id": _clean_text(raw_slot.get("generation_id"), limit=128),
        "vision_id": _clean_text(raw_slot.get("vision_id") or raw_slot.get("visual_variant_id"), limit=128),
        "canonical_id": _clean_text(
            raw_slot.get("canonical_id") or raw_slot.get("canonical_augment_id"), limit=128
        ),
        "champion_id": _clean_text(raw_slot.get("champion_id"), limit=128),
    }


def build_overlay_event(
    slots: Sequence[Mapping[str, Any] | None],
    *,
    source_tag: str = "local",
    selection_type: str = "hextech",
    active: bool = True,
    hint_cache: Mapping[str, Any] | None = None,
    slot_count: int = SLOT_COUNT,
) -> dict[str, Any]:
    """构造按显示槽数规范化的 overlay 事件。"""

    if type(slot_count) is not int or slot_count not in (SLOT_COUNT, MAX_SLOT_COUNT):
        raise ValueError("slot_count_invalid")
    normalized_slots = _normalize_slots(list(slots), slot_count, hint_cache=hint_cache)

    generated_at = time.time()
    return {
        "schema_version": SCHEMA_VERSION,
        "build_id": current_build_id(),
        "generated_at": generated_at,
        "timing": {"event_built_at": generated_at},
        "source": {"tag": _clean_text(source_tag, limit=48) or "local", "kind": "overlay_event"},
        "active": bool(active),
        "selection_type": normalize_selection_type(selection_type),
        "slot_count": slot_count,
        "slots": normalized_slots,
    }


def build_inactive_overlay_event(*, source_tag: str = "local") -> dict[str, Any]:
    """构造明确隐藏 overlay 的本地事件。"""

    event = build_overlay_event([], source_tag=source_tag, selection_type="", active=False)
    event["source"].update(
        {
            "selection_window_active": False,
            "ready_slots": 0,
            "content_ready": False,
        }
    )
    return event


def _resolve_event_error(event_payload: Mapping[str, Any], *, now: float | None = None) -> str:
    explicit_error = _clean_text(event_payload.get("error"), limit=48)
    if explicit_error:
        return explicit_error
    if event_payload.get("schema_version") not in ACCEPTED_SCHEMA_VERSIONS:
        return "schema_mismatch"
    if not isinstance(event_payload.get("slots"), list):
        return "event_missing"
    layout_error = _event_layout_error(event_payload)
    if layout_error:
        return layout_error
    if bool(event_payload.get("active")) and not normalize_selection_type(event_payload.get("selection_type")):
        return "selection_type_unknown"
    try:
        generated_at = float(event_payload.get("generated_at") or 0.0)
    except (TypeError, ValueError):
        return "event_missing"
    if not math.isfinite(generated_at) or generated_at <= 0:
        return "event_missing"
    if ((now if now is not None else time.time()) - generated_at) > EVENT_MAX_AGE_SECONDS:
        return "event_expired"
    return ""


def _event_visible(event_payload: Mapping[str, Any], error: str) -> bool:
    if error:
        return False
    selection_type = normalize_selection_type(event_payload.get("selection_type"))
    return bool(event_payload.get("active")) and selection_type in VISIBLE_SELECTION_TYPES


def read_overlay_event(path: str | Path | None = None) -> dict[str, Any]:
    """读取本地 overlay 事件，并返回带 ok/error 的渲染快照。"""

    from hextech.modules.session.runtime_channel import runtime_payload
    transported = runtime_payload("event") if path is None else None
    payload = transported if transported is not None else load_overlay_event(path)
    error = _resolve_event_error(payload)
    if transported is not None and payload.get("schema_version") != SCHEMA_VERSION:
        error = "schema_mismatch"
    selection_type = normalize_selection_type(payload.get("selection_type"))
    raw_slots = payload.get("slots") if isinstance(payload.get("slots"), list) else []
    slot_count = event_slot_count(payload)
    normalized_slots = _normalize_slots(raw_slots, slot_count)
    source = payload.get("source") if isinstance(payload.get("source"), Mapping) else {}
    bad_layout = error in {"slot_count_invalid", "selection_layout_unverified"}

    return {
        "schema_version": payload.get("schema_version", 0),
        "ok": not error,
        "error": error,
        "visible": _event_visible(payload, error),
        "active": bool(payload.get("active")) and not bad_layout,
        "selection_type": selection_type,
        "slot_count": slot_count,
        "selection_label": SELECTION_TYPE_LABELS.get(selection_type, ""),
        "generated_at": payload.get("generated_at", 0.0),
        "build_id": _clean_text(payload.get("build_id"), limit=128),
        "timing": dict(payload.get("timing")) if isinstance(payload.get("timing"), Mapping) else {},
        "source": {**source, "selection_window_active": False} if bad_layout else source,
        "slots": normalized_slots,
        "_acceptance_rules": [
            _clean_text(item, limit=80)
            for item in (
                payload.get("_acceptance_rules")
                if isinstance(payload.get("_acceptance_rules"), list)
                else []
            )[:slot_count]
        ],
    }


def write_overlay_event(event_payload: Mapping[str, Any], path: str | Path | None = None) -> Path:
    """原子写入 v3 overlay 事件；输入 v1/v2 会先作兼容归一。"""

    target = Path(path) if path is not None else OVERLAY_EVENT_FILE
    payload = dict(event_payload)
    raw_slots = payload.get("slots") if isinstance(payload.get("slots"), list) else []
    error = _event_layout_error(payload)
    if error:
        payload["error"] = error
        payload["active"] = False
        source = payload.get("source")
        payload["source"] = {**(source if isinstance(source, Mapping) else {}), "selection_window_active": False}
    slot_count = event_slot_count(payload)
    payload["slot_count"] = slot_count
    payload["slots"] = _normalize_slots(raw_slots if slot_count else [], slot_count)
    payload["schema_version"] = SCHEMA_VERSION
    timing = payload.get("timing") if isinstance(payload.get("timing"), Mapping) else {}
    written_at = time.time()
    payload["timing"] = {**dict(timing), "event_written_at": written_at}
    # Sidecar 在写用户事件后才异步提交 timeline；把同一个精确时间回写到
    # 可变输入，避免 timeline 与落盘事件各自生成近似时间而无法绑定。
    if isinstance(event_payload, dict):
        event_payload["timing"] = dict(payload["timing"])
    from hextech.modules.session.runtime_channel import publish_runtime
    if path is not None or not publish_runtime("event", payload):
        atomic_write_json(target, payload, ensure_ascii=False, indent=2)
    return target


def write_inactive_overlay_event(path: str | Path | None = None) -> Path:
    """写入明确隐藏 overlay 的本地事件。"""

    return write_overlay_event(build_inactive_overlay_event(source_tag="manual-hide"), path)


def load_overlay_event(path: str | Path | None = None) -> dict[str, Any]:
    """读取 overlay 事件；缺失或损坏时返回可诊断错误结构。"""

    target = Path(path) if path is not None else OVERLAY_EVENT_FILE
    try:
        raw_text = target.read_text(encoding="utf-8")
    except OSError:
        return _empty_event("event_missing")
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError:
        return _empty_event("event_damaged")
    return payload if isinstance(payload, dict) else _empty_event("event_damaged")


def write_sample_overlay_event(path: str | Path | None = None) -> Path:
    """写入开发验收样例事件，便于人工确认 overlay 数据通道。"""

    sample_event = build_overlay_event(
        [
            {"slot": 0, "augment_id": "augment_001", "name": "升级：狂妄", "tier": "Gold", "summary": "样例槽位：等待真实识别接入。"},
            {"slot": 1, "augment_id": "augment_002", "name": "神射法师", "tier": "Prismatic", "summary": "样例槽位：本地事件已送达 overlay。"},
            {"slot": 2, "augment_id": "augment_003", "name": "星界躯体", "tier": "Gold", "summary": "样例槽位：仍未启用截图或识别。"},
        ],
        source_tag="manual-sample",
        selection_type="hextech",
        active=True,
    )
    return write_overlay_event(sample_event, path)


def write_fake_detection_overlay_event(path: str | Path | None = None) -> Path:
    """写入假识别事件，用于先验证事件文件到 overlay 三槽位渲染链路。"""

    fake_event = build_overlay_event(
        [
            {
                "slot": 0,
                "augment_id": "fake_augment_a",
                "name": "假识别海克斯 A",
                "tier": "Gold",
                "summary": "假识别输出：事件文件已写入。",
                "confidence": 0.91,
            },
            {
                "slot": 1,
                "augment_id": "fake_augment_b",
                "name": "假识别海克斯 B",
                "tier": "Prismatic",
                "summary": "假识别输出：overlay 应刷新第二槽。",
                "confidence": 0.88,
            },
            {
                "slot": 2,
                "augment_id": "fake_augment_c",
                "name": "假识别海克斯 C",
                "tier": "Silver",
                "summary": "假识别输出：未启用截图或 Vision。",
                "confidence": 0.86,
            },
        ],
        source_tag="fake-detection",
        selection_type="hextech",
        active=True,
    )
    return write_overlay_event(fake_event, path)
