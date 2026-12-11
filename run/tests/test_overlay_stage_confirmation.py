"""Real failure shape: pre-selection level 10 must not pin stage 2 at level 11."""
from types import SimpleNamespace

import pytest

from hextech.interfaces.overlay.stats_pin import SelectionStatsPin
from hextech.infrastructure.vision.selection_capture_cache import classify_selection_evidence


def event(epoch=1):
    return {"source": {"session_id": "sidecar", "game_instance_id": "game", "window_hwnd": 42,
                       "selection_epoch": epoch, "selection_window_active": True}}


def context(level=11, seq=1, start=101., publisher="broker"):
    return {"ok": True, "champion_id": "233", "game_instance_id": "game", "window_hwnd": 42,
            "source": "live-client-data", "player_level": level, "publisher_instance_id": publisher,
            "publication_seq": seq, "sample_started_at": start, "sample_completed_at": start + .01,
            "published_at": start + .02, "generated_at": start + .02}


def pin(clock):
    return SelectionStatsPin(now=lambda: clock[0], wall_now=lambda: clock[0],
        cache=SimpleNamespace(load=lambda *args: SimpleNamespace(available=True, view=None, run_id="unit", reason="")))


VIEW = SimpleNamespace(status=lambda: {"generation_id": "generation"})


@pytest.mark.parametrize("old,new,stage", [(10, 11, 3), (6, 7, 2), (14, 15, 4)])
def test_old_level_and_duplicate_publication_cannot_confirm(old, new, stage):
    clock = [100.]
    scope = pin(clock)
    def resolve(c):
        return scope.resolve(event(), c, VIEW, completed_selection_count=None)
    assert resolve(context(old, start=99.)).status == "preparing"
    clock[0] = 101.1
    assert resolve(context(new)).status == "preparing"
    assert resolve(context(new)).status == "preparing"
    clock[0] = 101.4
    result = resolve(context(new, seq=2, start=101.3))
    assert result.stage == stage and result.frozen
    assert resolve(context(18, seq=3, start=101.35)).stage == stage


def test_timeout_does_not_freeze_old_stage_or_all_stats():
    clock = [100.]
    scope = pin(clock)
    assert scope.resolve(event(), context(10, start=99.), VIEW, completed_selection_count=None).status == "preparing"
    clock[0] = 102.1
    result = scope.resolve(event(), context(10, start=99.), VIEW, completed_selection_count=None)
    assert result.status == "unavailable"
    assert result.reason == "stage_unconfirmed" and result.stage is None and result.scoped_view is None


@pytest.mark.parametrize("kind,count", [("bonus_augment", 1), ("unknown", 1), (None, 4)])
def test_nonstandard_round_releases_existing_stage_scope_and_ignores_level(kind, count):
    clock = [100.]
    scope = pin(clock)
    selection = event()
    assert scope.resolve(selection, context(None), VIEW, completed_selection_count=3).stage == 4
    if kind is not None:
        selection["source"]["selection_kind"] = kind
    scope.cache.load = lambda *_args: pytest.fail("nonstandard selection must not load Stage or all data")
    assert scope.observe(selection, context(18), completed_selection_count=count) is None
    result = scope.resolve(selection, context(18), VIEW, completed_selection_count=count)
    assert result.reason == "nonstandard_selection" and result.frozen
    assert result.stage is None and result.scoped_view is None and result.aramkit_run_id == ""


