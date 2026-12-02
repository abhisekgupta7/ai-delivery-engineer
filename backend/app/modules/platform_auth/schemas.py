import re
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator


class OrganizationRole(StrEnum):
    OWNER = "owner"
    ADMIN = "admin"
    APPROVER = "approver"
    OPERATOR = "operator"
    VIEWER = "viewer"


class AuthenticatedPrincipal(BaseModel):
    model_config = ConfigDict(frozen=True)

    issuer: str = Field(min_length=1, max_length=255)
    subject: str = Field(min_length=1, max_length=255)
    expires_at: int = Field(gt=0)


class OrganizationContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    organization_id: str = Field(min_length=36, max_length=36)
    slug: str = Field(min_length=1, max_length=100)
    role: OrganizationRole
    max_concurrent_jobs: int = Field(ge=1, le=32)
    daily_job_limit: int = Field(ge=1, le=1_000_000)
    daily_model_token_limit: int = Field(
        default=1_000_000,
        ge=1,
        le=1_000_000_000,
    )


class CreateOrganizationRequest(BaseModel):
    slug: Annotated[str, Field(min_length=2, max_length=100)]
    max_concurrent_jobs: int = Field(default=2, ge=1, le=32)
    daily_job_limit: int = Field(default=100, ge=1, le=1_000_000)
    daily_model_token_limit: int = Field(
        default=1_000_000,
        ge=1,
        le=1_000_000_000,
    )

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,98}[a-z0-9])?", value):
            raise ValueError("Organization slug must be lowercase kebab-case.")
        return value


class AddOrganizationMemberRequest(BaseModel):
    issuer: str = Field(min_length=1, max_length=255)
    subject: str = Field(min_length=1, max_length=255)
    role: OrganizationRole


class RegisterGitHubRepositoryRequest(BaseModel):
    owner: str = Field(min_length=1, max_length=100)
    repository: str = Field(min_length=1, max_length=100)
    installation_id: int = Field(gt=0)


class RegisterGitHubInstallationRequest(BaseModel):
    installation_id: int = Field(gt=0)
