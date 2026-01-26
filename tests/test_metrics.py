from __future__ import annotations

from datetime import datetime, timezone

from ariadne.metrics.metrics import set_access_request_counts, set_cluster_state_metrics


def test_set_access_request_counts() -> None:
    set_access_request_counts({"pending": 2, "approved": 1})


def test_set_cluster_state_metrics() -> None:
    set_cluster_state_metrics(datetime.now(timezone.utc), 4, 3, 12.0, 1)
