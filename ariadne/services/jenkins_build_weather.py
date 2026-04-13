from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import threading
from typing import Any

import httpx
from prometheus_client import Counter, Gauge

from ..settings import settings
from ..utils.logging import get_logger


logger = get_logger(__name__)


JENKINS_BUILD_WEATHER_RUNS_TOTAL = Counter(
    "ariadne_jenkins_build_weather_runs_total",
    "Jenkins build weather collector runs by status",
    ["status"],
)
JENKINS_BUILD_WEATHER_LAST_RUN_TS = Gauge(
    "ariadne_jenkins_build_weather_last_run_timestamp_seconds",
    "Last Jenkins build weather collection timestamp",
)
JENKINS_BUILD_WEATHER_LAST_SUCCESS_TS = Gauge(
    "ariadne_jenkins_build_weather_last_success_timestamp_seconds",
    "Last successful Jenkins build weather collection timestamp",
)
JENKINS_BUILD_WEATHER_LAST_FAILURE_TS = Gauge(
    "ariadne_jenkins_build_weather_last_failure_timestamp_seconds",
    "Last failed Jenkins build weather collection timestamp",
)
JENKINS_BUILD_WEATHER_JOBS_TOTAL = Gauge(
    "ariadne_jenkins_build_weather_jobs_total",
    "Jenkins jobs observed in the latest weather collection",
    ["status"],
)

JENKINS_BUILD_WEATHER_JOB_LAST_RUN_TS = Gauge(
    "ariadne_jenkins_build_weather_job_last_run_timestamp_seconds",
    "Jenkins job last run timestamp",
    ["job", "job_url", "weather_icon"],
)
JENKINS_BUILD_WEATHER_JOB_LAST_SUCCESS_TS = Gauge(
    "ariadne_jenkins_build_weather_job_last_success_timestamp_seconds",
    "Jenkins job last success timestamp",
    ["job", "job_url", "weather_icon"],
)
JENKINS_BUILD_WEATHER_JOB_LAST_FAILURE_TS = Gauge(
    "ariadne_jenkins_build_weather_job_last_failure_timestamp_seconds",
    "Jenkins job last failure timestamp",
    ["job", "job_url", "weather_icon"],
)
JENKINS_BUILD_WEATHER_JOB_LAST_DURATION_SECONDS = Gauge(
    "ariadne_jenkins_build_weather_job_last_duration_seconds",
    "Jenkins job last build duration in seconds",
    ["job", "job_url", "weather_icon"],
)
JENKINS_BUILD_WEATHER_JOB_LAST_STATUS = Gauge(
    "ariadne_jenkins_build_weather_job_last_status",
    "Jenkins job last build status (1=success,0=failure,2=running,-1=unknown)",
    ["job", "job_url", "weather_icon"],
)
JENKINS_BUILD_WEATHER_JOB_HEALTH_SCORE = Gauge(
    "ariadne_jenkins_build_weather_job_health_score",
    "Jenkins job weather health score (0-100)",
    ["job", "job_url", "weather_icon"],
)


_JENKINS_JOBS_TREE = (
    "jobs[name,url,color,healthReport[score],lastBuild[result,timestamp,duration],"
    "lastSuccessfulBuild[timestamp],lastFailedBuild[timestamp],"
    "jobs[name,url,color,healthReport[score],lastBuild[result,timestamp,duration],"
    "lastSuccessfulBuild[timestamp],lastFailedBuild[timestamp]]]"
)

_STATUS_VALUES = {
    "success": 1.0,
    "failure": 0.0,
    "running": 2.0,
    "unknown": -1.0,
}

_JOB_SERIES: set[tuple[str, str, str]] = set()
_JOB_SERIES_LOCK = threading.Lock()
_JOB_METRICS = (
    JENKINS_BUILD_WEATHER_JOB_LAST_RUN_TS,
    JENKINS_BUILD_WEATHER_JOB_LAST_SUCCESS_TS,
    JENKINS_BUILD_WEATHER_JOB_LAST_FAILURE_TS,
    JENKINS_BUILD_WEATHER_JOB_LAST_DURATION_SECONDS,
    JENKINS_BUILD_WEATHER_JOB_LAST_STATUS,
    JENKINS_BUILD_WEATHER_JOB_HEALTH_SCORE,
)

_WEATHER_SUNNY_MIN_SCORE = 80
_WEATHER_PARTLY_CLOUDY_MIN_SCORE = 60
_WEATHER_CLOUDY_MIN_SCORE = 40
_WEATHER_RAINY_MIN_SCORE = 20


@dataclass(frozen=True)
class JenkinsBuildWeatherJob:
    job: str
    job_url: str
    weather_icon: str
    status: str
    last_run_ts: float
    last_success_ts: float
    last_failure_ts: float
    last_duration_seconds: float
    health_score: float

    @property
    def series_key(self) -> tuple[str, str, str]:
        return (self.job, self.job_url, self.weather_icon)


