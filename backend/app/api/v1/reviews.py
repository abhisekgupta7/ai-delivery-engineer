
import hmac
import logging

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.core.config import settings
from app.integrations.github.auth import get_installation_access_token
from app.integrations.github.client import GitHubClient
from app.agents.review.publisher import publish_review
from app.agents.review.service import review_pull_request

router = APIRouter()
logger = logging.getLogger(__name__)


class ReviewRequest(BaseModel):
    owner: str = Field(min_length=1, max_length=100)
    repo: str = Field(min_length=1, max_length=100)
    pull_number: int = Field(ge=1)
    installation_id: int = Field(ge=1)
    publish: bool = False


@router.post("/run")
async def run_review(
    payload: ReviewRequest,
    x_review_token: str | None = Header(
        default=None,
        alias="X-Review-Token",
    ),
):
    expected_token = settings.review_api_token

    if not expected_token:
        raise HTTPException(
            status_code=503,
            detail="Review API token is not configured.",
        )

    if (
        not x_review_token
        or not hmac.compare_digest(x_review_token, expected_token)
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid review API token.",
        )

    if not settings.review_enabled:
        raise HTTPException(
            status_code=503,
            detail="AI reviews are disabled.",
        )

    try:
        token_data = await get_installation_access_token(
            payload.installation_id
        )

        access_token = token_data["token"]

        async with GitHubClient(access_token=access_token) as github:
            report, diagnostics = await review_pull_request(
                github=github,
                owner=payload.owner,
                repo=payload.repo,
                pull_number=payload.pull_number,
            )

            published_review = None

            if payload.publish:
                published_review = await publish_review(
                    github=github,
                    report=report,
                )

        return {
            "report": report.model_dump(mode="json"),
            "diagnostics": diagnostics,
            "published": published_review is not None,
            "github_review": published_review,
        }

    except Exception:
        logger.exception(
            "PR review failed | repository=%s/%s | pr=%s",
            payload.owner,
            payload.repo,
            payload.pull_number,
        )
        raise HTTPException(
            status_code=500,
            detail="Pull request review failed. Check backend logs.",
        )
