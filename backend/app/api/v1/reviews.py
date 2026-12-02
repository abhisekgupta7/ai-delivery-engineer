
import logging
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.api.v1.dependencies import (
    current_organization,
    require_roles,
)
from app.integrations.gemini.client import ModelUsageUnavailable
from app.integrations.github.auth import get_installation_access_token
from app.integrations.github.client import GitHubClient
from app.agents.review.publisher import publish_review
from app.agents.review.service import review_pull_request
from app.modules.platform_auth.schemas import (
    OrganizationContext,
    OrganizationRole,
)
from app.modules.platform_auth.store import (
    ModelTokenBudgetExceeded,
    PlatformAuthorizationError,
    get_platform_store,
    normalize_repository_identity,
)
from app.modules.platform_auth.usage import model_usage_organization

router = APIRouter()
logger = logging.getLogger(__name__)


class ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner: str = Field(min_length=1, max_length=100)
    repo: str = Field(min_length=1, max_length=100)
    pull_number: int = Field(ge=1)
    installation_id: int = Field(ge=1)
    publish: bool = False

    @field_validator("owner", "repo")
    @classmethod
    def validate_github_name(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", value):
            raise ValueError("Invalid GitHub owner or repository name.")
        return value


@router.post("/run")
async def run_review(
    payload: ReviewRequest,
    organization: OrganizationContext = Depends(current_organization),
):
    try:
        installation_id = get_platform_store().require_repository(
            organization.organization_id,
            normalize_repository_identity(payload.owner, payload.repo),
        )
    except PlatformAuthorizationError:
        raise HTTPException(
            status_code=403,
            detail="Repository is not registered to this organization.",
        ) from None
    except (RuntimeError, SQLAlchemyError) as exc:
        logger.error(
            "Repository authorization unavailable",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=503,
            detail="Repository authorization storage is unavailable.",
        ) from None
    if installation_id != payload.installation_id:
        raise HTTPException(
            status_code=403,
            detail="Installation does not match the registered repository.",
        )
    if payload.publish:
        require_roles(
            organization,
            OrganizationRole.OWNER,
            OrganizationRole.ADMIN,
            OrganizationRole.APPROVER,
        )
    else:
        require_roles(
            organization,
            OrganizationRole.OWNER,
            OrganizationRole.ADMIN,
            OrganizationRole.APPROVER,
            OrganizationRole.OPERATOR,
        )

    if not settings.review_enabled:
        raise HTTPException(
            status_code=503,
            detail="AI reviews are disabled.",
        )

    try:
        with model_usage_organization(organization.organization_id):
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

    except ModelTokenBudgetExceeded as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from None
    except ModelUsageUnavailable as exc:
        logger.error(
            "Model usage authorization unavailable",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=503,
            detail="Tenant model-usage budget is unavailable.",
        ) from None
    except Exception as exc:
        logger.error(
            "PR review failed",
            extra={"error_category": exc.__class__.__name__},
        )
        raise HTTPException(
            status_code=500,
            detail="Pull request review failed. Check backend logs.",
        )
