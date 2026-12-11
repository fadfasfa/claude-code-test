"""Four observed cards through capture, Vision, lifecycle, and IPC."""

from __future__ import annotations

import time
from threading import Event
from types import SimpleNamespace

from PIL import Image, ImageDraw

from hextech.infrastructure.vision import mouse_transition, sidecar, sidecar_detection, sidecar_event_loop
from hextech.infrastructure.vision.frame_pipeline import process_captured_frame
from hextech.infrastructure.vision.held_scene import CaptureBinding
from hextech.infrastructure.vision.mouse_transition import MouseTransitionObserver
from hextech.infrastructure.vision.ocr_shadow import OcrShadowRuntime
from hextech.infrastructure.vision.sidecar_diagnostics import _selection_timeline_entry
from hextech.infrastructure.vision.state import SelectionTracker
from hextech.modules.vision.events import (
    FOUR_CARD_LAYOUT_ID,
    build_overlay_event,
    observed_slot_panels,
    read_overlay_event,
    write_overlay_event,
)
from hextech.modules.vision.layout import LayoutTransform, apply_transform, detect_selection_scene, pick_slot_interaction_boxes


def _frame(starts=(145, 335, 525, 715)):
    frame = Image.new("RGB", (1024, 640), (12, 12, 12))
    draw = ImageDraw.Draw(frame)
    for left in starts:
        draw.rectangle((left, 105, left + 160, 420), outline=(200, 190, 175), width=5)
    draw.rectangle((455, 491, 569, 523), fill=(45, 140, 225))
    return frame


