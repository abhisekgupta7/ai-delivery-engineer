import re
from datetime import datetime
from enum import Enum
from typing import Literal
from uuid import UUID, uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.modules.ci.redaction import redact_secrets
from app.modules.ci.schemas import (
    CIDiagnosisReport,
    CIEventDisposition,
    CIWebhookEvent,
)
from app.modules.code_quality.schemas import CodeQualityReport
from app.modules.repairs.schemas import (
    PatchProposal,
    RepairPlan,
)
from app.modules.reviews.schemas import ReviewReport
from app.modules.verification.schemas import (
    VerificationReport,
    VerificationRequest,
)
from app.modules.repairs.validation import verify_patch_proposal


class DeliveryStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELLED = "cancelled"


class SpecialistStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    SKIPPED = "skipped"
    AWAITING_APPROVAL = "awaiting_approval"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


class ApprovalTransition(str, Enum):
    NOT_REQUESTED = "not_requested"
    AWAITING_APPLY_PATCH = "awaiting_apply_patch"
    APPROVED_PATCH_APPLIED = "approved_patch_applied"
    APPROVED_PATCH_APPLICATION_FAILED = "approved_patch_application_failed"
    VERIFICATION_COMPLETED = "verification_completed"


class DeliveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    delivery_id: UUID = Field(default_factory=uuid4)
    organization_id: str | None = Field(default=None, max_length=36)
    owner: str = Field(min_length=1, max_length=100)
    repo: str = Field(min_length=1, max_length=100)
    installation_id: int = Field(gt=0)
    source_commit_sha: str = Field(min_length=40, max_length=64)
    pull_number: int | None = Field(default=None, ge=1)
    ci_event: CIWebhookEvent | None = None
    run_review: bool = False
    run_code_quality: bool = False
    run_repair: bool = False
    target_ref: str | None = Field(default=None, max_length=255)
    approved_proposal: PatchProposal | None = None
    apply_approval_id: UUID | None = None
    apply_approved_patch: bool = False
    verification_request: VerificationRequest | None = None

    @field_validator("owner", "repo")
    @classmethod
    def validate_github_name(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", value):
            raise ValueError("Invalid GitHub owner or repository name.")
        return value

    @field_validator("source_commit_sha")
    @classmethod
    def validate_commit(cls, value: str) -> str:
        if not re.fullmatch(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})", value):
            raise ValueError("A full source commit SHA is required.")
        return value.lower()

    @model_validator(mode="after")
    def validate_delivery_scope(self):
        repository = f"{self.owner}/{self.repo}".casefold()
        if self.ci_event is not None:
            if (
                f"{self.ci_event.repository_owner}/"
                f"{self.ci_event.repository_name}"
            ).casefold() != repository:
                raise ValueError("CI event repository does not match delivery.")
            if self.ci_event.head_sha != self.source_commit_sha:
                raise ValueError("CI event commit does not match delivery.")
            if self.ci_event.installation_id != self.installation_id:
                raise ValueError("CI event installation does not match delivery.")
            if self.ci_event.disposition != CIEventDisposition.DIAGNOSE:
                raise ValueError(
                    "Only terminal failing CI events can start diagnosis."
                )
            redacted_output = redact_secrets(self.ci_event.check_output)
            if redacted_output != self.ci_event.check_output:
                self.ci_event = self.ci_event.model_copy(update={
                    "check_output": redacted_output,
                })
        if (self.run_review or self.run_code_quality) and (
            self.pull_number is None
        ):
            raise ValueError("PR workflows require a pull request number.")
        if self.run_repair and not (
            self.run_review or self.ci_event is not None
        ):
            raise ValueError(
                "Repair planning requires PR review or CI diagnosis input."
            )
        if self.run_repair and self.target_ref is None:
            raise ValueError("Repair planning requires a target ref.")
        if self.run_repair and self.apply_approved_patch:
            raise ValueError(
                "Plan a repair and apply an existing approved patch in "
                "separate delivery jobs."
            )
        if (
            self.approved_proposal is None
        ) != (self.apply_approval_id is None):
            raise ValueError(
                "An approved proposal and its approval ID must be supplied together."
            )
        if self.apply_approved_patch and self.approved_proposal is None:
            raise ValueError(
                "Patch application requires a persisted approved proposal."
            )
        proposal = self.approved_proposal
        verification = self.verification_request
        if proposal is not None:
            verify_patch_proposal(proposal)
            if proposal.repository.casefold() != repository:
                raise ValueError("Approved proposal repository mismatch.")
            if proposal.base_commit_sha != self.source_commit_sha:
                raise ValueError("Approved proposal commit mismatch.")
        if verification is not None:
            if verification.proposal.repository.casefold() != repository:
                raise ValueError("Verification repository mismatch.")
            if verification.proposal.base_commit_sha != self.source_commit_sha:
                raise ValueError("Verification commit mismatch.")
            if proposal is not None and (
                verification.proposal.patch_digest != proposal.patch_digest
            ):
                raise ValueError("Verification proposal does not match.")
            if self.apply_approval_id is not None and (
                verification.approval_id != self.apply_approval_id
            ):
                raise ValueError("Verification approval ID does not match.")
        if not any((
            self.run_review,
            self.run_code_quality,
            self.ci_event is not None,
            self.run_repair,
            self.apply_approved_patch,
            verification is not None,
        )):
            raise ValueError("Delivery request contains no workflow.")
        return self

    @property
    def repository(self) -> str:
        return f"{self.owner}/{self.repo}"


class SpecialistOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: SpecialistStatus
    attempts: int = Field(default=1, ge=0)
    duration_ms: int = Field(default=0, ge=0)
    source_commit_sha: str | None = None
    error_category: str | None = Field(default=None, max_length=120)
    message: str | None = Field(default=None, max_length=2000)


class DeliveryReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    delivery_id: UUID
    repository: str
    source_commit_sha: str
    status: DeliveryStatus
    created_at: datetime
    completed_at: datetime | None = None
    outcomes: dict[str, SpecialistOutcome] = Field(default_factory=dict)
    review_report: ReviewReport | None = None
    code_quality_report: CodeQualityReport | None = None
    ci_report: CIDiagnosisReport | None = None
    repair_plan: RepairPlan | None = None
    patch_proposal: PatchProposal | None = None
    verification_report: VerificationReport | None = None
    required_approvals: list[str] = Field(default_factory=list)
    approval_transition: ApprovalTransition = ApprovalTransition.NOT_REQUESTED
    failure_details: list[SpecialistOutcome] = Field(default_factory=list)
    notification_status: str = "pending"

    @field_validator("source_commit_sha")
    @classmethod
    def validate_report_commit(cls, value: str) -> str:
        if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value):
            raise ValueError("Invalid delivery report commit SHA.")
        return value

    @model_validator(mode="after")
    def validate_report_consistency(self):
        expected = self.source_commit_sha
        for report in (
            self.review_report,
            self.code_quality_report,
            self.ci_report,
            self.verification_report,
        ):
            if report is None:
                continue
            source_sha = (
                report.head_sha
                if isinstance(report, (ReviewReport, CodeQualityReport))
                else report.source_commit_sha
                if isinstance(report, CIDiagnosisReport)
                else report.base_commit_sha
            )
            if source_sha.lower() != expected:
                raise ValueError("Specialist report commit mismatch.")
        if (
            self.patch_proposal is not None
            and self.patch_proposal.base_commit_sha != expected
        ):
            raise ValueError("Repair proposal commit mismatch.")
        return self


class DeliveryJobSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: UUID
    status: DeliveryStatus
    repository: str
    pull_number: int | None = None
    target_ref: str | None = None
    source_commit_sha: str
    trigger: Literal["pull_request", "ci_failure"]
    findings: int = Field(ge=0)
    has_proposed_fix: bool
    created_at: datetime


class DeliveryJob(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: UUID
    idempotency_key: str
    request_digest: str
    status: DeliveryStatus
    attempts: int = Field(ge=0)
    cancel_requested: bool = False
    report: DeliveryReport | None = None
    last_error_category: str | None = None
    created_at: datetime
    updated_at: datetime
