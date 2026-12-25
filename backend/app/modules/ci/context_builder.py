import asyncio
import io
import logging
import re
import zipfile
from typing import Any
from urllib.parse import urlparse

from app.core.config import settings
from app.integrations.github.client import GitHubAPIError, GitHubClient
from app.modules.ci.classification import classify_failure_text
from app.modules.ci.redaction import redact_and_truncate, redact_secrets
from app.modules.ci.schemas import (
    CIContext,
    CIEventName,
    CIJobEvidence,
    CIWebhookEvent,
    CIWorkflowStep,
)
from app.modules.pull_requests.context_builder import load_tsconfig_at_commit
from app.modules.repositories.service import build_repository_intelligence

logger = logging.getLogger(__name__)
_FAILED_CONCLUSIONS = {
    "action_required",
    "cancelled",
    "failure",
    "stale",
    "startup_failure",
    "timed_out",
}
_IGNORED_CONCLUSIONS = {"neutral", "skipped", "success"}
_MAX_LOG_MEMBER_BYTES = 2 * 1024 * 1024
_MAX_LOG_ARCHIVE_ENTRIES = 1000
_MAX_LINKED_RUNS = 10
_MAX_FAILED_JOBS = 50
_MAX_LOG_JOBS = 3
_LOG_TIMESTAMP = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?", re.M)
_RUN_URL_PATTERN = re.compile(r"/actions/runs/(\d+)(?:/job/(\d+))?")


def _failure_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        job for job in jobs
        if job.get("status") == "completed"
        and job.get("conclusion") not in _IGNORED_CONCLUSIONS
    ]


def _safe_optional_text(value: Any, limit: int = 50) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return redact_secrets(value)[:limit]


def _failed_steps(job: dict[str, Any]) -> list[CIWorkflowStep]:
    steps = job.get("steps", [])
    if not isinstance(steps, list):
        return []
    result = []
    for step in steps:
        if (
            not isinstance(step, dict)
            or step.get("conclusion") in _IGNORED_CONCLUSIONS
        ):
            continue
        name = step.get("name")
        if not isinstance(name, str) or not name:
            continue
        result.append(CIWorkflowStep(
            number=step.get("number"),
            name=redact_secrets(name)[:300],
            conclusion=_safe_optional_text(step.get("conclusion")),
        ))
    return result


def _extract_plain_log_text(
    raw: bytes,
    failed_steps: list[CIWorkflowStep],
    max_chars: int,
) -> tuple[str, bool, str]:
    """Return the failed part of a job log, keeping the end if it is long."""
    text = _LOG_TIMESTAMP.sub("", raw.decode("utf-8", errors="replace"))
    lines = text.splitlines()
    errors = [
        index for index, line in enumerate(lines)
        if line.startswith("##[error]")
    ]
    if errors:
        # Later lines are cleanup steps.
        lines = lines[:errors[-1] + 1]
    headers = {f"##[group]{step.name}" for step in failed_steps}
    starts = [index for index, line in enumerate(lines) if line in headers]
    if starts:
        lines = lines[starts[0]:]
    excerpt = redact_secrets("\n".join(lines))
    return excerpt[-max_chars:], len(excerpt) > max_chars, "available"


def _extract_log_text(
    archive: bytes,
    failed_steps: list[CIWorkflowStep],
    max_chars: int,
) -> tuple[str, bool, str]:
    # GitHub serves a single job's log as text and a whole run's as a zip.
    if not archive.startswith(b"PK"):
        return _extract_plain_log_text(archive, failed_steps, max_chars)
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
            failed_numbers = {
                step.number for step in failed_steps
                if step.number is not None
            }
            chunks: list[str] = []
            used_chars = 0
            truncated = len(zipped.infolist()) > _MAX_LOG_ARCHIVE_ENTRIES

            for entry in zipped.infolist()[:_MAX_LOG_ARCHIVE_ENTRIES]:
                if entry.is_dir():
                    continue
                if entry.file_size > _MAX_LOG_MEMBER_BYTES:
                    truncated = True
                    continue
                member_name = entry.filename.rsplit("/", 1)[-1]
                member_match = re.match(r"(\d+)_", member_name)
                if (
                    failed_numbers
                    and member_match
                    and int(member_match.group(1)) not in failed_numbers
                ):
                    continue
                if failed_numbers and not member_match:
                    continue
                if used_chars >= max_chars:
                    truncated = True
                    break

                with zipped.open(entry) as member:
                    raw = member.read(_MAX_LOG_MEMBER_BYTES + 1)
                if len(raw) > _MAX_LOG_MEMBER_BYTES:
                    truncated = True
                    continue
                content = raw.decode("utf-8", errors="replace")
                sanitized, did_truncate = redact_and_truncate(
                    content,
                    max_chars - used_chars,
                )
                chunks.append(sanitized)
                used_chars += len(sanitized)
                truncated = truncated or did_truncate
                if did_truncate:
                    break

            return "\n".join(chunks), truncated, "available"
    except (zipfile.BadZipFile, RuntimeError, OSError):
        return "", False, "invalid_archive"


