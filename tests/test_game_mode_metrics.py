from __future__ import annotations

from ariadne.metrics import metrics


def test_game_mode_metric_helpers() -> None:
    metrics.set_game_mode_state("", "", True)
    metrics.record_game_mode_transition("", "", "")
    metrics.set_game_mode_managed_replicas("openclaw", "ollama", 0)
    metrics.set_game_mode_managed_replicas("openclaw", "ollama", None)
    metrics.record_game_stream_firewall_unlock("")
    metrics.set_game_stream_firewall_active_unlocks(1)
    metrics.set_game_stream_firewall_active_unlocks(None)
    metrics.record_game_stream_pairing_attempt("")
