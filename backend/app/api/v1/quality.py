import hmac
import logging

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from app.agents.code_quality.service import analyze_pull_request_quality
from app.core.config import settings
from app.integrations.github.auth import get_installation_access_token
from app.integrations.github.client import GitHubClient

router = APIRouter()
logger = logging.getLogger(__name__)


class CodeQualityRequest(BaseModel):
    owner: str = Field(min_length=1, max_length=100)
    repo: str = Field(min_length=1, max_length=100)
    pull_number: int = Field(ge=1)
    installation_id: int = Field(ge=1)


@router.post("/run")
async def run_code_quality(
    payload: CodeQualityRequest,
    x_quality_token: str | None = Header(
        default=None,
        alias="X-Code-Quality-Token",
    ),
):
    expected_token = settings.code_quality_api_token
    if not expected_token:
        raise HTTPException(
            status_code=503,
            detail="Code-quality API token is not configured.",
        )
    if not x_quality_token or not hmac.compare_digest(
        x_quality_token,
        expected_token,
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid code-quality API token.",
        )
    if not settings.code_quality_enabled:
        raise HTTPException(
            status_code=503,
            detail="AI code-quality analysis is disabled.",
        )

    try:
        token_data = await get_installation_access_token(
            payload.installation_id
        )
        async with GitHubClient(
            access_token=token_data["token"]
        ) as github:
            report, diagnostics = await analyze_pull_request_quality(
                github=github,
                owner=payload.owner,
                repo=payload.repo,
                pull_number=payload.pull_number,
            )
        return {
            "report": report.model_dump(mode="json"),
            "diagnostics": diagnostics,
        }
    except Exception:
        logger.exception(
            "Code-quality analysis failed | repository=%s/%s | pr=%s",
            payload.owner,
            payload.repo,
            payload.pull_number,
        )
        raise HTTPException(
            status_code=500,
            detail="Code-quality analysis failed. Check backend logs.",
        )
