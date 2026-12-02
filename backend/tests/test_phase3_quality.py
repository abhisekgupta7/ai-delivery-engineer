import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.agents.code_quality import validator as quality_validator
from app.api.v1 import quality as quality_api
from app.modules.platform_auth.schemas import OrganizationContext, OrganizationRole
from app.integrations.gemini.client import GeminiAPIError, GeminiClient
from app.main import app
from app.modules.code_quality.analyzer import analyze_code_quality
from app.modules.code_quality.evaluation import evaluate_code_quality_findings
from app.modules.code_quality.schemas import (
    CodeQualityCategory,
    CodeQualityDraft,
    CodeQualityFinding,
    CodeQualitySeverity,
    FindingSource,
)
from app.modules.evaluation.metrics import calculate_finding_metrics
from app.modules.pull_requests.diff_utils import extract_added_lines
from app.modules.pull_requests.context_builder import (
    _build_static_analysis_context,
)
from app.modules.reviews.evaluation import evaluate_review_findings
from app.modules.reviews.schemas import (
    FindingCategory,
    FindingSeverity,
    ReviewFinding,
)
from app.modules.reviews.schemas import ReviewDraft
from app.workflows import code_quality
from app.workflows.base import RetryPolicy, WorkflowStatus

EVALUATION_DIR = Path(__file__).parent.parent / "evaluation"


def test_quality_api_route_is_registered():
    assert any(
        route.path == "/api/v1/quality/run"
        and "POST" in route.methods
        for route in app.routes
    )


def _read_fixture(name):
    with (EVALUATION_DIR / name).open(encoding="utf-8") as fixture_file:
        return json.load(fixture_file)


def _finding_keys(findings):
    return {
        (finding.category.value, finding.file_path, finding.line)
        for finding in findings
    }


def test_code_quality_labeled_fixtures_match_static_analysis():
    cases = _read_fixture("code_quality_cases.json")
    expected = set()
    predicted = []

    for case in cases:
        expected.update(
            (
                finding["category"],
                finding["file_path"],
                finding["line"],
            )
            for finding in case["expected_findings"]
        )
        predicted.extend(
            analyze_code_quality(case["context"]).findings
        )

    metrics = evaluate_code_quality_findings(expected, predicted)
    assert metrics.true_positives == 5
    assert metrics.false_positives == 0
    assert metrics.false_negatives == 0
    assert metrics.precision == metrics.recall == metrics.f1 == 1


def test_pr_context_exposes_commit_keyed_static_repository_evidence():
    intelligence = SimpleNamespace(
        index={
            "files": [{
                "path": "src/module.py",
                "language": "python",
                "parse_status": "clean",
                "syntax_diagnostics": [],
            }]
        },
        graph={
            "nodes": {
                "src/module.py": {
                    "node_type": "source",
                    "dependencies": [{
                        "source": ".missing",
                        "status": "unresolved",
                        "line": 1,
                    }],
                }
            },
            "summary": {
                "unsupported_source_files": 2,
                "unresolved_imports": 1,
            },
        },
        source_commit_sha="commit-123",
        strategy="full",
    )
    evidence = _build_static_analysis_context(
        intelligence,
        ["src/module.py"],
    )
    assert evidence["source_commit_sha"] == "commit-123"
    assert evidence["files"][0]["dependencies"][0]["status"] == "unresolved"
    assert evidence["unsupported_source_file_count"] == 2


def test_review_fixtures_have_added_line_labels_and_metrics():
    cases = _read_fixture("pr_review_cases.json")
    assert len(cases) >= 3
    for case in cases:
        changed_files = {
            file["filename"]: file
            for file in case["changed_files"]
        }
        for expected in case["expected_findings"]:
            file = changed_files[expected["file_path"]]
            assert expected["line"] in extract_added_lines(file["patch"])

    metrics = calculate_finding_metrics(
        [
            ("correctness", "src/a.py", 2),
            ("security", "src/b.py", 4),
        ],
        [
            ("correctness", "src/a.py", 2),
            ("security", "src/b.py", 3),
        ],
    )
    assert metrics.true_positives == 1
    assert metrics.false_positives == 1
    assert metrics.false_negatives == 1
    assert metrics.f1 == 0.5


