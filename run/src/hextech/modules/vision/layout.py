"""Overlay V2 选择版式检测。

本模块在当前帧联合判断选择按钮与卡面结构。三卡沿用现有局部变换，
四卡从实际像素定位卡面。

调用方: overlay.renderer、overlay.vision.sidecar、dev_checks; 关键依赖: numpy。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import numpy as np
from PIL import Image
from hextech.modules.vision.events import FOUR_CARD_LAYOUT_ID


BUTTON_CENTER_X = 0.50
BUTTON_CENTER_Y = 0.794
BUTTON_EXPECTED_WIDTH = 0.111
BUTTON_EXPECTED_HEIGHT = 0.043
BUTTON_INNER_HEIGHT_RATIO = 0.92
BUTTON_CENTER_SNAP_TOLERANCE = 0.008
BUTTON_SEARCH_REGION = (0.39, 0.765, 0.61, 0.855)
BUTTON_CENTER_X_TOLERANCE = 0.045
BUTTON_CENTER_Y_TOLERANCE = 0.038
BUTTON_WIDTH_RANGE = (0.085, 0.18)
BUTTON_HEIGHT_RANGE = (0.016, 0.060)
BUTTON_ASPECT_RANGE = (3.5, 10.5)
BUTTON_MIN_BLUE_PIXELS = 80
BUTTON_MIN_BLUE_RATIO = 0.15
BUTTON_MIN_SOLIDITY = 0.42
BUTTON_SCAN_DOWNSAMPLE = 4
CARD_PANEL_SCORE_DOWNSAMPLE = 2
CARD_BORDER_MIN_CONTRAST = 24.0
CARD_BORDER_MIN_LUMINANCE = 75.0
CARD_BORDER_SIDE_COVERAGE = 0.65
CARD_BORDER_END_COVERAGE = 0.50
CARD_OUTLINE_SCAN_REGION = (0.0, 0.09, 1.0, 0.75)

CARD_PANELS_16_10 = (
    (0.198, 0.175, 0.384, 0.655),
    (0.410, 0.175, 0.597, 0.655),
    (0.623, 0.175, 0.811, 0.655),
)
CARD_PANELS_16_9 = (
    (0.198, 0.155, 0.384, 0.690),
    (0.410, 0.155, 0.597, 0.690),
    (0.623, 0.155, 0.811, 0.690),
)
CARD_PANEL_16_9_MIN_ASPECT = 1.70
SLOT_REROLL_BUTTON_WIDTH = 0.048
SLOT_REROLL_BUTTON_HEIGHT = 0.046
SLOT_REROLL_BUTTON_TOP_GAP = 0.024


@dataclass(frozen=True)
class LayoutTransform:
    """相对屏幕中心的平移与统一缩放。"""

    dx_ratio: float = 0.0
    dy_ratio: float = 0.0
    scale: float = 1.0


@dataclass(frozen=True)
class SceneObservation:
    """单帧选择版式观察；`present` 不包含跨帧稳定语义。"""

    present: bool
    scene_state: str
    score: float
    layout_id: str
    button_box: tuple[int, int, int, int] | None
    button_blue_ratio: float
    panel_scores: tuple[float, ...]
    transform: LayoutTransform
    card_residue: bool
    reason: str = ""
    slot_panels: tuple[tuple[float, float, float, float], ...] = ()


def pick_card_panels(viewport_size: tuple[int, int]) -> tuple[tuple[float, float, float, float], ...]:
    """按窗口宽高比选择三卡面板比例；renderer 和 sidecar 必须共用这一条规则。"""

    width, height = (max(1, int(value)) for value in viewport_size)
    aspect = width / max(1, height)
    return CARD_PANELS_16_9 if aspect >= CARD_PANEL_16_9_MIN_ASPECT else CARD_PANELS_16_10


def pick_slot_interaction_boxes(
    viewport_size: tuple[int, int],
    *,
    observed_panels: tuple[tuple[float, float, float, float], ...] = (),
) -> tuple[tuple[tuple[float, float, float, float], ...], ...]:
    """返回每槽卡面与下方重随按钮的归一化命中框。

    真机重随按钮位于卡面之外；只复用 ``pick_card_panels`` 会漏掉完整的
    down-edge。按钮框由同版式卡面中心派生，避免再维护一套独立横向坐标。
    """

    interactions: list[tuple[tuple[float, float, float, float], ...]] = []
    baseline = pick_card_panels(viewport_size)
    for panel in observed_panels or baseline:
        left, _top, right, bottom = panel
        center_x = (left + right) / 2.0
        baseline_left, baseline_top, baseline_right, baseline_bottom = baseline[0]
        sx = (right - left) / (baseline_right - baseline_left) if observed_panels else 1.0
        sy = (bottom - _top) / (baseline_bottom - baseline_top) if observed_panels else 1.0
        reroll_top = bottom + SLOT_REROLL_BUTTON_TOP_GAP * sy
        reroll = (
            center_x - SLOT_REROLL_BUTTON_WIDTH * sx / 2.0,
            reroll_top,
            center_x + SLOT_REROLL_BUTTON_WIDTH * sx / 2.0,
            reroll_top + SLOT_REROLL_BUTTON_HEIGHT * sy,
        )
        interactions.append((panel, reroll))
    return tuple(interactions)


def _component_boxes(mask: np.ndarray) -> list[tuple[int, int, int, int, int]]:
    """返回二值 mask 的 8 邻域组件框与像素数；输入已下采样。"""

    height, width = mask.shape
    seen = np.zeros(mask.shape, dtype=bool)
    boxes: list[tuple[int, int, int, int, int]] = []
    for start_y in range(height):
        for start_x in range(width):
            if not mask[start_y, start_x] or seen[start_y, start_x]:
                continue
            stack = [(start_x, start_y)]
            seen[start_y, start_x] = True
            min_x = max_x = start_x
            min_y = max_y = start_y
            count = 0
            while stack:
                x, y = stack.pop()
                count += 1
                min_x, max_x = min(min_x, x), max(max_x, x)
                min_y, max_y = min(min_y, y), max(max_y, y)
                for ny in range(max(0, y - 1), min(height, y + 2)):
                    for nx in range(max(0, x - 1), min(width, x + 2)):
                        if mask[ny, nx] and not seen[ny, nx]:
                            seen[ny, nx] = True
                            stack.append((nx, ny))
            boxes.append((min_x, min_y, max_x + 1, max_y + 1, count))
    return boxes


def _button_geometry_valid(
    box: tuple[int, int, int, int],
    image_size: tuple[int, int],
    *,
    blue_pixels: int,
) -> bool:
    width, height = image_size
    left, top, right, bottom = box
    box_width = max(1, right - left)
    box_height = max(1, bottom - top)
    center_x = (left + right) / 2.0 / max(1, width)
    center_y = (top + bottom) / 2.0 / max(1, height)
    width_ratio = box_width / max(1, width)
    height_ratio = box_height / max(1, height)
    aspect = box_width / max(1, box_height)
    solidity = blue_pixels / max(1, box_width * box_height)
    return bool(
        abs(center_x - BUTTON_CENTER_X) <= BUTTON_CENTER_X_TOLERANCE
        and abs(center_y - BUTTON_CENTER_Y) <= BUTTON_CENTER_Y_TOLERANCE
        and BUTTON_WIDTH_RANGE[0] <= width_ratio <= BUTTON_WIDTH_RANGE[1]
        and BUTTON_HEIGHT_RANGE[0] <= height_ratio <= BUTTON_HEIGHT_RANGE[1]
        and BUTTON_ASPECT_RANGE[0] <= aspect <= BUTTON_ASPECT_RANGE[1]
        and blue_pixels >= BUTTON_MIN_BLUE_PIXELS
        and solidity >= BUTTON_MIN_SOLIDITY
    )


def detect_expected_button(image: Image.Image) -> tuple[tuple[int, int, int, int] | None, float]:
    """只在底部中央预期区域寻找真实选择按钮。"""

    width, height = image.size
    sx0 = int(round(BUTTON_SEARCH_REGION[0] * width))
    sy0 = int(round(BUTTON_SEARCH_REGION[1] * height))
    sx1 = int(round(BUTTON_SEARCH_REGION[2] * width))
    sy1 = int(round(BUTTON_SEARCH_REGION[3] * height))
    # 按钮只可能出现在底部中央；避免每帧为这一小块 ROI 复制整张 4K RGB 数组。
    search = np.asarray(image.crop((sx0, sy0, sx1, sy1)).convert("RGB"), dtype=np.uint8)
    region = search[::BUTTON_SCAN_DOWNSAMPLE, ::BUTTON_SCAN_DOWNSAMPLE]
    if region.size == 0:
        return None, 0.0
    red, green, blue = region[:, :, 0], region[:, :, 1], region[:, :, 2]
    mask = (
        (blue >= 100)
        & (green >= 70)
        & (red <= 110)
        & ((blue.astype(np.int16) - red.astype(np.int16)) >= 45)
        & ((green.astype(np.int16) - red.astype(np.int16)) >= 15)
        & (blue.astype(np.int16) >= green.astype(np.int16) - 20)
    )
    candidates: list[tuple[float, tuple[int, int, int, int], float]] = []
    for left, top, right, bottom, count in _component_boxes(mask):
        box = (
            sx0 + left * BUTTON_SCAN_DOWNSAMPLE,
            sy0 + top * BUTTON_SCAN_DOWNSAMPLE,
            min(width, sx0 + right * BUTTON_SCAN_DOWNSAMPLE),
            min(height, sy0 + bottom * BUTTON_SCAN_DOWNSAMPLE),
        )
        blue_pixels = count * BUTTON_SCAN_DOWNSAMPLE * BUTTON_SCAN_DOWNSAMPLE
        if not _button_geometry_valid(box, image.size, blue_pixels=blue_pixels):
            continue
        crop = np.asarray(image.crop(box).convert("RGB"), dtype=np.uint8)
        if crop.size == 0:
            continue
        crop_red = crop[:, :, 0].astype(np.int16)
        crop_green = crop[:, :, 1].astype(np.int16)
        crop_blue = crop[:, :, 2].astype(np.int16)
        crop_mask = (
            (crop_blue >= 100)
            & (crop_green >= 70)
            & (crop_red <= 110)
            & ((crop_blue - crop_red) >= 45)
            & ((crop_green - crop_red) >= 15)
            & (crop_blue >= crop_green - 20)
        )
        blue_ratio = float(np.mean(crop_mask)) if crop_mask.size else 0.0
        if blue_ratio < BUTTON_MIN_BLUE_RATIO:
            continue
        center_x = (box[0] + box[2]) / 2.0 / max(1, width)
        center_y = (box[1] + box[3]) / 2.0 / max(1, height)
        position_error = (
            abs(center_x - BUTTON_CENTER_X) / BUTTON_CENTER_X_TOLERANCE
            + abs(center_y - BUTTON_CENTER_Y) / BUTTON_CENTER_Y_TOLERANCE
        )
        candidates.append((blue_ratio - 0.08 * position_error, box, blue_ratio))
    if not candidates:
        return None, 0.0
    _, box, ratio = max(candidates, key=lambda item: item[0])
    return box, ratio


def _ratio_box(box: Sequence[float], size: tuple[int, int]) -> tuple[int, int, int, int]:
    width, height = size
    return (
        max(0, min(width - 1, int(round(float(box[0]) * width)))),
        max(0, min(height - 1, int(round(float(box[1]) * height)))),
        max(1, min(width, int(round(float(box[2]) * width)))),
        max(1, min(height, int(round(float(box[3]) * height)))),
    )


def apply_transform(
    box: Sequence[float],
    size: tuple[int, int],
    transform: LayoutTransform,
) -> tuple[int, int, int, int]:
    """把归一化 ROI 围绕屏幕中心应用版式 transform。"""

    left, top, right, bottom = (float(value) for value in box)
    center_x = (left + right) / 2.0
    center_y = (top + bottom) / 2.0
    half_width = (right - left) * transform.scale / 2.0
    half_height = (bottom - top) * transform.scale / 2.0
    next_box = (
        center_x + transform.dx_ratio - half_width,
        center_y + transform.dy_ratio - half_height,
        center_x + transform.dx_ratio + half_width,
        center_y + transform.dy_ratio + half_height,
    )
    return _ratio_box(next_box, size)


def _button_transform(
    button_box: tuple[int, int, int, int],
    image_size: tuple[int, int],
) -> LayoutTransform:
    """把蓝色按钮组件转换为稳定 ROI transform。

    Win32 捕获到的选择按钮会随动画和抗锯齿在“外框+内填充”和“仅内填充”
    之间跳变。内填充框足以证明按钮存在，但它比真实按钮更矮、更靠下；若直接
    用它的中心计算 ROI，会把名称区域下移并截到按钮边缘。
    """

    width, height = image_size
    left, top, right, bottom = button_box
    center_x = (left + right) / 2.0 / max(1, width)
    raw_center_y = (top + bottom) / 2.0 / max(1, height)
    button_width = (right - left) / max(1, width)
    button_height = (bottom - top) / max(1, height)

    center_y = raw_center_y
    if button_height < BUTTON_EXPECTED_HEIGHT * BUTTON_INNER_HEIGHT_RATIO:
        expanded_center_y = bottom / max(1, height) - BUTTON_EXPECTED_HEIGHT / 2.0
        if abs(expanded_center_y - BUTTON_CENTER_Y) < abs(raw_center_y - BUTTON_CENTER_Y):
            center_y = expanded_center_y
        button_width = max(button_width, BUTTON_EXPECTED_WIDTH)

    if abs(center_y - BUTTON_CENTER_Y) <= BUTTON_CENTER_SNAP_TOLERANCE:
        center_y = BUTTON_CENTER_Y
    if abs(center_x - BUTTON_CENTER_X) <= BUTTON_CENTER_SNAP_TOLERANCE:
        center_x = BUTTON_CENTER_X

    return LayoutTransform(
        dx_ratio=center_x - BUTTON_CENTER_X,
        dy_ratio=center_y - BUTTON_CENTER_Y,
        scale=max(0.90, min(1.10, button_width / BUTTON_EXPECTED_WIDTH)),
    )


def _continuous_coverage(values: np.ndarray) -> float:
    """Longest supported edge run; scattered highlights are not a card border."""
    if not values.size:
        return 0.0
    padded = np.concatenate(([False], values, [False])).astype(np.int8)
    changes = np.diff(padded)
    starts, ends = np.flatnonzero(changes == 1), np.flatnonzero(changes == -1)
    return float(np.max(ends - starts) / values.size) if starts.size else 0.0


def _panel_score(image: Image.Image, box: tuple[int, int, int, int], *, downsample: bool = True) -> float:
    crop = image.crop(box).convert("RGB")
    if downsample and min(crop.size) >= CARD_PANEL_SCORE_DOWNSAMPLE * 16:
        resampling = getattr(getattr(Image, "Resampling", Image), "NEAREST")
        crop = crop.resize(
            (
                max(1, crop.width // CARD_PANEL_SCORE_DOWNSAMPLE),
                max(1, crop.height // CARD_PANEL_SCORE_DOWNSAMPLE),
            ),
            resampling,
        )
    panel = np.asarray(crop, dtype=np.uint8)
    if panel.size == 0:
        return 0.0
    height, width, _ = panel.shape
    inset_x = max(2, int(width * 0.10))
    inset_y = max(2, int(height * 0.08))
    interior = panel[inset_y : max(inset_y + 1, height - inset_y), inset_x : max(inset_x + 1, width - inset_x)]
    high = interior.max(axis=2)
    dark_ratio = float(np.mean(high < 95)) if high.size else 0.0

    # Silver/prismatic borders are legitimate. Require spatially continuous,
    # contrasting side edges and an end edge, never a particular border hue.
    channels = panel.astype(np.int16)
    luminance = (channels[:, :, 0] + 2 * channels[:, :, 1] + channels[:, :, 2]) / 4.0
    inner_luminance = luminance[inset_y:height-inset_y, inset_x:width-inset_x]
    if not inner_luminance.size or dark_ratio < 0.45:
        return 0.0
    threshold = max(CARD_BORDER_MIN_LUMINANCE, float(np.median(inner_luminance)) + CARD_BORDER_MIN_CONTRAST)
    bright = luminance >= threshold
    edge_x, edge_y = max(2, int(width * 0.10)), max(2, int(height * 0.08))
    left = _continuous_coverage(np.any(bright[inset_y:height-inset_y, :edge_x], axis=1))
    right = _continuous_coverage(np.any(bright[inset_y:height-inset_y, -edge_x:], axis=1))
    top = _continuous_coverage(np.any(bright[:edge_y, inset_x:width-inset_x], axis=0))
    bottom = _continuous_coverage(np.any(bright[-edge_y:, inset_x:width-inset_x], axis=0))
    if min(left, right) < CARD_BORDER_SIDE_COVERAGE or max(top, bottom) < CARD_BORDER_END_COVERAGE:
        return 0.0
    dark_score = min(1.0, dark_ratio / 0.62)
    border_score = min(left, right, max(top, bottom))
    return 0.62 * dark_score + 0.38 * border_score


def _aligned_panel_score(image: Image.Image, definition: Sequence[float], transform: LayoutTransform) -> float:
    """Bounded in-slot alignment, not a new global layout or OCR transform.

    Button fill width can contract the estimated frame while the card centres
    shift inward. Probe only three positions, retaining the original fast path.
    A sparse capture must never use its black padding as structural evidence.
    """
    box = apply_transform(definition, image.size, transform)
    offset = round((box[2] - box[0]) * 0.12)
    x, y = image.info.get("hextech_roi_origin", (0, 0))
    w, h = image.info.get("hextech_roi_size", image.size)
    best = 0.0
    for shift in (0, offset, -offset):
        candidate = (box[0]+shift, box[1], box[2]+shift, box[3])
        if not (x <= candidate[0] < candidate[2] <= x+w and y <= candidate[1] < candidate[3] <= y+h):
            continue
        best = max(best, _panel_score(image, candidate))
        if best >= 0.58:
            break
    return best


def _four_card_outlines(
    image: Image.Image,
    button_box: tuple[int, int, int, int],
    legacy_panels: Sequence[Sequence[float]],
    transform: LayoutTransform,
) -> tuple[tuple[tuple[float, float, float, float], ...], tuple[float, ...], bool]:
    """Measure repeated card edges across the client instead of assuming four positions."""
    left, top, right, bottom = _ratio_box(CARD_OUTLINE_SCAN_REGION, image.size)
    x, y = image.info.get("hextech_roi_origin", (0, 0))
    w, h = image.info.get("hextech_roi_size", image.size)
    if not (x <= left and y <= top and x + w >= right and y + h >= bottom):
        return (), (), False
    scan = image.crop((left, top, right, bottom)).convert("L")
    scan_width = min(scan.width, 576)
    scan_height = round(scan.height * scan_width / scan.width)
    if scan_width < 128 or scan_height < 64:
        return (), (), False
    # Max-pool the brightness mask so a real single-pixel outline survives downsampling.
    rows = np.arange(scan_height) * scan.height // scan_height
    bright = np.asarray(scan)[rows] >= CARD_BORDER_MIN_LUMINANCE
    columns = np.arange(scan_width) * scan.width // scan_width
    bright = np.logical_or.reduceat(bright, columns, axis=1)
    # Single-pixel interruptions in a border are common at the downsampled resolution.
    bright[1:-1] |= bright[:-2] & bright[2:]
    runs = np.diff(np.pad(bright, ((1, 1), (0, 0))).astype(np.int8), axis=0)
    outlines: list[tuple[int, int, int]] = []
    for col in np.flatnonzero(np.count_nonzero(bright, axis=0) >= 0.43 * scan_height):
        starts, stops = np.flatnonzero(runs[:, col] == 1), np.flatnonzero(runs[:, col] == -1)
        index = int(np.argmax(stops - starts))
        y1, y2 = int(starts[index]), int(stops[index])
        if y2 - y1 < 0.43 * scan_height:
            continue
        if outlines and col - outlines[-1][0] <= 2 and abs(y1 - outlines[-1][1]) <= 4:
            previous = outlines[-1]
            outlines[-1] = (int(col), min(y1, previous[1]), max(y2, previous[2]))
        else:
            outlines.append((int(col), y1, y2))

    candidates: list[tuple[int, int, int, int]] = []
    for (x1, y1, b1), (x2, y2, b2) in zip(outlines, outlines[1:]):
        if not 0.08 <= (x2 - x1) / scan_width <= 0.24 or max(abs(y1 - y2), abs(b1 - b2)) > 0.04 * scan_height:
            continue
        inset = max(2, round((x2 - x1) * .1))
        end_x = slice(x1 + inset, x2 - inset)
        top_edge = bright[max(0, min(y1, y2)-3):max(y1, y2)+9, end_x]
        bottom_edge = bright[max(0, min(b1, b2)-9):max(b1, b2)+3, end_x]
        if max(_continuous_coverage(np.any(edge, axis=0)) for edge in (top_edge, bottom_edge)) < CARD_BORDER_END_COVERAGE:
            continue
        # Use the bounded scale of the scan to convert measured edges to the source frame.
        panel_box = (
            max(left, left + int((x1 - 1) * (right - left) / scan_width)),
            max(top, top + int((min(y1, y2) - 1) * (bottom - top) / scan_height)),
            min(right, left + round((x2 + 2) * (right - left) / scan_width)),
            min(bottom, top + round((max(b1, b2) + 1) * (bottom - top) / scan_height)),
        )
        if panel_box[3] < button_box[1]:
            candidates.append(panel_box)
    if len(candidates) < 3:
        return (), (), False
    if len(candidates) == 3:
        known_centers = [(panel[0] + panel[2]) / 2.0 + transform.dx_ratio for panel in legacy_panels]
        widths = [(box[2] - box[0]) / image.width for box in candidates]
        outside_legacy = [
            box for box in candidates
            if min(abs((box[0] + box[2]) / (2 * image.width) - center) for center in known_centers) > .04
        ]
        expected_width = (legacy_panels[0][2] - legacy_panels[0][0]) * transform.scale
        if len(outside_legacy) < 2 or max(widths) >= expected_width * .94:
            return (), (), False
    panels: list[tuple[tuple[float, float, float, float], float]] = []
    for panel_box in candidates:
        score = _panel_score(image, panel_box, downsample=False)
        if score >= 0.58:
            panels.append((tuple(value / image.size[index % 2] for index, value in enumerate(panel_box)), score))
    if len(panels) < 3:
        return (), (), False
    if len(panels) != 4:
        return (), (), True
    boxes, scores = zip(*panels, strict=True)
    widths = [box[2] - box[0] for box in boxes]
    gaps = [after[0] - before[2] for before, after in zip(boxes, boxes[1:])]
    if (
        max(widths) > 1.16 * min(widths) or min(gaps) <= 0 or max(gaps) > 2.2 * min(gaps)
        or max(box[1] for box in boxes) - min(box[1] for box in boxes) > 0.035
        or max(box[3] for box in boxes) - min(box[3] for box in boxes) > 0.035
        or abs((boxes[0][0] + boxes[-1][2]) / 2 - sum(button_box[::2]) / (2 * image.width)) > 0.055
    ):
        return (), (), True
    return boxes, scores, False


def detect_selection_scene(image: Image.Image, *, layout_id: str) -> SceneObservation:
    """用按钮和可测卡面结构判断单帧选择场景。"""

    button_box, blue_ratio = detect_expected_button(image)
    panel_defs = pick_card_panels(image.size)
    if button_box is None:
        transform = LayoutTransform()
        panel_scores = tuple(_aligned_panel_score(image, box, transform) for box in panel_defs)
        return SceneObservation(
            present=False,
            scene_state="absent",
            score=0.0,
            layout_id=layout_id,
            button_box=None,
            button_blue_ratio=0.0,
            panel_scores=tuple(round(value, 6) for value in panel_scores),
            transform=transform,
            card_residue=any(score >= 0.35 for score in panel_scores),
            reason="selection_scene_not_detected",
        )

    transform = _button_transform(button_box, image.size)
    panel_scores = tuple(_aligned_panel_score(image, box, transform) for box in panel_defs)
    four_panels, four_scores, ambiguous = _four_card_outlines(image, button_box, panel_defs, transform)
    if four_panels:
        button_score = .42 * min(1.0, blue_ratio / .45)
        return SceneObservation(
            present=True, scene_state="candidate", score=round(button_score + .58 * sum(four_scores) / len(four_scores), 6),
            layout_id=FOUR_CARD_LAYOUT_ID, button_box=button_box,
            button_blue_ratio=round(blue_ratio, 6), panel_scores=four_scores,
            transform=LayoutTransform(), card_residue=True, slot_panels=four_panels,
        )
    passed_panels = sum(score >= 0.58 for score in panel_scores)
    panel_mean = sum(panel_scores) / 3.0
    score = min(1.0, 0.42 * min(1.0, blue_ratio / 0.45) + 0.58 * panel_mean)
    present = not ambiguous and passed_panels >= 2 and score >= 0.62
    return SceneObservation(
        present=present,
        scene_state="candidate" if present else "absent",
        score=round(score, 6),
        layout_id=layout_id,
        button_box=button_box,
        button_blue_ratio=round(blue_ratio, 6),
        panel_scores=tuple(round(value, 6) for value in panel_scores),
        transform=transform,
        card_residue=any(score >= 0.35 for score in panel_scores),
        reason="selection_layout_unverified" if ambiguous else "" if present else "selection_layout_missing",
    )
