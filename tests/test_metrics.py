from __future__ import annotations

from ariadne.metrics.metrics import set_access_request_counts


def test_set_access_request_counts() -> None:
    set_access_request_counts({"pending": 2, "approved": 1})
