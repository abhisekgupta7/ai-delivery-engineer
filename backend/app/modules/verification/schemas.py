import re
from enum import Enum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.ci.schemas import CIDiagnosisReport
from app.modules.repairs.schemas import PatchProposal
from app.modules.repairs.validation import verify_patch_proposal


class VerificationStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    VERIFIED = "verified"
    PATCH_FAILED = "patch_failed"
    REGRESSIONS = "regressions"
    PREEXISTING_FAILURES = "preexisting_failures"
    UNAVAILABLE = "unavailable"
    TIMED_OUT = "timed_out"
    WORKSPACE_TAMPERED = "workspace_tampered"
    INCONCLUSIVE = "inconclusive"
    FAILED = "failed"


class CheckCategory(str, Enum):
    TEST = "test"
    BUILD = "build"
    LINT = "lint"
    TYPE_CHECK = "type_check"
    DEPENDENCY = "dependency"


class CheckCommand(str, Enum):
    PYTEST = "python_pytest"
    PYTHON_BUILD = "python_build"
    RUFF = "python_ruff"
    MYPY = "python_mypy"
    NPM_INSTALL = "npm_install"
    NPM_TEST = "npm_test"
    NPM_BUILD = "npm_build"
    NPM_LINT = "npm_lint"
    TSC = "typescript_check"


class CheckExecutionStatus(str, Enum):
    PASSED = "passed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    UNAVAILABLE = "unavailable"
    OUTPUT_LIMIT = "output_limit"


class CheckComparison(str, Enum):
    PASSED = "passed"
    RESOLVED = "resolved"
    PREEXISTING = "preexisting"
    REGRESSION = "regression"
    UNAVAILABLE = "unavailable"
    INCONCLUSIVE = "inconclusive"


class VerificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verification_id: UUID = Field(default_factory=uuid4)
    organization_id: str | None = Field(default=None, max_length=36)
    proposal: PatchProposal
    approval_id: UUID
    ci_report: CIDiagnosisReport | None = None
    original_failure_check_ids: list[str] = Field(
        default_factory=list,
        max_length=30,
    )

    @model_validator(mode="after")
    def validate_request(self):
        verify_patch_proposal(self.proposal)
        if self.ci_report is not None:
            if self.ci_report.repository.casefold() != (
                self.proposal.repository.casefold()
            ):
                raise ValueError("CI report repository does not match proposal.")
            if self.ci_report.source_commit_sha.lower() != (
                self.proposal.base_commit_sha
            ):
                raise ValueError("CI report commit does not match proposal.")
            if self.ci_report.validation.accepted != len(
                self.ci_report.findings
            ):
                raise ValueError("CI report findings are not fully validated.")
        if len(self.original_failure_check_ids) != len(
            set(self.original_failure_check_ids)
        ):
            raise ValueError("Original failure check IDs must be unique.")
        if any(
            not re.fullmatch(r"[a-z0-9][a-z0-9_.:-]{1,158}", check_id)
            for check_id in self.original_failure_check_ids
        ):
            raise ValueError("Invalid original failure check identifier.")
        return self


class VerificationCheckSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check_id: str = Field(min_length=3, max_length=160)
    category: CheckCategory
    command: CheckCommand
    ecosystem: str = Field(min_length=1, max_length=20)
    working_directory: str = Field(default=".", max_length=500)
    image: str | None = None
    manifest_digest: str = Field(min_length=64, max_length=64)
    patched_manifest_digest: str | None = None
    baseline_enabled: bool = True
    patched_enabled: bool = True

    @field_validator("check_id")
    @classmethod
    def validate_check_id(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9_.:-]{1,158}", value):
            raise ValueError("Invalid verification check identifier.")
        return value

    @field_validator("working_directory")
    @classmethod
    def validate_working_directory(cls, value: str) -> str:
        if value == ".":
            return value
        if (
            value.startswith("/")
            or "\\" in value
            or ":" in value
            or any(part in {"", ".", ".."} for part in value.split("/"))
        ):
            raise ValueError("Invalid verification working directory.")
        return value

    @field_validator("image")
    @classmethod
    def validate_image(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(
            r"[A-Za-z0-9./:_-]+@sha256:[0-9a-f]{64}",
            value,
        ):
            raise ValueError("Verification image must be pinned by SHA-256.")
        return value

    @field_validator("manifest_digest")
    @classmethod
    def validate_manifest_digest(cls, value: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("Manifest digest must be SHA-256.")
        return value

    @field_validator("patched_manifest_digest")
    @classmethod
    def validate_patched_manifest_digest(
        cls,
        value: str | None,
    ) -> str | None:
        if value is not None and not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("Patched manifest digest must be SHA-256.")
        return value


class CheckRunResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: CheckExecutionStatus
    exit_code: int | None = None
    duration_ms: int = Field(ge=0)
    tool_version: str | None = Field(default=None, max_length=500)
    output_sha256: str | None = None
    failure_fingerprint: str | None = None
    output_excerpt: str = Field(default="", max_length=8000)
    workspace_tampered: bool = False
    cleanup_failed: bool = False
    setup_status: CheckExecutionStatus | None = None
    setup_output_sha256: str | None = None

    @field_validator(
        "output_sha256",
        "failure_fingerprint",
        "setup_output_sha256",
    )
    @classmethod
    def validate_result_digest(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("Check result digests must be SHA-256.")
        return value


class VerificationCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    spec: VerificationCheckSpec
    baseline: CheckRunResult
    patched: CheckRunResult
    comparison: CheckComparison


class VerificationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    runner_version: str = "docker-allowlist-v1"
    verification_id: UUID
    approval_id: UUID
    proposal_digest: str
    repository: str
    base_commit_sha: str
    status: VerificationStatus
    checks: list[VerificationCheckResult] = Field(default_factory=list)
    original_failure_resolution: str
    original_failure_categories: list[str] = Field(default_factory=list)
    original_failure_check_ids: list[str] = Field(default_factory=list)
    regressions: list[str] = Field(default_factory=list)
    preexisting_failures: list[str] = Field(default_factory=list)
    unavailable_checks: list[str] = Field(default_factory=list)
    excluded_paths: list[str] = Field(default_factory=list)
    repository_intelligence_strategy: str | None = None
    source_tree_sha256: str | None = None
    error_category: str | None = None

    @field_validator("proposal_digest")
    @classmethod
    def validate_proposal_digest(cls, value: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("Invalid proposal digest.")
        return value

    @field_validator("base_commit_sha")
    @classmethod
    def validate_commit(cls, value: str) -> str:
        if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value):
            raise ValueError("Invalid verification commit SHA.")
        return value


class VerificationAuditRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verification_id: UUID
    request_digest: str
    report: VerificationReport