@dataclass(frozen=True)
class JenkinsBuildWeatherSummary:
    jobs_total: int
    success_total: int
    failure_total: int
    running_total: int
    unknown_total: int


def _metric_number(value: Any) -> float:
    if isinstance(value, bool):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    return 0.0


def _millis_to_seconds(value: Any) -> float:
    raw = _metric_number(value)
    if raw <= 0:
        return 0.0
    return raw / 1000.0


def _jenkins_auth() -> tuple[str, str] | None:
    username = settings.jenkins_api_user.strip()
    token = settings.jenkins_api_token.strip()
    if username and token:
        return (username, token)
    return None


def _jenkins_status(job: dict[str, Any]) -> str:
    last_build = job.get("lastBuild") if isinstance(job.get("lastBuild"), dict) else {}
    result = str(last_build.get("result") or "").upper().strip()
    color = str(job.get("color") or "").lower().strip()

    if color.endswith("_anime"):
        return "running"
    if result == "SUCCESS":
        return "success"
    if result in {"FAILURE", "ABORTED", "UNSTABLE", "NOT_BUILT"}:
        return "failure"
    if color.startswith(("blue", "green")):
        return "success"
    if color.startswith(("red", "yellow")):
        return "failure"
    return "unknown"


def _health_score(job: dict[str, Any], status: str) -> float:
    reports = job.get("healthReport")
    if isinstance(reports, list):
        for report in reports:
            if not isinstance(report, dict):
                continue
            score = _metric_number(report.get("score"))
            if score >= 0:
                return max(0.0, min(score, 100.0))
    if status == "success":
        return 100.0
    if status == "running":
        return 60.0
    if status == "failure":
        return 10.0
    return -1.0


def _weather_icon(score: float) -> str:
    if score < 0:
        return "❔"
    if score >= _WEATHER_SUNNY_MIN_SCORE:
        return "☀️"
    if score >= _WEATHER_PARTLY_CLOUDY_MIN_SCORE:
        return "⛅"
    if score >= _WEATHER_CLOUDY_MIN_SCORE:
        return "☁️"
    if score >= _WEATHER_RAINY_MIN_SCORE:
        return "🌧️"
    return "⛈️"


def _flatten_jobs(items: list[Any], prefix: str = "") -> list[dict[str, Any]]:
    flattened: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue

        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            continue

        full_name = f"{prefix}/{name}" if prefix else name
        nested_jobs = item.get("jobs") if isinstance(item.get("jobs"), list) else []
        if nested_jobs:
            flattened.extend(_flatten_jobs(nested_jobs, prefix=full_name))

        last_build = item.get("lastBuild")
        if nested_jobs and not isinstance(last_build, dict):
            continue

        payload = dict(item)
        payload["name"] = full_name
        flattened.append(payload)
    return flattened


def _parse_job(raw: dict[str, Any]) -> JenkinsBuildWeatherJob | None:
    job = str(raw.get("name") or "").strip()
    job_url = str(raw.get("url") or "").strip()
    if not job or not job_url:
        return None

    status = _jenkins_status(raw)
    score = _health_score(raw, status)
    weather_icon = _weather_icon(score)

    last_build = raw.get("lastBuild") if isinstance(raw.get("lastBuild"), dict) else {}
    last_success = raw.get("lastSuccessfulBuild") if isinstance(raw.get("lastSuccessfulBuild"), dict) else {}
    last_failure = raw.get("lastFailedBuild") if isinstance(raw.get("lastFailedBuild"), dict) else {}

    return JenkinsBuildWeatherJob(
        job=job,
        job_url=job_url,
        weather_icon=weather_icon,
        status=status if status in _STATUS_VALUES else "unknown",
        last_run_ts=_millis_to_seconds(last_build.get("timestamp")),
        last_success_ts=_millis_to_seconds(last_success.get("timestamp")),
        last_failure_ts=_millis_to_seconds(last_failure.get("timestamp")),
        last_duration_seconds=_metric_number(last_build.get("duration")) / 1000.0,
        health_score=score,
    )


def _fetch_jobs() -> list[JenkinsBuildWeatherJob]:
    base_url = settings.jenkins_base_url.strip().rstrip("/")
    if not base_url:
        return []

    client_kwargs: dict[str, Any] = {
        "timeout": settings.jenkins_api_timeout_sec,
        "follow_redirects": True,
    }
    auth = _jenkins_auth()
    if auth is not None:
        client_kwargs["auth"] = auth

    with httpx.Client(**client_kwargs) as client:
        response = client.get(
            f"{base_url}/api/json",
            params={"tree": _JENKINS_JOBS_TREE},
        )
        response.raise_for_status()
        payload = response.json()

    if not isinstance(payload, dict):
        raise ValueError("jenkins API returned a non-object payload")

    items = payload.get("jobs") if isinstance(payload.get("jobs"), list) else []
    jobs: list[JenkinsBuildWeatherJob] = []
    for raw in _flatten_jobs(items):
        parsed = _parse_job(raw)
        if parsed is None:
            continue
        jobs.append(parsed)

    jobs.sort(key=lambda row: row.last_run_ts, reverse=True)
    return jobs


