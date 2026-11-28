from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CodeQualityCategory(str, Enum):
    CORRECTNESS = "correctness"
    COMPLEXITY = "complexity"
    DEAD_CODE = "dead_code"
    DUPLICATION = "duplication"
    ERROR_HANDLING = "error_handling"
    MAINTAINABILITY = "maintainability"
    PERFORMANCE = "performance"
    PLACEHOLDER = "placeholder"
    RELIABILITY = "reliability"
    SECURITY = "security"
    TESTING = "testing"


class CodeQualitySeverity(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class FindingSource(str, Enum):
    STATIC = "static"
    SEMANTIC = "semantic"


class CodeQualityFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=5, max_length=160)
    category: CodeQualityCategory
    severity: CodeQualitySeverity
    confidence: float = Field(ge=0, le=1)
    file_path: str = Field(min_length=1, max_length=500)
    line: int = Field(ge=1)
    evidence: str = Field(min_length=1, max_length=1000)
    explanation: str = Field(min_length=10, max_length=3000)
    recommendation: str = Field(min_length=5, max_length=2000)
    source: FindingSource
    rule_id: str | None = Field(default=None, max_length=100)

    @field_validator("file_path")
    @classmethod
    def validate_file_path(cls, value: str) -> str:
        value = value.replace("\\", "/").strip()
        if value.startswith("/") or ".." in value.split("/"):
            raise ValueError("Invalid repository-relative file path.")
        return value


class CodeQualityDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=10, max_length=3000)
    findings: list[CodeQualityFinding] = Field(max_length=100)


class CodeQualityValidationStats(BaseModel):
    generated: int
    accepted: int
    rejected: int
    rejected_reasons: dict[str, int] = Field(default_factory=dict)


class StaticQualityAnalysis(BaseModel):
    model_config = ConfigDict(extra="forbid")

    findings: list[CodeQualityFinding]
    metrics: dict[str, int]
    source_commit_sha: str | None = None


class CodeQualityReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0"
    repository: str
    pull_request_number: int
    head_sha: str
    summary: str
    findings: list[CodeQualityFinding]
    static_findings: int
    semantic_findings: int
    validation: CodeQualityValidationStats
    static_metrics: dict[str, int]