def _run_and_job_ids_from_url(url: str | None) -> tuple[int | None, int | None]:
    if not url:
        return None, None
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        return None, None
    match = _RUN_URL_PATTERN.search(parsed.path)
    if not match:
        return None, None
    return int(match.group(1)), int(match.group(2)) if match.group(2) else None


async def _load_checks(
    github: GitHubClient,
    event: CIWebhookEvent,
) -> list[dict[str, Any]]:
    if event.check_suite_id is None:
        return []
    suite = await github.get_check_suite(
        event.repository_owner,
        event.repository_name,
        event.check_suite_id,
    )
    suite_sha = suite.get("head_sha")
    if suite_sha != event.head_sha:
        raise ValueError(
            "Check suite commit does not match the webhook head SHA."
        )
    checks = await github.get_check_runs_for_suite(
        event.repository_owner,
        event.repository_name,
        event.check_suite_id,
    )
    return [
        check for check in checks
        if check.get("conclusion") in _FAILED_CONCLUSIONS
    ]


async def _load_run_data(
    github: GitHubClient,
    event: CIWebhookEvent,
    run_id: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    run = await github.get_workflow_run(
        event.repository_owner,
        event.repository_name,
        run_id,
    )
    if run.get("head_sha") != event.head_sha:
        raise ValueError(
            f"Workflow run {run_id} does not match event commit SHA."
        )
    repository = run.get("repository")
    if (
        isinstance(repository, dict)
        and repository.get("id") is not None
        and repository.get("id") != event.repository_id
    ):
        raise ValueError(
            f"Workflow run {run_id} does not match event repository."
        )
    jobs = await github.get_workflow_jobs(
        event.repository_owner,
        event.repository_name,
        run_id,
        max_pages=5,
    )
    return run, _failure_jobs(jobs)


async def _job_evidence(
    github: GitHubClient,
    event: CIWebhookEvent,
    job: dict[str, Any],
    remaining_chars: int,
    fetch_logs: bool,
) -> CIJobEvidence:
    job_id = job.get("id")
    if not isinstance(job_id, int):
        raise ValueError("GitHub returned a failed workflow job without an ID.")
    steps = _failed_steps(job)
    log_excerpt = ""
    log_truncated = False
    log_fetch_status = "not_requested"
    if not fetch_logs:
        log_fetch_status = "not_requested"
    elif remaining_chars <= 0:
        log_truncated = True
        log_fetch_status = "truncated"
    else:
        try:
            archive = await github.get_workflow_job_logs(
                event.repository_owner,
                event.repository_name,
                job_id,
                max_bytes=settings.ci_max_log_archive_bytes,
            )
            (
                log_excerpt,
                log_truncated,
                log_fetch_status,
            ) = _extract_log_text(
                archive,
                steps,
                remaining_chars,
            )
        except GitHubAPIError as exc:
            log_fetch_status = (
                "size_limit"
                if "size limit" in str(exc).casefold()
                else "unavailable"
            )
            logger.warning(
                "Could not retrieve CI job logs",
                extra={
                    "delivery_id": event.delivery_id,
                    "job_id": job_id,
                    "error_category": exc.__class__.__name__,
                    "log_fetch_status": log_fetch_status,
                },
            )

    signals = classify_failure_text(
        log_excerpt,
        conclusion=_safe_optional_text(job.get("conclusion")),
    )
    return CIJobEvidence(
        job_id=str(job_id),
        name=redact_secrets(str(job.get("name") or "Unnamed job"))[:300],
        conclusion=job.get("conclusion"),
        failed_steps=steps,
        log_excerpt=log_excerpt,
        log_truncated=log_truncated,
        log_fetch_status=log_fetch_status,
        signals=signals,
    )


async def build_ci_context(
    github: GitHubClient,
    event: CIWebhookEvent,
) -> CIContext:
    if event.disposition.value != "diagnose":
        raise ValueError("CI context is only built for terminal failures.")

    run_ids: set[int] = set()
    if event.run_id is not None:
        run_ids.add(event.run_id)
    if event.event_name in {
        CIEventName.CHECK_RUN,
        CIEventName.CHECK_SUITE,
    }:
        checks = await _load_checks(github, event)
        for check in checks:
            run_id, _ = _run_and_job_ids_from_url(check.get("details_url"))
            if run_id is not None:
                run_ids.add(run_id)
    else:
        checks = []

    if len(run_ids) > _MAX_LINKED_RUNS:
        raise ValueError(
            "CI event links to more workflow runs than the processing limit."
        )

    workflow_runs: list[dict[str, Any]] = []
    jobs_to_load: list[dict[str, Any]] = []
    for run_id in sorted(run_ids):
        run, jobs = await _load_run_data(github, event, run_id)
        workflow_runs.append(run)
        jobs_to_load.extend(jobs)

    if len(jobs_to_load) > _MAX_FAILED_JOBS:
        raise ValueError(
            "CI event has more failed jobs than the processing limit."
        )
    if len(checks) > _MAX_FAILED_JOBS:
        raise ValueError(
            "CI check suite has more failed checks than the processing limit."
        )

    log_budget_per_job = max(
        1,
        settings.ci_max_log_chars // _MAX_LOG_JOBS,
    )
    job_evidence = await asyncio.gather(*(
        _job_evidence(
            github,
            event,
            job,
            log_budget_per_job,
            fetch_logs=index < _MAX_LOG_JOBS,
        )
        for index, job in enumerate(jobs_to_load)
    ))
    check_jobs: list[CIJobEvidence] = []
    check_output_budget = settings.ci_max_log_chars - sum(
        len(failure.log_excerpt) for failure in job_evidence
    )
    for check in checks:
        check_id = check.get("id")
        if not isinstance(check_id, int):
            continue
        output = check.get("output")
        output = output if isinstance(output, dict) else {}
        text = "\n".join(
            part for part in (
                check.get("name"),
                output.get("title"),
                output.get("summary"),
                output.get("text"),
            )
            if isinstance(part, str) and part
        )
        text_budget = min(5000, max(0, check_output_budget))
        text, truncated = redact_and_truncate(text, text_budget)
        check_output_budget -= len(text)
        check_conclusion = check.get("conclusion")
        check_jobs.append(CIJobEvidence(
            job_id=f"check:{check_id}",
            name=redact_secrets(
                str(check.get("name") or "Unnamed check")
            )[:300],
            conclusion=_safe_optional_text(check_conclusion),
            failed_steps=[],
            log_excerpt=text,
            log_truncated=truncated,
            log_fetch_status="check_output",
            signals=classify_failure_text(
                text,
                conclusion=check_conclusion,
            ),
        ))
    failures: list[CIJobEvidence] = []
    seen_jobs: set[str] = set()
    for item in job_evidence:
        if item.job_id in seen_jobs:
            continue
        seen_jobs.add(item.job_id)
        failures.append(item)
    for item in check_jobs:
        if item.job_id not in seen_jobs:
            failures.append(item)
            seen_jobs.add(item.job_id)

    if not failures and event.check_output:
        check_output, truncated = redact_and_truncate(
            event.check_output,
            min(10_000, settings.ci_max_log_chars),
        )
        signals = classify_failure_text(
            check_output,
            conclusion=event.conclusion,
        )
        failures.append(CIJobEvidence(
            job_id=f"check:{event.check_run_id or event.check_suite_id or 'event'}",
            name=event.check_name or event.workflow_name or "Failed check",
            conclusion=event.conclusion,
            failed_steps=[],
            log_excerpt=check_output,
            log_truncated=truncated,
            log_fetch_status="check_output",
            signals=signals,
        ))
    if not failures and not workflow_runs:
        failures.append(CIJobEvidence(
            job_id=f"run:{event.run_id or 'unknown'}",
            name=event.workflow_name or event.check_name or "Failed workflow",
            conclusion=event.conclusion,
            failed_steps=[],
            log_excerpt="",
            log_truncated=False,
            log_fetch_status="unavailable",
            signals=classify_failure_text(
                "",
                conclusion=event.conclusion,
            ),
        ))

    tsconfig = await load_tsconfig_at_commit(
        github,
        event.repository_owner,
        event.repository_name,
        event.head_sha,
        allow_missing=True,
    )
    intelligence = await build_repository_intelligence(
        github=github,
        owner=event.repository_owner,
        repo=event.repository_name,
        ref=event.head_sha,
        github_repository_id=event.repository_id,
        tsconfig=tsconfig,
    )
    if intelligence.source_commit_sha != event.head_sha:
        raise ValueError(
            "Repository intelligence does not match CI event commit SHA."
        )

    index_summary = {
        key: value
        for key, value in intelligence.index.get("summary", {}).items()
        if isinstance(value, int)
    }
    graph_summary = {
        key: value
        for key, value in intelligence.graph.get("summary", {}).items()
        if isinstance(value, int)
    }
    primary_run = workflow_runs[0] if workflow_runs else {}
    return CIContext(
        repository=f"{event.repository_owner}/{event.repository_name}",
        repository_id=event.repository_id,
        source_commit_sha=intelligence.source_commit_sha,
        event=event,
        workflow_name=(
            _safe_optional_text(
                primary_run.get("name") or event.workflow_name,
                300,
            )
        ),
        workflow_run_id=primary_run.get("id") or event.run_id,
        workflow_run_url=(
            redact_secrets(
                urlparse(primary_run["html_url"])
                ._replace(query="", fragment="")
                .geturl()
            )[:2000]
            if isinstance(primary_run.get("html_url"), str)
            else None
        ),
        run_conclusion=(
            _safe_optional_text(
                primary_run.get("conclusion") or event.conclusion
            )
        ),
        failures=failures,
        check_name=event.check_name,
        check_output=event.check_output,
        repository_index_summary=index_summary,
        dependency_graph_summary=graph_summary,
        repository_intelligence_strategy=intelligence.strategy,
    )