def _remove_missing_series(current_series: set[tuple[str, str, str]]) -> None:
    global _JOB_SERIES
    with _JOB_SERIES_LOCK:
        removed = _JOB_SERIES - current_series
        if removed:
            for labels in removed:
                for metric in _JOB_METRICS:
                    try:
                        metric.remove(*labels)
                    except KeyError:
                        pass
        _JOB_SERIES = set(current_series)


def _record_jobs(jobs: list[JenkinsBuildWeatherJob]) -> JenkinsBuildWeatherSummary:
    counts = {
        "success": 0,
        "failure": 0,
        "running": 0,
        "unknown": 0,
    }
    series: set[tuple[str, str, str]] = set()

    for job in jobs:
        series.add(job.series_key)
        counts[job.status] = counts.get(job.status, 0) + 1

        JENKINS_BUILD_WEATHER_JOB_LAST_RUN_TS.labels(
            job=job.job,
            job_url=job.job_url,
            weather_icon=job.weather_icon,
        ).set(job.last_run_ts)
        JENKINS_BUILD_WEATHER_JOB_LAST_SUCCESS_TS.labels(
            job=job.job,
            job_url=job.job_url,
            weather_icon=job.weather_icon,
        ).set(job.last_success_ts)
        JENKINS_BUILD_WEATHER_JOB_LAST_FAILURE_TS.labels(
            job=job.job,
            job_url=job.job_url,
            weather_icon=job.weather_icon,
        ).set(job.last_failure_ts)
        JENKINS_BUILD_WEATHER_JOB_LAST_DURATION_SECONDS.labels(
            job=job.job,
            job_url=job.job_url,
            weather_icon=job.weather_icon,
        ).set(max(job.last_duration_seconds, 0.0))
        JENKINS_BUILD_WEATHER_JOB_LAST_STATUS.labels(
            job=job.job,
            job_url=job.job_url,
            weather_icon=job.weather_icon,
        ).set(_STATUS_VALUES.get(job.status, _STATUS_VALUES["unknown"]))
        JENKINS_BUILD_WEATHER_JOB_HEALTH_SCORE.labels(
            job=job.job,
            job_url=job.job_url,
            weather_icon=job.weather_icon,
        ).set(job.health_score)

    _remove_missing_series(series)

    for status in ("success", "failure", "running", "unknown"):
        JENKINS_BUILD_WEATHER_JOBS_TOTAL.labels(status=status).set(counts.get(status, 0))

    return JenkinsBuildWeatherSummary(
        jobs_total=len(jobs),
        success_total=counts.get("success", 0),
        failure_total=counts.get("failure", 0),
        running_total=counts.get("running", 0),
        unknown_total=counts.get("unknown", 0),
    )


def collect_jenkins_build_weather() -> JenkinsBuildWeatherSummary:
    """Collect Jenkins homepage job weather/status into Prometheus gauges."""

    now_ts = datetime.now(timezone.utc).timestamp()
    JENKINS_BUILD_WEATHER_LAST_RUN_TS.set(now_ts)

    if not settings.jenkins_base_url.strip():
        JENKINS_BUILD_WEATHER_RUNS_TOTAL.labels(status="skipped").inc()
        summary = JenkinsBuildWeatherSummary(
            jobs_total=0,
            success_total=0,
            failure_total=0,
            running_total=0,
            unknown_total=0,
        )
        logger.info(
            "jenkins build weather skipped",
            extra={
                "event": "jenkins_build_weather",
                "status": "skipped",
                "detail": "jenkins base url is empty",
            },
        )
        return summary

    try:
        jobs = _fetch_jobs()
        summary = _record_jobs(jobs)
    except Exception as exc:
        JENKINS_BUILD_WEATHER_RUNS_TOTAL.labels(status="error").inc()
        JENKINS_BUILD_WEATHER_LAST_FAILURE_TS.set(now_ts)
        logger.exception(
            "jenkins build weather collection failed",
            extra={
                "event": "jenkins_build_weather",
                "status": "error",
                "detail": str(exc),
            },
        )
        raise

    JENKINS_BUILD_WEATHER_RUNS_TOTAL.labels(status="ok").inc()
    JENKINS_BUILD_WEATHER_LAST_SUCCESS_TS.set(now_ts)
    logger.info(
        "jenkins build weather collection finished",
        extra={
            "event": "jenkins_build_weather",
            "status": "ok",
            "jobs_total": summary.jobs_total,
            "success_total": summary.success_total,
            "failure_total": summary.failure_total,
            "running_total": summary.running_total,
            "unknown_total": summary.unknown_total,
        },
    )
    return summary