def test_production_ready_slot_can_consume_timely_preclassification_samples_after_deadline(tmp_path, monkeypatch):
    from hextech.infrastructure.vision.matcher import candidate_from_ocr_evidence
    from hextech.interfaces.overlay import host_data_preparation
    from hextech.interfaces.overlay.host_stage_stats import OverlayStageRuntime
    from hextech.modules.vision.events import build_overlay_event, read_overlay_event, write_overlay_event

    clock = [100.]
    def monotonic():
        return clock[0]

    monkeypatch.setattr(host_data_preparation, "time", SimpleNamespace(time=monotonic, monotonic=monotonic))
    preparation = host_data_preparation.OverlayDataPreparation(SimpleNamespace())
    preparation._unclassified_input_scope = pin(clock)
    runtime = OverlayStageRuntime()
    opening = {"source": {**event(0)["source"], "selection_window_active": False, "sidecar_instance_id": "sidecar-A"}}
    runtime.classify(opening, {**context(10, start=99.5), "game_time_seconds": 300})
    selection = build_overlay_event([], source_tag="vision-sidecar", selection_type="hextech", active=True)
    selection["source"].update(event()["source"], selection_kind="unknown", scene_state="active",
                               sidecar_instance_id="sidecar-A")
    preparation.observe_input(selection)

    clock[0] = 100.4
    assert preparation.observe_unclassified_stage(selection, context(11, seq=1, start=100.3)) is None
    clock[0] = 100.8
    sampled = context(11, seq=2, start=100.7)
    receipt = preparation.observe_unclassified_stage(selection, sampled)
    assert receipt is not None and receipt.stage_context.stage == 3
    assert runtime.classify(selection, sampled, confirmation=receipt)["source"]["selection_kind"] == "unknown"

    recognized = candidate_from_ocr_evidence(0, {
        "state": "admitted", "canonical_id": "3060", "name": "匹配卡面", "confidence": .99, "match_rule": "exact",
    })
    assert recognized is not None
    selection["slots"][0] = recognized.ready_slot()
    path = tmp_path / "vision-event.json"
    write_overlay_event(selection, path)
    public = read_overlay_event(path)
    assert public["slots"][0]["augment_id"] == "3060"
    assert public["slots"][0]["canonical_id"] == ""
    clock[0] = 102.2
    latest = context(12, seq=3, start=102.15)
    available_receipt = preparation.observe_unclassified_stage(public, latest)
    resolved = runtime.classify(public, latest, confirmation=available_receipt)
    assert resolved["source"]["classified_stage"] == 3
    scope = pin(clock).resolve(resolved, latest, VIEW, completed_selection_count=2,
                               confirmation_started_at=100., input_confirmation=available_receipt)
    assert scope.status == "ready" and scope.stage == 3

    wrong_range = context(15, seq=4, start=102.15)
    assert OverlayStageRuntime().classify(public, wrong_range, confirmation=available_receipt)["source"]["selection_kind"] == "unknown"
    mismatched = {**resolved, "source": {**resolved["source"], "classified_stage": 4}}
    wrong_scope = pin(clock).resolve(mismatched, wrong_range, VIEW, completed_selection_count=2,
                                     confirmation_started_at=100., input_confirmation=available_receipt)
    assert wrong_scope.stage is None and wrong_scope.reason == "stage_unconfirmed"


def test_publisher_restart_and_stage_change_restart_confirmation():
    clock = [100.]
    scope = pin(clock)
    scope.resolve(event(), context(start=99.), VIEW, completed_selection_count=None)
    for c, t in [(context(10, 1, 100.1), 100.2), (context(11, 2, 100.3), 100.4),
                 (context(11, 1, 100.5, "new"), 100.6)]:
        clock[0] = t
        assert scope.resolve(event(), c, VIEW, completed_selection_count=None).status == "preparing"
    clock[0] = 100.9
    assert scope.resolve(event(), context(11, 2, 100.8, "new"), VIEW, completed_selection_count=None).stage == 3


def test_partial_ready_starvation_is_anomaly():
    frame = {"final_classification": {"scene_state": "active", "slots": [
        {"state": "ready"}, {"state": "ready"}, {"state": "detecting", "temporal_state": "evidence_starved"}]}}
    assert classify_selection_evidence([frame], {}) == "anomaly"


def test_never_fully_ready_slow_epoch_is_anomaly():
    frame = {"final_classification": {"scene_state": "active", "unconfirmed_elapsed_ms": 1500,
        "slots": [{"state": "ready"}, {"state": "detecting"}]}}
    assert classify_selection_evidence([frame], {}) == "anomaly"


