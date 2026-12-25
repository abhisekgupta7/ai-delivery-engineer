import re
from typing import Any
from urllib.parse import urlparse

from pydantic import ValidationError

from app.modules.ci.redaction import redact_and_truncate, redact_secrets
from app.modules.ci.schemas import CIEventName, CIWebhookEvent


_MAX_CHECK_OUTPUT_CHARS = 10_000
_RUN_URL_PATTERN = re.compile(r"/actions/runs/(\d+)(?:/job/(\d+))?")


def parse_ci_webhook_event(
    event_name: str,
    delivery_id: str,
    payload: dict[str, Any],
) -> CIWebhookEvent:
    try:
        event_type = CIEventName(event_name)
    except ValueError as exc:
        raise ValueError(f"Unsupported CI event: {event_name}") from exc

    event_data = payload.get(event_name)
    repository = payload.get("repository")
    installation = payload.get("installation")
    if not isinstance(event_data, dict):
        raise ValueError(f"Missing {event_name} object in webhook payload.")
    if not isinstance(repository, dict) or not isinstance(installation, dict):
        raise ValueError("Missing repository or installation metadata.")

    owner_data = repository.get("owner")
    owner = owner_data.get("login") if isinstance(owner_data, dict) else None
    name = repository.get("name")
    if not isinstance(owner, str) or not isinstance(name, str):
        raise ValueError("Repository owner and name are required.")

    check_run = (
        event_data
        if event_type == CIEventName.CHECK_RUN
        else {}
    )
    suite = (
        event_data
        if event_type == CIEventName.CHECK_SUITE
        else check_run.get("check_suite", {})
    )
    suite = suite if isinstance(suite, dict) else {}
    output = check_run.get("output", {})
    output = output if isinstance(output, dict) else {}
    output_text = "\n".join(
        text for text in (
            output.get("title"),
            output.get("summary"),
            output.get("text"),
        )
        if isinstance(text, str) and text
    )
    output_text, _ = redact_and_truncate(
        output_text,
        _MAX_CHECK_OUTPUT_CHARS,
    )

    sha = event_data.get("head_sha")
    if not isinstance(sha, str):
        sha = suite.get("head_sha")
    if not isinstance(sha, str):
        raise ValueError("CI event is missing its head commit SHA.")

    head_repository = event_data.get("head_repository")
    head_branch = event_data.get("head_branch")
    if (
        not isinstance(head_branch, str)
        or not isinstance(head_repository, dict)
        or head_repository.get("id") != repository.get("id")
    ):
        head_branch = None

    workflow = event_data.get("workflow")
    workflow = workflow if isinstance(workflow, dict) else {}
    run_id = event_data.get("run_id")
    if event_type == CIEventName.WORKFLOW_RUN:
        run_id = event_data.get("id")
    job_id = event_data.get("id") if event_type == CIEventName.WORKFLOW_JOB else None
    check_run_id = check_run.get("id")
    check_suite_id = suite.get("id")
    details_url = check_run.get("details_url")
    if isinstance(details_url, str):
        parsed_url = urlparse(details_url)
        url_match = (
            _RUN_URL_PATTERN.search(parsed_url.path)
            if parsed_url.scheme == "https"
            else None
        )
        if url_match:
            run_id = run_id or int(url_match.group(1))
            if url_match.group(2):
                job_id = job_id or int(url_match.group(2))

    try:
        return CIWebhookEvent(
            event_name=event_type,
            action=redact_secrets(
                str(payload.get("action") or "")
            )[:50],
            delivery_id=delivery_id,
            repository_owner=owner,
            repository_name=name,
            repository_id=repository.get("id"),
            installation_id=installation.get("id"),
            head_sha=sha,
            head_branch=head_branch,
            conclusion=(
                redact_secrets(str(event_data["conclusion"]))[:50]
                if event_data.get("conclusion") is not None
                else None
            ),
            run_id=run_id,
            job_id=job_id,
            check_run_id=check_run_id,
            check_suite_id=check_suite_id,
            workflow_name=(
                redact_secrets(str(
                    workflow.get("name")
                    or event_data.get("workflow_name")
                    or ""
                ))[:300] or None
            ),
            check_name=(
                redact_secrets(
                    str(check_run.get("name") or "")
                )[:300] or None
            ),
            check_output=output_text,
        )
    except ValidationError as exc:
        raise ValueError("Invalid CI webhook metadata.") from exc
