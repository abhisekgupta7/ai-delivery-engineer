
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class FindingSeverity(str, Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class FindingCategory(str, Enum):
    CORRECTNESS = "correctness"
    SECURITY = "security"
    PERFORMANCE = "performance"
    RELIABILITY = "reliability"
    MAINTAINABILITY = "maintainability"
    TESTING = "testing"


class ReviewFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=5, max_length=160)
    severity: FindingSeverity
    category: FindingCategory
    confidence: float = Field(ge=0, le=1)

    file_path: str = Field(min_length=1, max_length=500)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)

    # Exact source-code excerpt from the changed line.
    evidence: str = Field(min_length=1, max_length=1000)

    explanation: str = Field(min_length=10, max_length=3000)
    recommendation: str = Field(min_length=5, max_length=2000)

    @field_validator("file_path")
    @classmethod
    def validate_file_path(cls, value: str) -> str:
        value = value.replace("\\", "/").strip()

        if value.startswith("/") or ".." in value.split("/"):
            raise ValueError("Invalid repository-relative file path.")

        return value

    @field_validator("line_end")
    @classmethod
    def validate_line_range(cls, value: int, info):
        start = info.data.get("line_start")
        if start is not None and value < start:
            raise ValueError("line_end cannot be before line_start.")
        return value


class ReviewDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=10, max_length=3000)
    findings: list[ReviewFinding] = Field(max_length=100)


class ReviewReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    repository: str
    pull_request_number: int
    head_sha: str

    summary: str
    findings: list[ReviewFinding]

    findings_generated: int
    findings_accepted: int
    findings_rejected: int

    status: str = "completed"


class ValidationStats(BaseModel):
    generated: int
    accepted: int
    rejected: int
    rejected_reasons: dict[str, int] = Field(default_factory=dict)
