"""Overlay Host 的阶段统计编排。

本模块集中持有 selection completion、Stage pin、单英雄 LRU 与 packaged scoped
自检；它不创建窗口、不读取事件文件，也不改变 Vision revision。Host 主循环只传入
已读取的 event/context/snapshot view，避免把阶段生命周期继续堆进 GUI 入口。
"""

from __future__ import annotations

from collections.abc import Mapping
import math
from typing import Any

from hextech.contracts import GameSessionState
from hextech.interfaces.overlay.generation_pin import selection_key
from hextech.interfaces.overlay.stats_pin import PinnedStatsScope, SelectionStatsPin, StageConfirmation
from hextech.modules.data.ports import SnapshotViewPort
from hextech.modules.data.scoped_stats import ScopedStatsCache
from hextech.modules.game_context import SelectionCompletionTracker
from hextech.modules.game_context.stage_context import coerce_player_level, stage_from_level
from hextech.modules.recommendation import apply_scoped_stage_stats


OPENING_SELECTION_LATEST_GAME_SECONDS = 15.0
LIVE_BOUNDARY_MAX_AGE_SECONDS = 3.0


def preserve_selection_pins_while_hidden(snapshot: Mapping[str, Any]) -> bool:
    source = snapshot.get("source") if isinstance(snapshot.get("source"), Mapping) else {}
    return selection_key(snapshot) is not None and source.get("selection_window_active") is True