def test_review_evaluator_maps_review_schema_fields():
    finding = ReviewFinding(
        title="Possible division by zero",
        severity=FindingSeverity.MEDIUM,
        category=FindingCategory.CORRECTNESS,
        confidence=0.9,
        file_path="src/calc.py",
        line_start=2,
        line_end=2,
        evidence="return total / count",
        explanation="A zero count raises ZeroDivisionError.",
        recommendation="Guard the count before dividing.",
    )
    metrics = evaluate_review_findings(
        [("correctness", "src/calc.py", 2)],
        [finding],
    )
    assert metrics.f1 == 1


def test_code_quality_schema_rejects_invalid_confidence_and_path():
    with pytest.raises(ValidationError):
        CodeQualityFinding(
            title="Invalid finding",
            category=CodeQualityCategory.CORRECTNESS,
            severity=CodeQualitySeverity.HIGH,
            confidence=1.1,
            file_path="../secret.py",
            line=1,
            evidence="x",
            explanation="A malformed finding should fail validation.",
            recommendation="Use a valid path and confidence.",
            source=FindingSource.SEMANTIC,
        )


def test_quality_validator_rejects_stale_lines_and_mismatched_evidence():
    context = {
        "changed_files": [{
            "filename": "src/value.py",
            "status": "modified",
            "patch": "@@ -1 +1 @@\n-old_value = 1\n+new_value = 1",
        }]
    }
    draft = CodeQualityDraft(
        summary="Two candidate code quality findings.",
        findings=[
            CodeQualityFinding(
                title="Stale line",
                category=CodeQualityCategory.CORRECTNESS,
                severity=CodeQualitySeverity.MEDIUM,
                confidence=0.95,
                file_path="src/value.py",
                line=1,
                evidence="old_value = 1",
                explanation="The evidence is not present in the added line.",
                recommendation="Use evidence from the added source line.",
                source=FindingSource.SEMANTIC,
            ),
            CodeQualityFinding(
                title="Unchanged line",
                category=CodeQualityCategory.MAINTAINABILITY,
                severity=CodeQualitySeverity.LOW,
                confidence=0.95,
                file_path="src/value.py",
                line=2,
                evidence="new_value = 1",
                explanation="This line is outside the added diff range.",
                recommendation="Report only changed lines.",
                source=FindingSource.SEMANTIC,
            ),
        ],
    )
    validated, stats = quality_validator.validate_quality_findings(
        draft,
        context,
        min_confidence=0,
    )
    assert validated.findings == []
    assert stats.rejected == 2
    assert stats.rejected_reasons == {
        "evidence_does_not_match_source": 1,
        "line_not_added_in_diff": 1,
    }


@pytest.mark.asyncio
async def test_generic_gemini_structured_output_rejects_malformed_result():
    class MalformedModel:
        async def ainvoke(self, prompt, *, config=None):
            del prompt, config
            return {"summary": "short"}

    class Model:
        def with_structured_output(self, schema):
            return MalformedModel()

    client = GeminiClient.__new__(GeminiClient)
    client._model = Model()
    with pytest.raises(GeminiAPIError):
        await client.generate_structured("prompt", CodeQualityDraft)


@pytest.mark.asyncio
async def test_generic_gemini_client_preserves_review_draft_output():
    class ReviewModel:
        async def ainvoke(self, prompt, *, config=None):
            del prompt, config
            return {
                "summary": "No actionable defects were identified.",
                "findings": [],
            }

    client = GeminiClient.__new__(GeminiClient)
    client._structured_model = ReviewModel()
    draft = await client.generate_review("prompt")
    assert isinstance(draft, ReviewDraft)
    assert draft.findings == []


