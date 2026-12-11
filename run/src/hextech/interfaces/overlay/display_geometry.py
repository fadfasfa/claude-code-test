"""三槽显示专用固定锚点与四槽实际卡面的内部排版。

1440p 锚点由 2026-09-16 原始选卡截图测量；其他规格仍保留未验收基线。
截图校准不等于修复后的真机呈现验收，也不改变识别 ROI。
"""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache

from .display_contract import display_profile

DISPLAY_GEOMETRY_VERSION = "display-anchors-v2"
OBSERVED_GEOMETRY_VERSION = "four-card-interior-v1"
CALIBRATION_SHA256 = "6d2e07eecf87dcff4f8f9d3f8b4efecc4e23c4fea4c7db476d8fe9a9c9f377ea"
_PANELS_16_9 = ((.198, .155, .384, .690), (.410, .155, .597, .690), (.623, .155, .811, .690))
_PANELS_16_10 = ((.198, .175, .384, .655), (.410, .175, .597, .655), (.623, .175, .811, .655))
# 每个已支持尺寸的统计内框单独定义，不由视觉识别卡框计算。
_STAT_BOXES = {
    # Dark straight-edge interiors: [625,970), [1115,1460), [1605,1950).
    # Inset 6px; bottom remains above the chamfer (starts near y=878).
    (2560, 1440): ((631, 780, 964, 876), (1121, 780, 1454, 876), (1611, 780, 1944, 876)),
    (2560, 1600): ((557, 916, 933, 988), (1101, 916, 1477, 988), (1647, 916, 2023, 988)),
    (1920, 1080): ((417, 646, 699, 700), (825, 646, 1107, 700), (1235, 646, 1517, 700)),
    (1920, 1200): ((417, 687, 699, 741), (825, 687, 1107, 741), (1235, 687, 1517, 741)),
    (1280, 720): ((278, 431, 466, 477), (550, 431, 738, 477), (823, 431, 1011, 477)),
}

SlotPanels = tuple[tuple[float, float, float, float], ...]


def display_card_panels(viewport: tuple[int, int]) -> tuple[tuple[float, float, float, float], ...]:
    width, height = viewport
    if width <= 1 or height <= 1:
        raise ValueError("overlay viewport is not ready")
    # 非目标比例沿用旧的显示 fallback，但元数据明确标记未验收。
    return _PANELS_16_9 if width / height >= 1.70 else _PANELS_16_10


def display_stat_boxes(
    viewport: tuple[int, int], slot_panels: SlotPanels = (),
) -> tuple[tuple[int, int, int, int], ...]:
    width, height = viewport
    if slot_panels:
        # 在本帧确认的卡面内部留边。四槽实拍的文字留白尚需独立校准。
        return tuple(
            (round((left + .07 * (right - left)) * width),
             round((top + .72 * (bottom - top)) * height),
             round((right - .07 * (right - left)) * width),
             round((top + .87 * (bottom - top)) * height))
            for left, top, right, bottom in slot_panels
        )
    panels = display_card_panels(viewport)
    if viewport in _STAT_BOXES:
        return _STAT_BOXES[viewport]
    cards = [tuple(round(value * (width if i % 2 == 0 else height)) for i, value in enumerate(p)) for p in panels]
    card_height = cards[0][3] - cards[0][1]
    scale = max(.1, min(2.5, min((cards[0][2] - cards[0][0]) / 477, card_height / 768)))
    top = cards[0][1] + int(card_height * .829)
    bottom = min(cards[0][3], top + min(card_height, max(46, round(72 * scale))))
    safe_width = max(1, int(376 * width / 2560 + .5))
    return tuple(((left + right) // 2 - safe_width // 2, top,
                  (left + right) // 2 - safe_width // 2 + safe_width, bottom)
                 for left, _, right, _ in cards)


@lru_cache(maxsize=32)
def display_geometry_key(viewport: tuple[int, int], slot_panels: SlotPanels = ()) -> str:
    version = OBSERVED_GEOMETRY_VERSION if slot_panels else DISPLAY_GEOMETRY_VERSION
    encoded = json.dumps((version, viewport, slot_panels or display_card_panels(viewport),
                          display_stat_boxes(viewport, slot_panels)), separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def display_geometry_metadata(viewport: tuple[int, int], slot_panels: SlotPanels = ()) -> dict[str, object]:
    if slot_panels:
        return {
            "display_profile": "four-card-observed",
            "anchor_version": OBSERVED_GEOMETRY_VERSION,
            "anchor_fingerprint": display_geometry_key(viewport, slot_panels),
            "anchor_qualification": "pending_real_device",
            "anchor_source": "observed_card_panels",
            "calibration_evidence_sha256": "",
            "calibration_scope": "",
            "resolution_qualification": "unqualified",
        }
    measured = viewport == (2560, 1440)
    return {
        "display_profile": display_profile(*viewport),
        "anchor_version": DISPLAY_GEOMETRY_VERSION,
        "anchor_fingerprint": display_geometry_key(viewport),
        "anchor_qualification": "screenshot_calibrated_pending_presentation" if measured else "pending_real_device",
        "calibration_evidence_sha256": CALIBRATION_SHA256 if measured else "",
        "anchor_source": "measured_stat_interior" if measured else "preserved_display_baseline",
        "calibration_scope": "stats_only_2560x1440_observed_frame" if measured else "",
        "resolution_qualification": "compatibility" if viewport == (1280, 720)
        else "target" if viewport in _STAT_BOXES else "unqualified",
    }