@pytest.mark.parametrize("change", [{"game_instance_id": "other"}, {"window_hwnd": 43},
    {"source_conflict": True}, {"ok": False}, {"sample_started_at": 0},
    {"sample_completed_at": float("nan")}, {"published_at": 10000}])
def test_invalid_observations_cannot_confirm(change):
    clock = [100.]
    scope = pin(clock)
    scope.resolve(event(), {}, VIEW, completed_selection_count=None)
    clock[0] = 101.1
    assert scope.resolve(event(), {**context(), **change}, VIEW, completed_selection_count=None).status == "preparing"
    clock[0] = 101.4
    assert scope.resolve(event(), context(seq=2, start=101.3), VIEW, completed_selection_count=None).status == "preparing"


def test_bounded_sampling_and_no_retrigger_on_heartbeat_or_old_epoch():
    from hextech.interfaces.overlay.context_poll_schedule import SelectionContextCadence
    cadence = SelectionContextCadence(1.5)
    key = ("game", "sidecar", 5)
    assert cadence.due(10, key)
    cadence.completed(10)
    assert not cadence.due(10.1, key)
    assert cadence.due(10.25, key)
    cadence.completed(12.1)
    assert cadence.fast_until == 12
    assert not cadence.due(12.2, key)
    assert not cadence.due(12.2, ("game", "sidecar", 4))
    assert cadence.due(12.2, ("game", "sidecar", 6))


def test_new_sidecar_restarts_sampling_after_same_game_epoch_rolls_back():
    from hextech.interfaces.overlay.context_poll_schedule import SelectionContextCadence
    cadence = SelectionContextCadence(1.5)
    assert cadence.due(100, ("game", "session", 11, "vision-a"))
    cadence.completed(102.1)
    assert not cadence.due(102.2, ("game", "session", 4, "vision-a"))
    assert cadence.due(102.2, ("game", "session", 4, "vision-b"))
    cadence.completed(102.2)
    assert not cadence.due(102.3, ("game", "session", 3, "vision-b"))


def test_fresh_selection_key_includes_sidecar_identity_and_reads_old_events():
    from hextech.interfaces.overlay.context_poll_schedule import fresh_selection_key
    payload = event(4)
    payload.update(generated_at=100, selection_type="hextech")
    payload["source"]["sidecar_instance_id"] = "vision-b"
    ctx = context()
    assert fresh_selection_key(payload, ctx, 100.1) == ("game", "sidecar", 4, "vision-b")
    del payload["source"]["sidecar_instance_id"]
    assert fresh_selection_key(payload, ctx, 100.1) == ("game", "sidecar", 4, "")


def test_timely_input_confirmation_survives_slow_snapshot_without_loading_on_input():
    clock = [100.25]
    scope = pin(clock)
    scope.cache.load = lambda *_a: pytest.fail("input observation must not load scoped stats")
    assert scope.observe(event(), context(start=100.2), completed_selection_count=None,
                         confirmation_started_at=100) is None
    clock[0] = 100.65
    receipt = scope.observe(event(), context(seq=2, start=100.6), completed_selection_count=None,
                            confirmation_started_at=100)
    assert receipt is not None and receipt.confirmed_at == 100.65
    # 模拟 snapshot 读完才进行绑定；数字在这之前没有数据来源。
    clock[0] = 103
    scope.cache.load = lambda *_a: SimpleNamespace(available=True, view=None, run_id="verified-unit", reason="")
    loaded = scope.resolve(event(), context(seq=2, start=100.6), VIEW,
        completed_selection_count=None, confirmation_started_at=100, input_confirmation=receipt)
    assert loaded.status == "ready" and loaded.stage == 3
    assert loaded.confirmation["publication_seq"] == 2


