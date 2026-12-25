import re
from enum import Enum
from uuid import UUID, uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.modules.ci.redaction import redact_secrets
from app.modules.ci.schemas import CIDiagnosisReport
from app.modules.reviews.schemas import ReviewReport

_COMMIT_SHA = re.compile(r"(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z")
_GIT_BLOB_SHA = re.compile(r"[0-9a-fA-F]{40}\Z")
FIX_BRANCH_PREFIX = "ai-fix/"
_WINDOWS_RESERVED_NAMES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{number}" for number in range(1, 10)),
    *(f"lpt{number}" for number in range(1, 10)),
}
_RESTRICTED_BASENAMES = {
    ".npmrc",
    ".pypirc",
    "credentials",
    "id_ed25519",
    "id_rsa",
}
_RESTRICTED_SUFFIXES = {".jks", ".key", ".keystore", ".pem", ".p12", ".pfx"}


def validate_repository_path(value: str) -> str:
    if (
        not value
        or value.startswith("/")
        or "\\" in value
        or "\x00" in value
        or ":" in value
        or value.startswith("//")
    ):
        raise ValueError("Invalid repository-relative path.")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Invalid repository-relative path.")
    if any(
        part.endswith((" ", "."))
        or part.split(".", 1)[0].casefold() in _WINDOWS_RESERVED_NAMES
        or any(ord(char) < 32 or ord(char) == 127 for char in part)
        for part in parts
    ):
        raise ValueError("Invalid repository-relative path.")
    if redact_secrets(value) != value:
        raise ValueError("Repository path contains secret-like data.")
    if parts[0].casefold() == ".git":
        raise ValueError("Git metadata paths are not eligible for repair.")
    return value


def validate_repairable_path(value: str) -> str:
    validate_repository_path(value)
    parts = tuple(part.casefold() for part in value.split("/"))
    basename = parts[-1]
    if (
        basename in _RESTRICTED_BASENAMES
        or basename.startswith(".env")
        or basename.endswith(tuple(_RESTRICTED_SUFFIXES))
        or "secrets" in parts
        or parts[:2] == (".github", "workflows")
    ):
        raise ValueError("Repository path is restricted from repair.")
    return value