def test_four_card_measured_capture_latest_event_reroll_and_pause(monkeypatch, tmp_path):
    origin = (-36, 10)
    client = (origin[0], origin[1], origin[0] + 1024, origin[1] + 640)
    source_image = _frame()
    backend = SimpleNamespace(capture_rgb=lambda box: source_image.crop((
        box[0] - origin[0], box[1] - origin[1], box[2] - origin[0], box[3] - origin[1],
    )))
    frame = sidecar._capture_lol_game_rect(client, backend=backend)
    assert frame is not None
    assert frame.info["hextech_roi_origin"][0] == 0
    assert frame.info["hextech_roi_size"][0] == source_image.width

    def match(_image, boxes, _templates, **kwargs):
        assert len(boxes) == len(kwargs["name_boxes"])
        rows = []
        for index in range(len(boxes)):
            candidate = {"augment_id": str(index + 100), "name": f"card{index}", "confidence": .99}
            rows.append({"slot": index, "channels": {
                "observed_name": {"margin": .25, "top_candidates": [candidate]},
            }})
        return rows, {}

    tracker = SelectionTracker()
    contexts = []
    feedback = []
    mouse = {"down": False, "cursor": (9999, 9999)}

    def observe(_crops, slots, **_kwargs):
        assert len(contexts[-1]["slot_generations"]) == len(slots)

    ocr = SimpleNamespace(
        set_production_context=lambda **context: contexts.append(context),
        observe=observe,
        drain_completed_evidence=lambda **_kwargs: [],
        record_completed_outcomes=lambda _: None,
    )
    observer = MouseTransitionObserver(button_probe=lambda: mouse["down"], cursor_probe=lambda: mouse["cursor"])
    monkeypatch.setattr(sidecar_detection, "_detect_slots", match)
    monkeypatch.setattr(sidecar, "is_left_mouse_button_down", lambda: mouse["down"], raising=False)
    monkeypatch.setattr(sidecar_event_loop, "get_cursor_screen_position", lambda: mouse["cursor"])
    monkeypatch.setattr(mouse_transition, "get_cursor_screen_position", lambda: mouse["cursor"])
    now = time.time()

    def tick(frame_id, captured=frame):
        captured_at = now + frame_id / 20
        raw, event, _ = process_captured_frame(
            captured, [], sidecar=sidecar, tracker=tracker, ocr=ocr, binding=CaptureBinding("game", 4, client, 1),
            frame_id=frame_id, capture_started_at=captured_at - .01, captured_at=captured_at, preset="auto",
            min_confidence=.8, held_scene=None, mouse_observer=observer, left_mouse_was_down=False,
            minimum_captured_at=0., publish_scene=feedback.append,
        )
        return raw, event

    raw, candidate = tick(1)
    assert candidate["slot_count"] == 4 and not candidate["active"]
    assert raw["source"]["layout_id"] == FOUR_CARD_LAYOUT_ID
    panels = observed_slot_panels(raw["source"])
    assert len(panels) == 4
    assert abs(panels[-1][0] * frame.width - 715) <= 6
    assert contexts[-1]["slot_generations"] == [1, 1, 1, 1]

    _, active = tick(2)
    assert active["active"] and active["source"]["content_ready"]
    assert [slot["augment_id"] for slot in active["slots"]] == ["100", "101", "102", "103"]
    assert active["source"]["selection_kind"] == "unknown"
    assert _selection_timeline_entry(active, 2)["slots"][3]["augment_id"] == "103"
    event_file = tmp_path / "event.json"
    write_overlay_event(active, event_file)
    assert read_overlay_event(event_file)["slots"][3]["augment_id"] == "103"

    paused = tracker.pause("game_not_foreground")
    assert paused["slot_count"] == 4 and not paused["active"]
    assert paused["source"]["slot_panels"] == active["source"]["slot_panels"]

    button = pick_slot_interaction_boxes(frame.size, observed_panels=panels)[3][1]
    x1, y1, x2, y2 = apply_transform(button, frame.size, LayoutTransform())
    observer.update_context(window_hwnd=4, game_instance_id="game", selection_epoch=1, eligible=True)
    mouse.update(down=True, cursor=(origin[0] + (x1 + x2) // 2, origin[1] + (y1 + y2) // 2))
    observer.poll_once()
    mouse.update(down=False, cursor=(500, 240))
    observer.poll_once()
    _, reroll = tick(3)
    assert reroll["source"]["transition_kind"] == "reroll"
    assert reroll["source"]["transition_slot"] == 3
    assert reroll["source"]["ready_slots"] == 3 and not reroll["source"]["content_ready"]
    assert [slot["slot_generation"] for slot in reroll["slots"]] == [1, 1, 1, 2]
    assert reroll["slots"][3]["state"] == "detecting"
    assert contexts[-1]["slot_generations"] == [1, 1, 1, 2]
    assert feedback[-1]["slots"][3]["state"] == "detecting"

    irregular = _frame((84, 250, 430, 722))
    empty = Image.new("RGB", frame.size, (12, 12, 12))
    _, lost = tick(4, empty)
    assert lost["slot_count"] == 4 and not lost["active"]
    assert lost["source"]["transient_pause"]
    _, unsafe = tick(5, irregular)
    assert not unsafe["active"]
    assert unsafe["source"]["reason"] == "selection_layout_unverified"


def test_four_slot_ipc_rejects_unknown_geometry_and_preserves_legacy(tmp_path):
    path = tmp_path / "event.json"
    legacy = build_overlay_event([{"name": "three"}])
    legacy.pop("slot_count")
    legacy["schema_version"] = 2
    write_overlay_event(legacy, path)
    assert read_overlay_event(path)["visible"] and read_overlay_event(path)["slot_count"] == 3
    invalid = build_overlay_event([{"name": "only"}], slot_count=4)
    write_overlay_event(invalid, path)
    snapshot = read_overlay_event(path)
    assert not snapshot["visible"] and snapshot["error"] == "selection_layout_unverified"
    assert snapshot["slot_count"] == 4


def test_incomplete_nonlegacy_rows_remain_unverified():
    for visible_cards in ((145, 335, 525), (335, 525, 715)):
        scene = detect_selection_scene(_frame(visible_cards), layout_id="legacy")
        assert not scene.present
        assert scene.reason == "selection_layout_unverified"


def test_selection_kind_survives_reroll_and_completion():
    tracker = SelectionTracker(scene_enter_frames=1)
    event = sidecar.detect_overlay_choices(_frame(), [])
    event["source"]["selection_kind"] = "bonus_augment"
    first = tracker.update(event)
    assert first["source"]["selection_kind"] == "bonus_augment"
    event["source"].update(selection_kind="unknown", selection_click=True, transition_kind="reroll", transition_slot=3)
    rerolled = tracker.update(event)
    assert rerolled["source"]["selection_kind"] == "bonus_augment"
    completed = tracker.complete("selection_completed")
    assert completed["source"]["selection_kind"] == "bonus_augment"
    assert completed["source"]["selection_confirmed"]
    assert completed["slot_count"] == 4


def test_ocr_fourth_slot_fifo_and_late_generation_rejection():
    entered, release = Event(), Event()
    batches = []

    def recognize(images):
        batches.append([image.getpixel((0, 0))[0] for image in images])
        if len(batches) == 1:
            entered.set()
            assert release.wait(2)
        return [("双刀流", .99)] * len(images)

    runtime = OcrShadowRuntime(
        [SimpleNamespace(augment_id="1225", name="双刀流")], mode="admit",
        recognizer_factory=lambda _: SimpleNamespace(recognize=recognize),
    )
    try:
        now = time.time()
        context = {"session_id": "game", "selection_epoch": 7, "slot_generations": (1, 1, 1, 1)}
        runtime.set_production_context(**context, captured_frame_id=1, captured_at=now)
        images = [Image.new("RGB", (42, 12), (value, value, value)) for value in (20, 40, 60, 80)]
        runtime.observe(images, [{"evidence_fingerprint": f"fingerprint-{index}"} for index in range(4)])
        assert entered.wait(2)
        runtime.set_production_context(**context, captured_frame_id=2, captured_at=now + .01)
        runtime.observe(images, [{"evidence_fingerprint": f"repeated-{index}"} for index in range(4)])
        release.set()
        assert runtime.wait_until_idle(2)
        assert batches[0] == [20, 40, 60]
        assert batches[1][0] == 80
        current = {**context, "slot_generations": (1, 1, 1, 2)}
        delivered = runtime.drain_completed_evidence(**current, observed_at=time.time(), scene_open=True)
        assert [item["evidence"]["slot_index"] for item in delivered] == [0, 1, 2]
        assert runtime.status()["completed_rejected_context"] >= 1
    finally:
        release.set()
        runtime.close()