@pytest.mark.parametrize("change,arrival", [
    ({"publication_seq": 1}, 100.65), ({"sample_started_at": 99}, 100.65),
    ({"game_instance_id": "other"}, 100.65), ({"window_hwnd": 43}, 100.65),
    ({"champion_id": "1"}, 100.65), ({"publisher_instance_id": "new"}, 100.65),
    ({"player_level": 7}, 100.65), ({"source_conflict": True}, 100.65),
    ({}, 102.01),
])
def test_input_confirmation_rejects_duplicate_late_or_different_bindings(change, arrival):
    clock = [100.25]
    scope = pin(clock)
    scope.observe(event(), context(start=100.2), completed_selection_count=None, confirmation_started_at=100)
    clock[0] = arrival
    assert scope.observe(event(), {**context(seq=2, start=100.6), **change},
        completed_selection_count=None, confirmation_started_at=100) is None


@pytest.mark.parametrize("event_change,context_change", [
    ({"selection_epoch": 2}, {}), ({"game_instance_id": "other"}, {}),
    ({"window_hwnd": 43}, {}), ({"sidecar_instance_id": "new"}, {}),
    ({}, {"champion_id": "1"}), ({}, {"game_instance_id": "other"}),
])
def test_input_confirmation_cannot_be_reused_for_other_selection(event_change, context_change):
    clock = [100.25]
    observer = pin(clock)
    observer.observe(event(), context(start=100.2), completed_selection_count=None, confirmation_started_at=100)
    clock[0] = 100.65
    receipt = observer.observe(event(), context(seq=2, start=100.6), completed_selection_count=None,
                               confirmation_started_at=100)
    clock[0] = 103
    other = event()
    other["source"].update(event_change)
    result = pin(clock).resolve(other, {**context(seq=2, start=100.6), **context_change}, VIEW,
        completed_selection_count=None, confirmation_started_at=100, input_confirmation=receipt)
    assert result.status == "unavailable" and result.reason == "stage_unconfirmed"


def test_confirmation_timeout_clears_all_percentages():
    from test_overlay_stage_projection import _state, _view, _record, _context
    from hextech.modules.recommendation.stage_projection import apply_scoped_stage_stats
    from hextech.interfaces.overlay.renderer import build_render_model_from_session
    state = apply_scoped_stage_stats(_state(), stage_context=_context(None),
        scoped_view=_view(stage_record=None, all_record=_record(2000)),
        scope_status="unavailable", scope_reason="stage_unconfirmed")
    row = build_render_model_from_session(state)["stats"][0]
    assert row["stats_text"] == "阶段未确认"
    assert state.recommendation.augment_slots[0]["stats"] == {}


def test_statistics_report_freezes_actual_draw_not_latest_context():
    from hextech.interfaces.overlay.draw_evidence import freeze_draw_statistics
    from test_overlay_stage_projection import _state
    model = {"stats": [{"stats_text": "胜率 53.5% · 出场 2.1%", "status_code": "READY"}]}
    row = {"canonical_id": "test", "stats": {"win_rate": .5349, "pick_rate": .0207, "sample_count": 9206},
           "requested_stage": 3, "source_run_id": "unit", "stats_generation_id": "generation"}
    state = _state()
    from dataclasses import replace
    state = replace(state, recommendation=replace(state.recommendation, augment_slots=(row,)))
    prepared = SimpleNamespace(state=state, model=model, scope={"stage": 3}, context={"publication_seq": 5},
                               event=event(5), input_timing={})
    evidence = freeze_draw_statistics(prepared, model)
    assert evidence["rows"][0]["win_rate"] == .5349
    assert evidence["context"]["publication_seq"] == 5
    other = freeze_draw_statistics(prepared, {"stats": [{"stats_text": "旧画面"}]})
    assert not other["rows"][0]["prepared_binding_valid"]
    assert other["rows"][0]["win_rate"] is None


