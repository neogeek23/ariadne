#!/usr/bin/env python3
"""Publish Ariadne quality-gate test metrics to Pushgateway (Prometheus ingest)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import urllib.request
import xml.etree.ElementTree as ET

HTTP_BAD_REQUEST = 400
MIN_METRIC_FIELDS = 2
SOURCE_SCAN_ROOTS = ("ariadne", "scripts", "testing")
SOURCE_EXTENSIONS = {".py", ".sh"}
QUALITY_SUCCESS_STATES = {"ok", "pass", "passed", "success", "compliant"}
COVERAGE_GATE_TARGET_PERCENT = 95.0


def _escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _label_str(labels: dict[str, str]) -> str:
    parts = [f'{key}="{_escape_label(val)}"' for key, val in labels.items() if val]
    return "{" + ",".join(parts) + "}" if parts else ""


def _load_coverage(path: str) -> float:
    with open(path, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    summary = payload.get("summary") or {}
    percent = summary.get("percent_covered")
    if isinstance(percent, (int, float)):
        return float(percent)
    raise RuntimeError("coverage summary missing percent_covered")


def _load_junit(path: str) -> dict[str, int]:
    tree = ET.parse(path)
    root = tree.getroot()

    def _as_int(node: ET.Element, name: str) -> int:
        raw = node.attrib.get(name) or "0"
        try:
            return int(float(raw))
        except ValueError:
            return 0

    suites: list[ET.Element]
    if root.tag == "testsuite":
        suites = [root]
    elif root.tag == "testsuites":
        suites = list(root.findall("testsuite"))
    else:
        suites = []

    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for suite in suites:
        totals["tests"] += _as_int(suite, "tests")
        totals["failures"] += _as_int(suite, "failures")
        totals["errors"] += _as_int(suite, "errors")
        totals["skipped"] += _as_int(suite, "skipped")
    return totals


def _load_junit_cases(path: str) -> list[tuple[str, str]]:
    tree = ET.parse(path)
    root = tree.getroot()

    suites: list[ET.Element]
    if root.tag == "testsuite":
        suites = [root]
    elif root.tag == "testsuites":
        suites = list(root.findall("testsuite"))
    else:
        suites = []

    cases: list[tuple[str, str]] = []
    for suite in suites:
        for case in suite.findall("testcase"):
            name = (case.attrib.get("name") or "").strip()
            classname = (case.attrib.get("classname") or "").strip()
            if not name:
                continue
            test_id = f"{classname}::{name}" if classname else name
            status = "passed"
            if case.find("failure") is not None:
                status = "failed"
            elif case.find("error") is not None:
                status = "error"
            elif case.find("skipped") is not None:
                status = "skipped"
            cases.append((test_id, status))
    return cases


def _read_http(url: str) -> str:
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return ""


def _post_text(url: str, payload: str) -> None:
    req = urllib.request.Request(
        url,
        data=payload.encode("utf-8"),
        method="PUT",
        headers={"Content-Type": "text/plain"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        if resp.status >= HTTP_BAD_REQUEST:
            raise RuntimeError(f"metrics push failed status={resp.status}")


def _fetch_existing_counter(pushgateway_url: str, metric: str, labels: dict[str, str]) -> float:
    text = _read_http(f"{pushgateway_url.rstrip('/')}/metrics")
    if not text:
        return 0.0

    for line in text.splitlines():
        if not line.startswith(metric + "{"):
            continue
        if any(f'{k}="{v}"' not in line for k, v in labels.items()):
            continue
        parts = line.split()
        if len(parts) < MIN_METRIC_FIELDS:
            continue
        try:
            return float(parts[1])
        except ValueError:
            return 0.0
    return 0.0


def _iter_source_files(repo_root: Path):
    for rel_root in SOURCE_SCAN_ROOTS:
        base = repo_root / rel_root
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix not in SOURCE_EXTENSIONS:
                continue
            yield path


def _count_source_files(repo_root: Path) -> int:
    return sum(1 for _ in _iter_source_files(repo_root))


def _read_loc_waivers(repo_root: Path) -> set[str]:
    path = repo_root / "ci" / "loc_hygiene_waivers.tsv"
    if not path.exists():
        return set()
    waived: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        row = line.strip()
        if not row or row.startswith("#"):
            continue
        waived.add(row.split("\t", 1)[0].strip())
    return waived


def _count_source_files_over_limit(repo_root: Path, max_lines: int = 500) -> int:
    count = 0
    waived = _read_loc_waivers(repo_root)
    for path in _iter_source_files(repo_root):
        rel = path.relative_to(repo_root).as_posix()
        if rel in waived:
            continue
        lines = len(path.read_text(encoding="utf-8", errors="ignore").splitlines())
        if lines > max_lines:
            count += 1
    return count


def _load_gate_rc(path: Path) -> int | None:
    if not path.exists():
        return None
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _load_json(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def _sonarqube_check_status(build_dir: Path) -> str:
    report = _load_json(Path(os.getenv("QUALITY_GATE_SONARQUBE_REPORT", str(build_dir / "sonarqube-quality-gate.json"))))
    if not report:
        return "not_applicable"
    status_candidates = [
        report.get("status"),
        ((report.get("projectStatus") or {}).get("status") if isinstance(report.get("projectStatus"), dict) else None),
        ((report.get("qualityGate") or {}).get("status") if isinstance(report.get("qualityGate"), dict) else None),
    ]
    for value in status_candidates:
        if isinstance(value, str):
            return "ok" if value.strip().lower() in QUALITY_SUCCESS_STATES else "failed"
    return "failed"


def _supply_chain_check_status(build_dir: Path) -> str:
    report = _load_json(Path(os.getenv("QUALITY_GATE_IRONBANK_REPORT", str(build_dir / "ironbank-compliance.json"))))
    if not report:
        return "not_applicable"
    compliant = report.get("compliant")
    if isinstance(compliant, bool):
        return "ok" if compliant else "failed"
    status_candidates = [report.get("status"), report.get("result"), report.get("compliance")]
    for value in status_candidates:
        if isinstance(value, str):
            return "ok" if value.strip().lower() in QUALITY_SUCCESS_STATES else "failed"
    return "failed"


def _resolve_artifact_paths(repo_root: Path) -> tuple[Path, Path]:
    """Find coverage and JUnit artifacts even when a test runner uses fallback names."""

    coverage_path = Path(os.getenv("COVERAGE_JSON", "build/coverage.json"))
    junit_path = Path(os.getenv("JUNIT_XML", "build/junit.xml"))
    if not coverage_path.exists():
        for candidate in (
            repo_root / "build" / "coverage.json",
            repo_root / "build" / "coverage-summary.json",
            repo_root / "build" / "coverage" / "coverage-summary.json",
        ):
            if candidate.exists():
                coverage_path = candidate
                break
    if not junit_path.exists():
        junit_candidates = sorted((repo_root / "build").glob("junit*.xml"))
        if junit_candidates:
            junit_path = junit_candidates[0]
    return coverage_path, junit_path


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    build_dir = repo_root / "build"
    coverage_path, junit_path = _resolve_artifact_paths(repo_root)
    pushgateway_url = os.getenv(
        "PUSHGATEWAY_URL", "http://platform-quality-gateway.monitoring.svc.cluster.local:9091"
    ).strip()
    suite = os.getenv("SUITE_NAME", "ariadne")
    branch = os.getenv("BRANCH_NAME") or os.getenv("GIT_BRANCH") or "unknown"
    if branch.startswith("origin/"):
        branch = branch[len("origin/") :]
    build_number = os.getenv("BUILD_NUMBER", "")
    jenkins_job = os.getenv("JOB_NAME", "ariadne")
    commit = os.getenv("GIT_COMMIT", "")

    print(f"[metrics] coverage_path={coverage_path} exists={coverage_path.exists()}")
    print(f"[metrics] junit_path={junit_path} exists={junit_path.exists()}")

    coverage = 0.0
    if coverage_path.exists():
        coverage = _load_coverage(str(coverage_path))
    docs_gate_rc = _load_gate_rc(Path(os.getenv("QUALITY_GATE_DOCS_RC_PATH", str(build_dir / "docs-naming.rc"))))
    source_files_total = _count_source_files(repo_root)
    source_lines_over_500 = _count_source_files_over_limit(repo_root, max_lines=500)
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    test_cases: list[tuple[str, str]] = []
    if junit_path.exists():
        totals = _load_junit(str(junit_path))
        test_cases = _load_junit_cases(str(junit_path))
    passed = max(totals["tests"] - totals["failures"] - totals["errors"] - totals["skipped"], 0)

    outcome = "ok"
    if totals["tests"] <= 0 or totals["failures"] > 0 or totals["errors"] > 0:
        outcome = "failed"
    checks = {
        "tests": "ok" if outcome == "ok" else "failed",
        "coverage": "ok" if coverage >= COVERAGE_GATE_TARGET_PERCENT else "failed",
        "loc": "ok" if source_lines_over_500 == 0 else "failed",
        "docs_naming": "ok" if docs_gate_rc == 0 else "failed",
        "gate_glue": "ok",
        "sonarqube": _sonarqube_check_status(build_dir),
        "supply_chain": _supply_chain_check_status(build_dir),
    }

    job_name = "platform-quality-ci"
    ok_count = _fetch_existing_counter(
        pushgateway_url,
        "platform_quality_gate_runs_total",
        {"job": job_name, "suite": suite, "status": "ok"},
    )
    failed_count = _fetch_existing_counter(
        pushgateway_url,
        "platform_quality_gate_runs_total",
        {"job": job_name, "suite": suite, "status": "failed"},
    )
    if outcome == "ok":
        ok_count += 1
    else:
        failed_count += 1

    labels = {
        "suite": suite,
        "branch": branch,
        "build_number": build_number,
        "jenkins_job": jenkins_job,
        "commit": commit,
    }
    test_case_base_labels = {
        "suite": suite,
        "branch": branch,
        "build_number": build_number or "unknown",
        "jenkins_job": jenkins_job,
    }
    payload_lines = [
        "# TYPE platform_quality_gate_runs_total counter",
        f'platform_quality_gate_runs_total{{suite="{suite}",status="ok"}} {ok_count:.0f}',
        f'platform_quality_gate_runs_total{{suite="{suite}",status="failed"}} {failed_count:.0f}',
        "# TYPE ariadne_quality_gate_tests_total gauge",
        f'ariadne_quality_gate_tests_total{{suite="{suite}",result="passed"}} {passed}',
        f'ariadne_quality_gate_tests_total{{suite="{suite}",result="failed"}} {totals["failures"]}',
        f'ariadne_quality_gate_tests_total{{suite="{suite}",result="error"}} {totals["errors"]}',
        f'ariadne_quality_gate_tests_total{{suite="{suite}",result="skipped"}} {totals["skipped"]}',
        "# TYPE ariadne_quality_gate_coverage_percent gauge",
        f'ariadne_quality_gate_coverage_percent{{suite="{suite}"}} {coverage:.3f}',
        "# TYPE platform_quality_gate_workspace_line_coverage_percent gauge",
        f'platform_quality_gate_workspace_line_coverage_percent{{suite="{suite}"}} {coverage:.3f}',
        "# TYPE platform_quality_gate_source_files_total gauge",
        f'platform_quality_gate_source_files_total{{suite="{suite}"}} {source_files_total}',
        "# TYPE platform_quality_gate_source_lines_over_500_total gauge",
        f'platform_quality_gate_source_lines_over_500_total{{suite="{suite}"}} {source_lines_over_500}',
        "# TYPE platform_quality_gate_build_info gauge",
        f"platform_quality_gate_build_info{_label_str(labels)} 1",
        "# TYPE ariadne_quality_gate_checks_total gauge",
        "# TYPE platform_quality_gate_test_case_result gauge",
        "# TYPE ariadne_quality_gate_build_info gauge",
        f"ariadne_quality_gate_build_info{_label_str(labels)} 1",
    ]
    if test_cases:
        payload_lines.extend(
            f"platform_quality_gate_test_case_result{_label_str({**test_case_base_labels, 'test': test_name, 'status': test_status})} 1"
            for test_name, test_status in test_cases
        )
    else:
        payload_lines.append(
            f"platform_quality_gate_test_case_result{_label_str({**test_case_base_labels, 'test': '__no_test_cases__', 'status': 'skipped'})} 1"
        )
    payload_lines.extend(
        f'ariadne_quality_gate_checks_total{{suite="{suite}",check="{check_name}",result="{check_status}"}} 1'
        for check_name, check_status in checks.items()
    )
    payload = "\n".join(payload_lines) + "\n"
    _post_text(f"{pushgateway_url.rstrip('/')}/metrics/job/{job_name}/suite/{suite}", payload)

    print(
        json.dumps(
            {
                "suite": suite,
                "outcome": outcome,
                "tests_total": totals["tests"],
                "tests_passed": passed,
                "tests_failed": totals["failures"],
                "tests_errors": totals["errors"],
                "tests_skipped": totals["skipped"],
                "coverage_percent": round(coverage, 3),
                "source_lines_over_500": source_lines_over_500,
                "ok_counter": ok_count,
                "failed_counter": failed_count,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"metrics push failed: {exc}")
        raise
