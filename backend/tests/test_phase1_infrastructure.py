import asyncio
from dataclasses import replace

import pytest

from app.integrations.gemini.client import GeminiAPIError, GeminiClient
from app.modules.reviews.schemas import (
    FindingCategory,
    FindingSeverity,
    ReviewDraft,
    ReviewFinding,
)
from app.workflows.base import RetryPolicy, run_with_retry
from app.workflows.base import WorkflowStatus
from app.workflows import pr_review


class _MalformedStructuredModel:
    async def ainvoke(self, prompt):
        return {"summary": "too short"}


def test_review_draft_rejects_malformed_payload():
    with pytest.raises(Exception):
        ReviewDraft.model_validate({"summary": "too short"})


@pytest.mark.asyncio
async def test_gemini_client_rejects_malformed_result(monkeypatch):
    monkeypatch.setattr(
        "app.core.observability.configure_langsmith",
        lambda: {},
    )
    monkeypatch.setattr(
        "app.integrations.gemini.client.create_gemini_chat_model",
        lambda: object(),
    )

    client = GeminiClient.__new__(GeminiClient)

    class StructuredModel:
        async def ainvoke(self, prompt, *, config=None):
            del prompt, config
            return {"summary": "too short"}

    client._structured_model = StructuredModel()

    with pytest.raises(GeminiAPIError):
        await client.generate_review("prompt")


@pytest.mark.asyncio
async def test_retry_succeeds_after_transient_failure():
    attempts = 0

    async def operation():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ValueError("transient")
        return "ok"

    result = await run_with_retry(
        operation,
        policy=RetryPolicy(
            max_attempts=3,
            timeout_seconds=1,
            backoff_seconds=0,
        ),
        operation_name="test_operation",
    )

    assert result == "ok"
    assert attempts == 3


@pytest.mark.asyncio
async def test_retry_times_out():
    async def operation():
        await asyncio.sleep(0.05)
        return "late"

    with pytest.raises(TimeoutError):
        await run_with_retry(
            operation,
            policy=RetryPolicy(
                max_attempts=2,
                timeout_seconds=0.01,
                backoff_seconds=0,
            ),
            operation_name="timeout_test",
        )


def make_review_context():
    return {
        "repository": {
            "owner": "owner",
            "name": "repo",
            "full_name": "owner/repo",
        },
        "pull_request": {
            "number": 12,
            "title": "Test",
            "description": "Test PR",
            "base_branch": "main",
            "head_branch": "feature",
            "base_sha": "base-123",
            "head_sha": "head-123",
        },
        "changed_files": [
            {
                "filename": "app.py",
                "status": "modified",
                "additions": 1,
                "deletions": 0,
                "patch": "@@ -1,1 +1,2 @@\n import os\n+password = \"secret\"\n",
                "content": 'import os\npassword = "secret"\n',
                "dependency_impact": {
                    "direct_dependencies": [],
                    "direct_dependents": [],
                    "transitive_dependents": [],
                },
            }
        ],
        "related_files": [],
        "dependency_analysis": {"status": "completed"},
        "summary": {"total_files": 1},
    }


def make_review_draft():
    return ReviewDraft(
        summary="A security issue was identified.",
        findings=[
            ReviewFinding(
                title="Hardcoded secret",
                severity=FindingSeverity.HIGH,
                category=FindingCategory.SECURITY,
                confidence=0.95,
                file_path="app.py",
                line_start=2,
                line_end=2,
                evidence='password = "secret"',
                explanation="The credential is committed to source control.",
                recommendation="Load the credential from an environment variable.",
            )
        ],
    )


@pytest.mark.asyncio
async def test_pr_review_graph_completes(monkeypatch):
    prompts = []

    async def build_context(**kwargs):
        return make_review_context()

    class FakeGeminiClient:
        def __init__(self):
            pass

        async def generate_review(self, prompt):
            prompts.append(prompt)
            return make_review_draft()

        async def close(self):
            return None

    monkeypatch.setattr(
        pr_review,
        "build_pull_request_context",
        build_context,
    )
    monkeypatch.setattr(
        pr_review,
        "GeminiClient",
        FakeGeminiClient,
    )

    state = await pr_review.run_pr_review_graph(
        github=object(),
        owner="owner",
        repo="repo",
        pull_number=12,
    )

    assert state.status == WorkflowStatus.COMPLETED, state.error
    assert state.report is not None
    assert state.report.pull_request_number == 12
    assert len(state.report.findings) == 1
    assert prompts
    assert '"static_analysis":{}' in prompts[0]
    assert '"deterministic_quality_signals":[]' in prompts[0]


@pytest.mark.asyncio
async def test_pr_review_graph_context_failure(monkeypatch):
    async def build_context(**kwargs):
        raise ValueError("context unavailable")

    monkeypatch.setattr(
        pr_review,
        "build_pull_request_context",
        build_context,
    )

    state = await pr_review.run_pr_review_graph(
        github=object(),
        owner="owner",
        repo="repo",
        pull_number=12,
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
async def test_pr_review_graph_context_timeout(monkeypatch):
    async def build_context(**kwargs):
        await asyncio.sleep(0.05)
        return make_review_context()

    monkeypatch.setattr(
        pr_review,
        "build_pull_request_context",
        build_context,
    )

    state = await pr_review.run_pr_review_graph(
        github=object(),
        owner="owner",
        repo="repo",
        pull_number=12,
        retry_policy=RetryPolicy(
            max_attempts=1,
            timeout_seconds=0.01,
            backoff_seconds=0,
        ),
    )

    assert state.status == WorkflowStatus.TIMED_OUT


@pytest.mark.parametrize(("level", "expected"), [("high", "high"), ("", None)])
def test_gemini_thinking_level_is_configurable(monkeypatch, level, expected):
    from app.core import model

    monkeypatch.setattr(model, "settings", replace(
        model.settings,
        gemini_api_key="test-key",
        gemini_thinking_level=level,
    ))

    assert model.create_gemini_chat_model().thinking_level == expected