def test_broker_sample_clocks_are_not_publication_clock(tmp_path):
    from hextech.interfaces.overlay.context_broker import OverlayContextBroker
    from hextech.modules.vision.window import WindowProbeResult
    clock = [100.]
    def lcu(**kwargs):
        clock[0] = 100.1
        return None, "unavailable"
    def live():
        clock[0] = 100.3
        return {"champion_id": "233", "player_level": 11, "source": "live-client-data", "game_time_seconds": 3}, ""
    broker = OverlayContextBroker(context_path=tmp_path / "context.json", now=lambda: clock[0],
        window_probe=lambda: WindowProbeResult(status="found", hwnd=42, game_instance_id="game", process_started_at=90),
        lcu_reader=lcu, live_reader=live)
    assert broker.poll_once()
    assert broker.last_publication["sample_started_at"] == 100.1
    assert broker.last_publication["sample_completed_at"] == 100.3
    assert broker.last_publication["published_at"] == 100.3
    broker.live_reader = lambda: (None, "unavailable")
    broker.poll_once()
    assert "sample_started_at" not in broker.last_publication


def test_mouse_diagnostic_counts_why_edges_were_not_queued():
    from hextech.infrastructure.vision.mouse_transition import MouseTransitionObserver
    down = [True]
    observer = MouseTransitionObserver(button_probe=lambda: down[0], cursor_probe=lambda: None)
    observer.poll_once()
    observer.update_context(window_hwnd=42, game_instance_id="game", selection_epoch=1, eligible=True)
    down[0] = False
    observer.poll_once()
    down[0] = True
    observer.poll_once()
    status = observer.status()
    assert status["edge_count"] == 2 and status["enqueued_count"] == 0
    assert status["drop_reasons"]["ineligible"] == 1
    assert status["drop_reasons"]["missing_cursor"] == 1


@pytest.mark.parametrize("stage,win,pick,samples,text", [
    (2, .5023, .0152, 7274, "胜率 50.2% · 出场 1.5%"),
    (3, .5349, .0207, 9206, "胜率 53.5% · 出场 2.1%"),
])
def test_champion_233_real_unit_percentages_reach_draw_evidence(stage, win, pick, samples, text):
    # Exact numeric rows from unit-a74b48fa7fd771e4661a16a98406fd654f524d51,
    # scoped_stats/champions/233.json, canonical 1322. No reconstructed image/truth.
    from dataclasses import replace
    from types import MappingProxyType
    from test_overlay_stage_projection import _state
    from hextech.modules.data.scoped_stats import ScopedStatsView
    from hextech.modules.game_context.stage_context import StageContextV1
    from hextech.modules.recommendation.stage_projection import apply_scoped_stage_stats
    from hextech.interfaces.overlay.renderer import build_render_model_from_session
    from hextech.interfaces.overlay.draw_evidence import freeze_draw_statistics
    state = _state()
    row = {**state.recommendation.augment_slots[0], "canonical_id": "1322", "canonical_augment_id": "1322"}
    state = replace(state, recommendation=replace(state.recommendation, augment_slots=(row,)))
    view = ScopedStatsView(generation_id="generation", run_id="unit-a74b48fa7fd771e4661a16a98406fd654f524d51",
        champion_id="233", version="16.19", data_path="data/16.19-20260927-05de64d31ef1",
        all_stats=MappingProxyType({}), stage_stats=MappingProxyType({stage: MappingProxyType({"1322": {
            "id": "1322", "sample_count": samples, "win_rate": win, "pick_rate": pick}})}))
    state = apply_scoped_stage_stats(state, stage_context=StageContextV1(champion_id="233", stage=stage, status="ready"),
                                    scoped_view=view, scope_status="ready", scope_reason="")
    model = build_render_model_from_session(state)
    assert model["stats"][0]["stats_text"] == text
    prepared = SimpleNamespace(state=state, model=model, scope={"stage": stage}, event=event())
    evidence = freeze_draw_statistics(prepared, model)["rows"][0]
    assert (evidence["canonical_id"], evidence["win_rate"], evidence["pick_rate"], evidence["sample_count"]) == (
        "1322", win, pick, samples)