@pytest.mark.asyncio
async def test_code_quality_graph_completes_without_live_provider(monkeypatch):
    context = _read_fixture("code_quality_cases.json")[1]["context"]
    context["repository"] = {"full_name": "example/repo"}
    context["pull_request"].update({
        "number": 7,
        "title": "Add worker",
        "description": "",
        "base_sha": "base",
    })
    context["dependency_analysis"] = {"commit_sha": "fixture-placeholder"}

    async def build_context(**kwargs):
        return context

    class FakeGeminiClient:
        async def generate_structured(self, prompt, schema):
            assert schema is CodeQualityDraft
            assert "Unresolved implementation placeholder" in prompt
            return CodeQualityDraft(
                summary="The changed code has a pending TODO marker.",
                findings=[],
            )

        async def close(self):
            return None

    monkeypatch.setattr(
        code_quality,
        "build_pull_request_context",
        build_context,
    )
    monkeypatch.setattr(code_quality, "GeminiClient", FakeGeminiClient)
    state = await code_quality.run_code_quality_graph(
        github=object(),
        owner="example",
        repo="repo",
        pull_number=7,
        retry_policy=RetryPolicy(
            max_attempts=1,
            timeout_seconds=1,
            backoff_seconds=0,
        ),
    )
    assert state.status == WorkflowStatus.COMPLETED, state.error
    assert state.report is not None
    assert state.report.head_sha == "fixture-placeholder"
    assert state.report.static_findings == 1
    assert state.report.semantic_findings == 0
    assert state.report.findings[0].source == FindingSource.STATIC


@pytest.mark.asyncio
async def test_code_quality_graph_reports_context_failure(monkeypatch):
    async def build_context(**kwargs):
        raise ValueError("fixture context failure")

    monkeypatch.setattr(
        code_quality,
        "build_pull_request_context",
        build_context,
    )
    state = await code_quality.run_code_quality_graph(
        github=object(),
        owner="example",
        repo="repo",
        pull_number=7,
        retry_policy=RetryPolicy(
            max_attempts=1,
            timeout_seconds=1,
            backoff_seconds=0,
        ),
    )
    assert state.status == WorkflowStatus.FAILED
    assert state.error is not None
    assert state.error.category == "ValueError"


@pytest.mark.asyncio
async def test_code_quality_graph_reports_context_timeout(monkeypatch):
    async def build_context(**kwargs):
        await asyncio.sleep(0.05)

    monkeypatch.setattr(
        code_quality,
        "build_pull_request_context",
        build_context,
    )
    state = await code_quality.run_code_quality_graph(
        github=object(),
        owner="example",
        repo="repo",
        pull_number=7,
        retry_policy=RetryPolicy(
            max_attempts=1,
            timeout_seconds=0.001,
            backoff_seconds=0,
        ),
    )
    assert state.status == WorkflowStatus.TIMED_OUT
    assert state.error is not None
    assert state.error.category == "timeout"


@pytest.mark.asyncio
async def test_code_quality_graph_rejects_mixed_commit_evidence(monkeypatch):
    context = _read_fixture("code_quality_cases.json")[4]["context"]
    context["repository"] = {"full_name": "example/repo"}
    context["pull_request"].update({
        "number": 7,
        "title": "Clean helper",
        "description": "",
        "base_sha": "base",
    })
    context["static_analysis"] = {
        "source_commit_sha": "different-commit",
        "files": [],
    }

    async def build_context(**kwargs):
        return context

    monkeypatch.setattr(
        code_quality,
        "build_pull_request_context",
        build_context,
    )
    state = await code_quality.run_code_quality_graph(
        github=object(),
        owner="example",
        repo="repo",
        pull_number=7,
    )
    assert state.status == WorkflowStatus.FAILED
    assert state.error is not None
    assert state.error.category == "static_analysis"


@pytest.mark.asyncio
async def test_code_quality_graph_retries_transient_model_failure(monkeypatch):
    context = _read_fixture("code_quality_cases.json")[4]["context"]
    context["repository"] = {"full_name": "example/repo"}
    context["pull_request"].update({
        "number": 7,
        "title": "Clean helper",
        "description": "",
        "base_sha": "base",
    })
    attempts = 0

    async def build_context(**kwargs):
        return context

    class FakeGeminiClient:
        async def generate_structured(self, prompt, schema):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ValueError("transient provider failure")
            return CodeQualityDraft(
                summary="No actionable quality issue was identified.",
                findings=[],
            )

        async def close(self):
            return None

    monkeypatch.setattr(
        code_quality,
        "build_pull_request_context",
        build_context,
    )
    monkeypatch.setattr(code_quality, "GeminiClient", FakeGeminiClient)
    state = await code_quality.run_code_quality_graph(
        github=object(),
        owner="example",
        repo="repo",
        pull_number=7,
        retry_policy=RetryPolicy(
            max_attempts=2,
            timeout_seconds=1,
            backoff_seconds=0,
        ),
    )
    assert state.status == WorkflowStatus.COMPLETED, state.error
    assert attempts == 2


