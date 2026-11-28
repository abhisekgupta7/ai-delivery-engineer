
import asyncio
import hashlib
import hmac
import json
import logging
import os

from dotenv import load_dotenv
from fastapi import APIRouter, Header, HTTPException, Request

from app.agents.ci_diagnosis.service import diagnose_ci_event
from app.core.config import settings
from app.integrations.github.auth import get_installation_access_token
from app.integrations.github.client import GitHubClient
from app.modules.ci.delivery_store import get_webhook_delivery_store
from app.modules.ci.events import parse_ci_webhook_event
from app.modules.ci.schemas import CIEventDisposition, CIEventName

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

    try:
        store = get_webhook_delivery_store()
        claimed = await asyncio.to_thread(
            store.claim,
            event.delivery_id,
            event.event_name.value,
            event.action,
            f"github:{event.repository_id}",
            event.head_sha,
            settings.ci_delivery_lease_seconds,
        )
    except Exception as exc:
        logger.error(
            "Could not claim GitHub CI delivery",
            extra={
                "delivery_id": delivery_id,
                "event": event_name,
                "error_category": exc.__class__.__name__,
            },
        )
        raise HTTPException(
            status_code=503,
            detail="CI delivery deduplication is unavailable.",
        ) from None

    if not claimed:
        logger.info(
            "Duplicate GitHub CI delivery ignored",
            extra={
                "delivery_id": delivery_id,
                "event": event_name,
            },
        )
        return {
            "status": "duplicate",
            "delivery_id": delivery_id,
        }

    if event.disposition == CIEventDisposition.IGNORE:
        await asyncio.to_thread(
            store.finish,
            delivery_id,
            "ignored",
        )
        return {
            "status": "ignored",
            "delivery_id": delivery_id,
        }

    try:
        token_data = await get_installation_access_token(
            event.installation_id
        )
        async with GitHubClient(
            access_token=token_data["token"]
        ) as github:
            report = await diagnose_ci_event(github, event)
        await asyncio.to_thread(
            store.finish,
            delivery_id,
            "processed",
        )
        return {
            "status": "processed",
            "delivery_id": delivery_id,
            "diagnosis": report.model_dump(mode="json"),
        }
    except Exception as exc:
        try:
            await asyncio.to_thread(
                store.finish,
                delivery_id,
                "failed",
                exc.__class__.__name__,
            )
        except Exception as store_exc:
            logger.error(
                "Could not update failed GitHub CI delivery",
                extra={
                    "delivery_id": delivery_id,
                    "error_category": store_exc.__class__.__name__,
                },
            )
        logger.error(
            "GitHub CI event processing failed",
            extra={
                "delivery_id": delivery_id,
                "event": event_name,
                "repository": (
                    f"{event.repository_owner}/{event.repository_name}"
                ),
                "head_sha": event.head_sha,
                "error_category": exc.__class__.__name__,
            },
        )
        raise HTTPException(
            status_code=503,
            detail="CI event processing failed; delivery may be retried.",
        ) from None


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

        # Validate the fields needed for future PR processing.
        if (
            not isinstance(repository_id, int)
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

        # Next step: persist this event and enqueue a review job.
        return {
            "message": "Pull Request event accepted",
            "event": x_github_event,
            "action": action,
            "repository": repository_name,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "delivery_id": x_github_delivery,
        }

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
