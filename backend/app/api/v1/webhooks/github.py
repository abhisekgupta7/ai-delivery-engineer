
import asyncio
import hashlib
import hmac
import json
import logging
import os

from dotenv import load_dotenv
from fastapi import APIRouter, Header, HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.modules.delivery.store import (
    DeliveryJobConflict,
    DeliveryQuotaExceeded,
)
from app.modules.delivery.schemas import DeliveryRequest
from app.modules.delivery.service import create_delivery_job
from app.modules.ci.delivery_store import get_webhook_delivery_store
from app.modules.ci.events import parse_ci_webhook_event
from app.modules.ci.schemas import CIEventDisposition, CIEventName
from app.modules.platform_auth.store import get_platform_store
from app.modules.repairs.schemas import FIX_BRANCH_PREFIX

load_dotenv()

router = APIRouter()
logger = logging.getLogger(__name__)

WEBHOOK_SECRET = os.getenv("GITHUB_WEBHOOK_SECRET")

MAX_PAYLOAD_SIZE = 5 * 1024 * 1024

SUPPORTED_PR_ACTIONS = {
    "opened",
    "reopened",
    "synchronize",
}
SUPPORTED_CI_EVENTS = {event.value for event in CIEventName}


def verify_signature(payload: bytes, signature: str | None) -> bool:
    """Verify GitHub's HMAC-SHA256 signature against the raw body."""

    if not WEBHOOK_SECRET or not signature:
        return False

    expected_signature = "sha256=" + hmac.new(
        WEBHOOK_SECRET.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()

    return hmac.compare_digest(expected_signature, signature)


def get_object(value: object) -> dict:
    """Return a dictionary or an empty dictionary."""
    return value if isinstance(value, dict) else {}


def _repair_options(branch: str | None) -> dict:
    """Ask for a proposed patch, except on forks and our own fix branches."""
    if (
        not settings.auto_repair_enabled
        or not branch
        or branch.startswith(FIX_BRANCH_PREFIX)
    ):
        return {}
    return {"run_repair": True, "target_ref": branch}


async def _queue_delivery(
    *,
    event_name: str,
    delivery_id: str,
    action: str,
    repository_id: int,
    owner: str,
    repo: str,
    installation_id: int,
    head_sha: str,
    ignored: bool = False,
    **workflow,
) -> dict:
    """Deduplicate a verified webhook and queue one delivery job for it."""

    try:
        store = get_webhook_delivery_store()
        claimed = await asyncio.to_thread(
            store.claim,
            delivery_id,
            event_name,
            action,
            f"github:{repository_id}",
            head_sha,
            settings.ci_delivery_lease_seconds,
        )
    except (RuntimeError, SQLAlchemyError) as exc:
        logger.error(
            "Could not claim GitHub delivery",
            extra={
                "delivery_id": delivery_id,
                "event": event_name,
                "error_category": exc.__class__.__name__,
            },
        )
        raise HTTPException(
            status_code=503,
            detail="Webhook delivery deduplication is unavailable.",
        ) from None

    if not claimed:
        logger.info(
            "Duplicate GitHub delivery ignored",
            extra={
                "delivery_id": delivery_id,
                "event": event_name,
            },
        )
        return {
            "status": "duplicate",
            "delivery_id": delivery_id,
        }

    if ignored:
        await asyncio.to_thread(store.finish, delivery_id, "ignored")
        return {
            "status": "ignored",
            "delivery_id": delivery_id,
        }

    try:
        platform_store = get_platform_store()
        registration = await asyncio.to_thread(
            platform_store.find_repository_by_github_id,
            repository_id,
        )
        if registration is None:
            await asyncio.to_thread(store.finish, delivery_id, "ignored")
            return {
                "status": "ignored",
                "delivery_id": delivery_id,
                "reason": "repository_not_registered",
            }
        organization_id, registered_installation_id, identity = registration
        if (
            registered_installation_id != installation_id
            or identity != f"{owner}/{repo}".casefold()
        ):
            raise ValueError(
                "Webhook repository does not match registered GitHub ownership."
            )
        request = DeliveryRequest(
            organization_id=organization_id,
            owner=owner,
            repo=repo,
            installation_id=installation_id,
            source_commit_sha=head_sha,
            **workflow,
        )
        job, _ = await asyncio.to_thread(
            create_delivery_job,
            request,
            idempotency_key=delivery_id,
            organization_id=organization_id,
            created_by_issuer="github-webhook",
            created_by_subject=str(installation_id),
        )
        await asyncio.to_thread(store.finish, delivery_id, "processed")
        return {
            "status": "queued",
            "delivery_id": delivery_id,
            "organization_id": organization_id,
            "job_id": str(job.job_id),
        }
    except (
        RuntimeError,
        ValueError,
        SQLAlchemyError,
        DeliveryJobConflict,
        DeliveryQuotaExceeded,
    ) as exc:
        try:
            await asyncio.to_thread(
                store.finish,
                delivery_id,
                "failed",
                exc.__class__.__name__,
            )
        except (RuntimeError, SQLAlchemyError) as store_exc:
            logger.error(
                "Could not update failed GitHub delivery",
                extra={
                    "delivery_id": delivery_id,
                    "error_category": store_exc.__class__.__name__,
                },
            )
        logger.error(
            "GitHub event processing failed",
            extra={
                "delivery_id": delivery_id,
                "event": event_name,
                "error_category": exc.__class__.__name__,
            },
        )
        raise HTTPException(
            status_code=503,
            detail="Event could not be durably queued; delivery may be retried.",
        ) from None


async def _process_ci_delivery(
    event_name: str,
    delivery_id: str,
    payload: dict,
) -> dict:
    if not settings.ci_diagnosis_enabled:
        raise HTTPException(
            status_code=503,
            detail="CI diagnosis is disabled.",
        )
    try:
        event = parse_ci_webhook_event(
            event_name,
            delivery_id,
            payload,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        ) from exc

    return await _queue_delivery(
        event_name=event.event_name.value,
        delivery_id=event.delivery_id,
        action=event.action,
        repository_id=event.repository_id,
        owner=event.repository_owner,
        repo=event.repository_name,
        installation_id=event.installation_id,
        head_sha=event.head_sha,
        ignored=event.disposition == CIEventDisposition.IGNORE,
        ci_event=event,
        # One failed run also emits job and check events; repair it only once.
        **_repair_options(
            event.head_branch
            if event.event_name == CIEventName.WORKFLOW_RUN
            and event.conclusion == "failure"
            else None
        ),
    )


@router.post("/github")
async def github_webhook(
    request: Request,
    x_github_event: str = Header(..., alias="X-GitHub-Event"),
    x_github_delivery: str = Header(..., alias="X-GitHub-Delivery"),
    x_hub_signature_256: str | None = Header(
        None,
        alias="X-Hub-Signature-256",
    ),
):
    payload = await request.body()

    if len(payload) > MAX_PAYLOAD_SIZE:
        raise HTTPException(
            status_code=413,
            detail="Webhook payload too large",
        )

    if not verify_signature(payload, x_hub_signature_256):
        logger.warning(
            "GitHub webhook signature verification failed | delivery=%s",
            x_github_delivery,
        )
        raise HTTPException(
            status_code=401,
            detail="Invalid GitHub webhook signature",
        )

    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=400,
            detail="Invalid JSON payload",
        )

    if not isinstance(data, dict):
        raise HTTPException(
            status_code=400,
            detail="Expected a JSON object",
        )

    if x_github_event == "ping":
        logger.info(
            "GitHub ping received | delivery=%s",
            x_github_delivery,
        )

        return {
            "message": "Pong",
            "delivery_id": x_github_delivery,
        }

    action = data.get("action")
    repository = get_object(data.get("repository"))
    installation = get_object(data.get("installation"))

    repository_name = repository.get("full_name")
    repository_id = repository.get("id")
    installation_id = installation.get("id")

    logger.info(
        "GitHub webhook received | event=%s | action=%s | "
        "delivery=%s | repository=%s | repository_id=%s | installation=%s",
        x_github_event,
        action,
        x_github_delivery,
        repository_name,
        repository_id,
        installation_id,
    )

    if x_github_event in SUPPORTED_CI_EVENTS:
        return await _process_ci_delivery(
            x_github_event,
            x_github_delivery,
            data,
        )

    if x_github_event == "pull_request":

        if action not in SUPPORTED_PR_ACTIONS:
            logger.info(
                "Ignoring unsupported PR action | action=%s | delivery=%s",
                action,
                x_github_delivery,
            )

            return {
                "message": "PR action ignored",
                "action": action,
                "delivery_id": x_github_delivery,
            }

        pull_request = get_object(data.get("pull_request"))
        head = get_object(pull_request.get("head"))
        base = get_object(pull_request.get("base"))
        user = get_object(pull_request.get("user"))

        pr_number = pull_request.get("number")
        head_sha = head.get("sha")
        head_ref = head.get("ref")
        base_ref = base.get("ref")

        if (
            not isinstance(repository_name, str)
            or repository_name.count("/") != 1
            or not isinstance(repository_id, int)
            or not isinstance(installation_id, int)
            or not isinstance(pr_number, int)
            or not isinstance(head_sha, str)
            or not isinstance(head_ref, str)
            or not isinstance(base_ref, str)
        ):
            logger.warning(
                "Invalid PR payload | delivery=%s | repository=%s",
                x_github_delivery,
                repository_name,
            )

            raise HTTPException(
                status_code=400,
                detail="Missing or invalid Pull Request metadata",
            )

        logger.info(
            "GitHub PR accepted | action=%s | repository=%s | "
            "pr_number=%s | head_sha=%s | head_ref=%s | "
            "base_ref=%s | author=%s | delivery=%s",
            action,
            repository_name,
            pr_number,
            head_sha,
            head_ref,
            base_ref,
            user.get("login"),
            x_github_delivery,
        )

        owner, repo = repository_name.split("/")
        same_repository = (
            get_object(head.get("repo")).get("id") == repository_id
        )
        result = await _queue_delivery(
            event_name=x_github_event,
            delivery_id=x_github_delivery,
            action=action,
            repository_id=repository_id,
            owner=owner,
            repo=repo,
            installation_id=installation_id,
            head_sha=head_sha,
            ignored=(
                not settings.review_enabled
                or (same_repository and head_ref.startswith(FIX_BRANCH_PREFIX))
            ),
            pull_number=pr_number,
            run_review=True,
            **_repair_options(head_ref if same_repository else None),
        )
        return {**result, "pr_number": pr_number, "head_sha": head_sha}

    # 8. Other valid GitHub events are acknowledged but not processed.
    logger.info(
        "Ignoring unsupported GitHub event | event=%s | delivery=%s",
        x_github_event,
        x_github_delivery,
    )

    return {
        "message": "Event received but not processed",
        "event": x_github_event,
        "delivery_id": x_github_delivery,
    }
