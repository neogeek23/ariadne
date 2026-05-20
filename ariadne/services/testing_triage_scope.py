from __future__ import annotations

from typing import Any


IN_SCOPE_TEST_SUITES = frozenset(
    {
        "ananke",
        "ariadne",
        "atlasbot",
        "bstein_home",
        "data_prepper",
        "metis",
        "pegasus",
        "soteria",
        "titan_iac",
    }
)
_TEST_SUITE_ALIASES = {
    "bstein-dev-home": "bstein_home",
    "data-prepper": "data_prepper",
    "titan-iac": "titan_iac",
}


def metric_suite_names(quality: dict[str, Any]) -> set[str]:
    """Return canonical in-scope suite names found in quality metrics."""

    suites: set[str] = set()
    for bucket in quality.values():
        if not isinstance(bucket, dict):
            continue
        for item in bucket.get("items") or []:
            labels = item.get("labels") if isinstance(item, dict) else {}
            suite = labels.get("suite") if isinstance(labels, dict) else None
            if isinstance(suite, str) and suite:
                canonical = canonical_suite_name(suite)
                if canonical in IN_SCOPE_TEST_SUITES:
                    suites.add(canonical)
    return suites


def jenkins_suites(jenkins: dict[str, Any]) -> set[str]:
    """Return canonical in-scope suite names found in Jenkins failures."""

    suites: set[str] = set()
    for item in jenkins.get("failed_builds") or []:
        if not isinstance(item, dict):
            continue
        canonical = canonical_suite_name(item.get("job"))
        if canonical in IN_SCOPE_TEST_SUITES:
            suites.add(canonical)
    return suites


def quality_items_in_scope(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter quality metric items to suites that should affect triage."""

    return [item for item in items if _quality_item_in_scope(item)]


def suite_in_scope(value: Any) -> bool:
    """Return whether a raw suite-like value belongs in quality triage."""

    return canonical_suite_name(value) in IN_SCOPE_TEST_SUITES


def canonical_suite_name(value: Any) -> str:
    """Normalize suite/job labels so dashboards and triage agree."""

    name = str(value or "").strip().lower()
    if "/" in name:
        name = name.rsplit("/", 1)[-1]
    return _TEST_SUITE_ALIASES.get(name, name.replace("-", "_"))


def _quality_item_in_scope(item: dict[str, Any]) -> bool:
    labels = item.get("labels") if isinstance(item, dict) else {}
    if not isinstance(labels, dict):
        return True
    raw_suite = labels.get("suite") or labels.get("exported_job") or labels.get("job")
    return suite_in_scope(raw_suite) if raw_suite else True