class OverlayStageRuntime:
    """跨 Host tick 保存 completion tracker 和当前 epoch 的统计固定范围。"""

    def __init__(self, *, wait_seconds: float = 2.0, cache: ScopedStatsCache | None = None) -> None:
        self.pin = SelectionStatsPin(wait_seconds=wait_seconds, cache=cache)
        self.completion_tracker = SelectionCompletionTracker()
        self._game_id = ""
        self._round_key = None
        self._round_kind = "unknown"
        self._round_stage = None
        self._round_observed_stage: int | None = None
        self._claimed_stages: set[int] = set()
        self._skipped_stages: set[int] = set()
        self._idle_level: tuple[tuple[object, object], int, float] | None = None
        self._opening_identity: tuple[object, object] | None = None

    def classify(
        self,
        event: Mapping[str, Any],
        confirmed_context: Mapping[str, Any],
        *,
        confirmation: StageConfirmation | None = None,
    ) -> Mapping[str, Any]:
        """保留同局已经证明的阶段，只有独立的选卡边界和等级样本才认领未知窗口。"""
        source = event.get("source")
        if not isinstance(source, Mapping) or event.get("ok") is False:
            return event
        game = str(source.get("game_instance_id") or "")
        epoch = selection_key(event)
        if not game:
            return event
        if game != self._game_id:
            self._game_id = game
            self._round_key = None
            self._round_observed_stage = None
            self._claimed_stages.clear()
            self._skipped_stages.clear()
            self._idle_level = None
            self._opening_identity = None
        live_level = None
        if (
            confirmed_context.get("source") == "live-client-data"
            and confirmed_context.get("ok") and not confirmed_context.get("source_conflict")
            and confirmed_context.get("game_instance_id") == game
            and source.get("window_hwnd") and confirmed_context.get("window_hwnd") == source["window_hwnd"]
        ):
            live_level = coerce_player_level(confirmed_context.get("player_level"))
        try:
            game_time = float(confirmed_context["game_time_seconds"])
        except (KeyError, TypeError, ValueError):
            game_time = math.inf
        opening_sample = (live_level is not None and live_level <= 3 and math.isfinite(game_time)
                          and game_time <= OPENING_SELECTION_LATEST_GAME_SECONDS)
        window_identity = source.get("window_hwnd"), source.get("sidecar_instance_id")
        if not source.get("selection_window_active") and not event.get("active") and live_level is not None:
            try:
                sampled_at = float(confirmed_context.get("sample_completed_at") or 0)
            except (TypeError, ValueError):
                sampled_at = 0.0
            if math.isfinite(sampled_at) and sampled_at > 0:
                self._idle_level = (window_identity, live_level, sampled_at)
            if source.get("selection_epoch") == 0 and opening_sample:
                self._opening_identity = window_identity
        if epoch is None or event.get("selection_type") != "hextech":
            return event
        key = game, source.get("window_hwnd"), source.get("sidecar_instance_id"), epoch
        if key != self._round_key:
            if self._round_kind == "unknown" and self._round_observed_stage is not None:
                self._skipped_stages.add(self._round_observed_stage)
            self._round_key, self._round_kind, self._round_stage = key, "unknown", None
            self._round_observed_stage = None
        reported = source.get("selection_kind")
        if reported is None:  # Older events already use the ordinary selection_type contract.
            return event
        if reported in ("bonus_augment", "ability_upgrade", "body_shard"):
            self._round_kind, self._round_stage = reported, None
        elif self._round_kind == "unknown":
            if reported == "regular_augment":
                self._round_kind = reported
            elif (reported == "unknown" and event.get("active") and isinstance(confirmation, StageConfirmation)
                  and confirmation.selection_key == epoch and confirmation.game_instance_id == game
                  and confirmation.window_hwnd == source.get("window_hwnd")
                  and confirmation.sidecar_instance_id == str(source.get("sidecar_instance_id") or "")
                  and confirmation.stage_context.champion_id == str(confirmed_context.get("champion_id") or "")
                  and confirmation.details.get("publisher_instance_id") == confirmed_context.get("publisher_instance_id")):
                stage = confirmation.stage_context.stage
                threshold = (3, 7, 11, 15)[stage - 1] if stage in (1, 2, 3, 4) else None
                trigger_sampled = threshold is not None and threshold in (
                    confirmation.stage_context.player_level, confirmation.details.get("previous_player_level"),
                )
                idle = self._idle_level
                crossed_level = bool(
                    idle and threshold is not None and idle[0] == window_identity and idle[1] == threshold - 1
                    and 0 <= confirmation.boundary_at - idle[2] <= LIVE_BOUNDARY_MAX_AGE_SECONDS
                )
                if (trigger_sampled and stage is not None and stage == stage_from_level(live_level)
                    and stage > max(self._claimed_stages, default=0) and stage not in self._skipped_stages and (
                        (stage == 1 and epoch[1] == 1 and (self._opening_identity == window_identity or opening_sample))
                        or crossed_level
                    )):
                    self._round_observed_stage = stage
                    if any(slot.get("state") == "ready" and str(slot.get("augment_id") or "").isdecimal()
                           for slot in event.get("slots") or [] if isinstance(slot, Mapping)):
                        self._round_kind, self._round_stage = "regular_augment", stage
                        self._claimed_stages.add(stage)
        if reported == self._round_kind:
            return event
        return {**event, "source": {**source, "selection_kind": self._round_kind,
                                     "classified_stage": self._round_stage}}

    def observe(self, event: Mapping[str, Any], *, game_instance_id: str = "") -> dict[str, Any]:
        self.completion_tracker.observe(event, game_instance_id=game_instance_id)
        return self.completion_tracker.status()

    def reset_scope(self) -> None:
        self.pin.reset()

    def resolve(
        self,
        event: Mapping[str, Any],
        context: Mapping[str, Any],
        snapshot_view: SnapshotViewPort | None,
    ) -> PinnedStatsScope:
        return self.pin.resolve(
            event,
            context,
            snapshot_view,
            completed_selection_count=self.completion_tracker.resolved_completed_count,
        )

    @staticmethod
    def project(
        state: GameSessionState,
        scope: PinnedStatsScope,
        snapshot_view: SnapshotViewPort | None,
    ) -> GameSessionState:
        return apply_scoped_stage_stats(
            state,
            stage_context=scope.stage_context,
            scoped_view=scope.scoped_view,
            scope_status=scope.status,
            scope_reason=scope.reason,
            snapshot_status=snapshot_view.status() if snapshot_view is not None else {},
        )


def verify_packaged_scoped_stats(source: Any) -> dict[str, Any]:
    """从已安装 cohort 懒加载一个有效英雄，证明包内 source run 可达。"""

    result_status: dict[str, Any] = {"available": False, "reason": "snapshot_unavailable"}
    try:
        snapshot_view = source.open_view()
        champions = snapshot_view.get_champions() if snapshot_view is not None else []
        cache = ScopedStatsCache()
        if snapshot_view is not None:
            for champion in champions[:8]:
                champion_id = str(champion.get("id") or "")
                if not champion_id:
                    continue
                loaded = cache.load(snapshot_view, champion_id)
                result_status = {
                    "available": loaded.available,
                    "reason": loaded.reason,
                    "generation_id": loaded.generation_id,
                    "run_id": loaded.run_id,
                    "champion_id": champion_id,
                }
                if loaded.available:
                    break
    except Exception as exc:
        result_status = {"available": False, "reason": type(exc).__name__}
    return result_status


__all__ = [
    "OverlayStageRuntime",
    "preserve_selection_pins_while_hidden",
    "verify_packaged_scoped_stats",
]
