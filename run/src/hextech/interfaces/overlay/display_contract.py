"""显示入口共用的选卡场景、窗口和布局验证。"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from hextech.modules.vision.events import FOUR_CARD_LAYOUT_ID, event_slot_count, observed_slot_panels


def selection_kind(event: Mapping[str, Any]) -> str:
    source = event.get("source") if isinstance(event.get("source"), Mapping) else {}
    kind = source.get("selection_kind", "regular_augment")
    return kind if kind in ("regular_augment", "bonus_augment") else "unknown"


def trusted_slot_layout(
    event: Mapping[str, Any], target_hwnd: int | None, target_rect: tuple[int, int, int, int] | None,
) -> bool:
    count = event_slot_count(event)
    source = event.get("source") if isinstance(event.get("source"), Mapping) else {}
    if count != 4:
        return count == 3 and source.get("layout_id") != FOUR_CARD_LAYOUT_ID
    panels = observed_slot_panels(source)
    observed_rect = source.get("client_rect")
    if (
        not panels or not target_hwnd or source.get("window_hwnd") != target_hwnd
        or target_rect is None or not isinstance(observed_rect, (list, tuple))
        or len(observed_rect) != 4 or any(type(edge) is not int for edge in observed_rect)
    ):
        return False
    width, height = target_rect[2] - target_rect[0], target_rect[3] - target_rect[1]
    return width > 1 and height > 1 and (
        observed_rect[2] - observed_rect[0], observed_rect[3] - observed_rect[1]
    ) == (width, height)


def fragment_selection(event: Mapping[str, Any]) -> bool:
    source = event.get("source") if isinstance(event.get("source"), Mapping) else {}
    return bool(
        str(event.get("selection_type") or "") == "body_shard"
        or str(source.get("scene_kind") or "") == "body_shard"
        or source.get("body_shard_latched")
        or str(source.get("reason") or "") == "body_shard_only"
    )


def ordinary_selection(event: Mapping[str, Any]) -> bool:
    source = event.get("source") if isinstance(event.get("source"), Mapping) else {}
    return bool(
        not fragment_selection(event)
        and str(event.get("selection_type") or source.get("scene_kind") or "") == "hextech"
        and source.get("selection_window_active") is True
        and str(source.get("scene_state") or "") == "active"
    )


def display_profile(width: int, height: int) -> str:
    ratio = max(1, width) / max(1, height)
    if abs(ratio - 16 / 9) < 0.015:
        return "fixed-16:9-v2"
    if abs(ratio - 16 / 10) < 0.015:
        return "fixed-16:10-v2"
    return "unqualified-aspect"


class DisplaySelectionGate:
    """第二道碎片门：同轮的旧事件、缓存或异步结果不能恢复统计。"""

    def __init__(self) -> None:
        self._blocked: tuple[str, str, int] | None = None

    def filter(self, event: Mapping[str, Any]) -> Mapping[str, Any]:
        source = event.get("source") if isinstance(event.get("source"), Mapping) else {}
        try:
            epoch = int(source.get("selection_epoch") or 0)
        except (TypeError, ValueError):
            epoch = 0
        key = (str(source.get("session_id") or ""), str(source.get("game_instance_id") or ""), epoch)
        if fragment_selection(event):
            self._blocked = key
        elif self._blocked is not None and (key[:2] != self._blocked[:2] or epoch > self._blocked[2]):
            self._blocked = None
        blocked = self._blocked is not None and key[:2] == self._blocked[:2] and epoch <= self._blocked[2]
        if blocked:
            return {
                **event, "selection_type": "body_shard", "active": False, "visible": False, "slots": [],
                "source": {**source, "reason": "body_shard_only", "body_shard_latched": True,
                           "selection_window_active": False, "ready_slots": 0, "scene_state": "blocked"},
            }
        if not ordinary_selection(event) and source.get("selection_window_active") is True and not source.get("transient_pause"):
            return {**event, "active": False, "visible": False, "slots": [],
                    "source": {**source, "selection_window_active": False, "ready_slots": 0}}
        return event