def validate_target_ref(value: str) -> str:
    if (
        not value
        or len(value) > 255
        or value.startswith("/")
        or value.endswith("/")
        or value.endswith(".")
        or "//" in value
        or ".." in value
        or "@{" in value
        or value.endswith(".lock")
        or any(char in value for char in " ~^:?*[\\")
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ValueError("Invalid Git reference.")
    if redact_secrets(value) != value:
        raise ValueError("Git reference contains secret-like data.")
    return value


def validate_repository_name(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", value):
        raise ValueError("Repository must be formatted as owner/name.")
    if redact_secrets(value) != value:
        raise ValueError("Repository identifier contains secret-like data.")
    return value


class RepairApprovalKind(str, Enum):
    APPLY_PATCH = "apply_patch"
    PUBLISH_GITHUB_PR = "publish_github_pr"


class RepairWorkflowInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: str | None = Field(default=None, max_length=36)
    owner: str = Field(min_length=1, max_length=100)
    repo: str = Field(min_length=1, max_length=100)
    target_ref: str = Field(min_length=1, max_length=255)
    review_report: ReviewReport | None = None
    ci_report: CIDiagnosisReport | None = None

    @field_validator("owner", "repo")
    @classmethod
    def validate_github_name(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", value):
            raise ValueError("Invalid GitHub owner or repository name.")
        if redact_secrets(value) != value:
            raise ValueError("GitHub identifier contains secret-like data.")
        return value

    @field_validator("target_ref")
    @classmethod
    def validate_ref(cls, value: str) -> str:
        return validate_target_ref(value)

    @model_validator(mode="after")
    def validate_sources(self):
        if self.review_report is None and self.ci_report is None:
            raise ValueError("At least one validated report is required.")

        repository = f"{self.owner}/{self.repo}".casefold()
        commits: set[str] = set()
        if self.review_report is not None:
            report = self.review_report
            if report.repository.casefold() != repository:
                raise ValueError("PR review report repository mismatch.")
            if not _COMMIT_SHA.fullmatch(report.head_sha):
                raise ValueError("PR review report has an invalid commit SHA.")
            if report.status != "completed":
                raise ValueError("PR review report is not complete.")
            if not report.findings:
                raise ValueError("PR review report contains no findings.")
            if report.findings_accepted != len(report.findings):
                raise ValueError(
                    "PR review report findings are not fully validated."
                )
            for finding in report.findings:
                validate_repairable_path(finding.file_path)
            commits.add(report.head_sha.lower())

        if self.ci_report is not None:
            report = self.ci_report
            if report.repository.casefold() != repository:
                raise ValueError("CI diagnosis report repository mismatch.")
            if not _COMMIT_SHA.fullmatch(report.source_commit_sha):
                raise ValueError("CI diagnosis report has an invalid commit SHA.")
            if not report.findings:
                raise ValueError("CI diagnosis report contains no findings.")
            if report.validation.accepted != len(report.findings):
                raise ValueError(
                    "CI diagnosis report findings are not fully validated."
                )
            if any(
                finding.failure_class
                not in report.deterministic_failure_classes
                for finding in report.findings
            ):
                raise ValueError(
                    "CI diagnosis report contains an unsupported finding."
                )
            commits.add(report.source_commit_sha.lower())

        if len(commits) != 1:
            raise ValueError("Repair reports must refer to the same commit.")
        return self

    @property
    def source_commit_sha(self) -> str:
        if self.review_report is not None:
            return self.review_report.head_sha.lower()
        if self.ci_report is not None:
            return self.ci_report.source_commit_sha.lower()
        raise ValueError("Repair request has no source report.")


class RepairPlanItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str = Field(min_length=1, max_length=500)
    source_refs: list[str] = Field(min_length=1, max_length=20)
    rationale: str = Field(min_length=10, max_length=2000)

    @field_validator("file_path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        return validate_repairable_path(value)


class RepairPlanDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=10, max_length=3000)
    changes: list[RepairPlanItem] = Field(min_length=1, max_length=5)


class RepairPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_id: UUID = Field(default_factory=uuid4)
    repository: str
    target_ref: str
    base_commit_sha: str
    summary: str = Field(min_length=10, max_length=3000)
    changes: list[RepairPlanItem] = Field(min_length=1, max_length=5)

    @field_validator("repository")
    @classmethod
    def validate_repository(cls, value: str) -> str:
        return validate_repository_name(value)

    @field_validator("target_ref")
    @classmethod
    def validate_ref(cls, value: str) -> str:
        return validate_target_ref(value)

    @field_validator("base_commit_sha")
    @classmethod
    def validate_commit(cls, value: str) -> str:
        if not _COMMIT_SHA.fullmatch(value):
            raise ValueError("Invalid base commit SHA.")
        return value.lower()


class ProposedFileContent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str = Field(min_length=1, max_length=500)
    content: str = Field(max_length=1_048_576)

    @field_validator("file_path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        return validate_repairable_path(value)


class PatchContentDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=10, max_length=3000)
    files: list[ProposedFileContent] = Field(min_length=1, max_length=5)


class PatchFileChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_path: str = Field(min_length=1, max_length=500)
    base_file_sha: str = Field(min_length=40, max_length=40)
    proposed_content: str = Field(max_length=1_048_576)
    unified_diff: str = Field(min_length=1, max_length=2_500_000)

    @field_validator("file_path")
    @classmethod
    def validate_path(cls, value: str) -> str:
        return validate_repairable_path(value)

    @field_validator("base_file_sha")
    @classmethod
    def validate_blob_sha(cls, value: str) -> str:
        if not _GIT_BLOB_SHA.fullmatch(value):
            raise ValueError("Invalid base file SHA.")
        return value.lower()


class PatchProposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_id: UUID = Field(default_factory=uuid4)
    repository: str
    target_ref: str
    base_commit_sha: str
    plan_digest: str = Field(min_length=64, max_length=64)
    patch_digest: str = Field(min_length=64, max_length=64)
    summary: str = Field(min_length=10, max_length=3000)
    files: list[PatchFileChange] = Field(min_length=1, max_length=5)

    @field_validator("repository")
    @classmethod
    def validate_repository(cls, value: str) -> str:
        return validate_repository_name(value)

    @field_validator("target_ref")
    @classmethod
    def validate_ref(cls, value: str) -> str:
        return validate_target_ref(value)

    @field_validator("base_commit_sha")
    @classmethod
    def validate_commit(cls, value: str) -> str:
        if not _COMMIT_SHA.fullmatch(value):
            raise ValueError("Invalid base commit SHA.")
        return value.lower()

    @field_validator("plan_digest", "patch_digest")
    @classmethod
    def validate_digest(cls, value: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("Digest must be a lowercase SHA-256.")
        return value


class RepairProposalBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: RepairPlan
    proposal: PatchProposal
    repository_intelligence_strategy: str


class RepairApplicationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_digest: str
    status: str
    workspace_id: str | None = None
    workspace_path: str | None = None
    changed_paths: list[str] = Field(default_factory=list)


class PublishedFix(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proposal_digest: str
    branch: str
    target_ref: str
    pull_number: int
    url: str
    created: bool


class RepairApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approval_id: UUID
    proposal_digest: str
    approval_kind: RepairApprovalKind
    repository: str
    base_commit_sha: str
    approved_by: str = Field(min_length=1, max_length=255)

    @field_validator("proposal_digest")
    @classmethod
    def validate_proposal_digest(cls, value: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{64}", value):
            raise ValueError("Invalid proposal digest.")
        return value

    @field_validator("base_commit_sha")
    @classmethod
    def validate_approval_commit(cls, value: str) -> str:
        if not _COMMIT_SHA.fullmatch(value):
            raise ValueError("Invalid approval commit SHA.")
        return value.lower()
