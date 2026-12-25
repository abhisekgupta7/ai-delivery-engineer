import re
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CIEventName(str, Enum):
    WORKFLOW_RUN = "workflow_run"
    WORKFLOW_JOB = "workflow_job"
    CHECK_RUN = "check_run"
    CHECK_SUITE = "check_suite"


class CIFailureClass(str, Enum):
    BUILD = "build"
    CANCELLATION = "cancellation"
    DEPENDENCY = "dependency"
    INFRASTRUCTURE = "infrastructure"
    LINT = "lint"
    PERMISSION = "permission"
    TEST = "test"
    TIMEOUT = "timeout"
    TYPE_CHECK = "type_check"
    UNKNOWN = "unknown"


class CIEventDisposition(str, Enum):
    DIAGNOSE = "diagnose"
    IGNORE = "ignore"


class CIDiagnosisSeverity(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class CIWebhookEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_name: CIEventName
    action: str = Field(min_length=1, max_length=50)
    delivery_id: str = Field(min_length=1, max_length=128)
    repository_owner: str = Field(min_length=1, max_length=100)
    repository_name: str = Field(min_length=1, max_length=100)
    repository_id: int = Field(gt=0)
    installation_id: int = Field(gt=0)
    head_sha: str = Field(min_length=40, max_length=64)
    # Only set when the branch belongs to the repository itself, not a fork.
    head_branch: str | None = Field(default=None, max_length=255)
    conclusion: str | None = Field(default=None, max_length=50)
    run_id: int | None = Field(default=None, gt=0)
    job_id: int | None = Field(default=None, gt=0)
    check_run_id: int | None = Field(default=None, gt=0)
    check_suite_id: int | None = Field(default=None, gt=0)
    workflow_name: str | None = Field(default=None, max_length=300)
    check_name: str | None = Field(default=None, max_length=300)
    check_output: str = Field(default="", max_length=20_000)

    @field_validator("head_sha")
    @classmethod
    def validate_head_sha(cls, value: str) -> str:
        if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", value):
            raise ValueError("head_sha must be a full Git commit SHA.")
        return value.lower()

    @property
    def disposition(self) -> CIEventDisposition:
        terminal_actions = {
            CIEventName.WORKFLOW_RUN: "completed",
            CIEventName.WORKFLOW_JOB: "completed",
            CIEventName.CHECK_RUN: "completed",
            CIEventName.CHECK_SUITE: "completed",
        }
        failure_conclusions = {
            "action_required",
            "cancelled",
            "failure",
            "stale",
            "startup_failure",
            "timed_out",
        }
        if (
            self.action == terminal_actions[self.event_name]
            and self.conclusion in failure_conclusions
        ):
            return CIEventDisposition.DIAGNOSE
        return CIEventDisposition.IGNORE


class CIFailureSignal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: CIFailureClass
    rule_id: str
    evidence: str = Field(min_length=1, max_length=500)
    line: int | None = Field(default=None, ge=1)


class CIWorkflowStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    number: int | None = Field(default=None, ge=0)
    name: str = Field(min_length=1, max_length=300)
    conclusion: str | None = Field(default=None, max_length=50)


class CIJobEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=300)
    conclusion: str | None = Field(default=None, max_length=50)
    failed_steps: list[CIWorkflowStep] = Field(max_length=100)
    log_excerpt: str = Field(default="", max_length=100_000)
    log_truncated: bool = False
    log_fetch_status: str = Field(default="not_available", max_length=50)
    signals: list[CIFailureSignal] = Field(max_length=100)


class CIContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repository: str
    repository_id: int
    source_commit_sha: str
    event: CIWebhookEvent
    workflow_name: str | None = None
    workflow_run_id: int | None = None
    workflow_run_url: str | None = Field(default=None, max_length=2000)
    run_conclusion: str | None = None
    failures: list[CIJobEvidence] = Field(max_length=100)
    check_name: str | None = None
    check_output: str = Field(default="", max_length=20_000)
    repository_index_summary: dict[str, int]
    dependency_graph_summary: dict[str, int]
    repository_intelligence_strategy: str


class CIDiagnosisFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=5, max_length=180)
    failure_class: CIFailureClass
    severity: CIDiagnosisSeverity
    confidence: float = Field(ge=0, le=1)
    job_id: str = Field(min_length=1, max_length=100)
    step_name: str | None = Field(default=None, max_length=300)
    root_cause: str = Field(min_length=10, max_length=3000)
    evidence: str = Field(min_length=1, max_length=1000)
    recommendations: list[str] = Field(min_length=1, max_length=10)


class CIDiagnosisDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=10, max_length=3000)
    findings: list[CIDiagnosisFinding] = Field(max_length=50)


class CIDiagnosisValidationStats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    generated: int
    accepted: int
    rejected: int
    rejected_reasons: dict[str, int] = Field(default_factory=dict)


class CIDiagnosisReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    repository: str
    event_name: CIEventName
    delivery_id: str
    workflow_name: str | None = None
    workflow_run_id: int | None = None
    source_commit_sha: str
    summary: str
    findings: list[CIDiagnosisFinding]
    deterministic_failure_classes: list[CIFailureClass]
    validation: CIDiagnosisValidationStats
    repository_intelligence_strategy: str