@pytest.mark.asyncio
async def test_code_quality_graph_reports_model_initialization_failure(monkeypatch):
    context = _read_fixture("code_quality_cases.json")[4]["context"]
    context["repository"] = {"full_name": "example/repo"}
    context["pull_request"].update({
        "number": 7,
        "title": "Clean helper",
        "description": "",
        "base_sha": "base",
    })

    async def build_context(**kwargs):
        return context

    def create_client():
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    monkeypatch.setattr(
        code_quality,
        "build_pull_request_context",
        build_context,
    )
    monkeypatch.setattr(code_quality, "GeminiClient", create_client)
    state = await code_quality.run_code_quality_graph(
        github=object(),
        owner="example",
        repo="repo",
        pull_number=7,
        retry_policy=RetryPolicy(
            max_attempts=1,
            timeout_seconds=1,
            backoff_seconds=0,
        ),
    )
    assert state.status == WorkflowStatus.FAILED
    assert state.error is not None
    assert state.error.category == "RuntimeError"


@pytest.mark.asyncio
async def test_code_quality_graph_times_out_model_invocation(monkeypatch):
    context = _read_fixture("code_quality_cases.json")[4]["context"]
    context["repository"] = {"full_name": "example/repo"}
    context["pull_request"].update({
        "number": 7,
        "title": "Clean helper",
        "description": "",
        "base_sha": "base",
    })

    async def build_context(**kwargs):
        return context

    class SlowGeminiClient:
        async def generate_structured(self, prompt, schema):
            await asyncio.sleep(0.05)

        async def close(self):
            return None

    monkeypatch.setattr(
        code_quality,
        "build_pull_request_context",
        build_context,
    )
    monkeypatch.setattr(code_quality, "GeminiClient", SlowGeminiClient)
    state = await code_quality.run_code_quality_graph(
        github=object(),
        owner="example",
        repo="repo",
        pull_number=7,
        retry_policy=RetryPolicy(
            max_attempts=1,
            timeout_seconds=0.005,
            backoff_seconds=0,
        ),
    )
    assert state.status == WorkflowStatus.TIMED_OUT
    assert state.error is not None
    assert state.error.category == "timeout"


@pytest.mark.asyncio
async def test_quality_api_is_authenticated_and_has_no_publish_action(monkeypatch):
    class FakeGitHub:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return None

    class FakeReport:
        def model_dump(self, mode=None):
            return {"head_sha": "head"}

    monkeypatch.setattr(
        quality_api,
        "settings",
        SimpleNamespace(
            code_quality_enabled=True,
        ),
    )
    monkeypatch.setattr(
        quality_api,
        "get_platform_store",
        lambda: SimpleNamespace(
            require_repository=lambda organization_id, repository: 2,
        ),
    )
    monkeypatch.setattr(
        quality_api,
        "get_installation_access_token",
        lambda installation_id: asyncio.sleep(0, result={"token": "gh-token"}),
    )
    monkeypatch.setattr(
        quality_api,
        "GitHubClient",
        lambda access_token: FakeGitHub(),
    )
    monkeypatch.setattr(
        quality_api,
        "analyze_pull_request_quality",
        lambda **kwargs: asyncio.sleep(
            0,
            result=(FakeReport(), {"commit": "head"}),
        ),
    )
    payload = quality_api.CodeQualityRequest(
        owner="example",
        repo="repo",
        pull_number=7,
        installation_id=2,
    )
    result = await quality_api.run_code_quality(
        payload,
        organization=OrganizationContext(
            organization_id="00000000-0000-4000-8000-000000000001",
            slug="test-org",
            role=OrganizationRole.OPERATOR,
            max_concurrent_jobs=2,
            daily_job_limit=100,
        ),
    )
    assert result == {
        "report": {"head_sha": "head"},
        "diagnostics": {"commit": "head"},
    }
    assert "published" not in result
