import asyncio
import hashlib
import hmac
import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from app.agents.ci_diagnosis import validator
from app.api.v1.webhooks import github as webhook
from app.integrations.github.client import GitHubAPIError, GitHubClient
from app.main import app
from app.modules.ci import context_builder
from app.modules.ci.classification import classify_failure_text
from app.modules.ci.delivery_store import (
    InMemoryWebhookDeliveryStore,
    SqlAlchemyWebhookDeliveryStore,
)
from app.modules.ci.evaluation import evaluate_ci_failure_classification
from app.modules.ci.events import parse_ci_webhook_event
from app.modules.ci.redaction import redact_and_truncate, redact_secrets
from app.modules.ci.schemas import (
    CIContext,
    CIDiagnosisDraft,
    CIDiagnosisFinding,
    CIDiagnosisSeverity,
    CIEventDisposition,
    CIEventName,
    CIJobEvidence,
    CIFailureClass,
    CIFailureSignal,
    CIWebhookEvent,
    CIWorkflowStep,
)
from app.modules.evaluation.metrics import FindingMetrics
from app.workflows import ci_diagnosis
from app.workflows.base import RetryPolicy, WorkflowStatus
from app.workflows.ci_diagnosis import CIDiagnosisWorkflowState

BACKEND_DIR = Path(__file__).resolve().parents[1]
EVALUATION_DIR = BACKEND_DIR / "evaluation"
HEAD_SHA = "a" * 40


def _payload(event_name, *, action="completed", conclusion="failure"):
    data = {
        "action": action,
        "repository": {
            "id": 123,
            "name": "sample",
            "full_name": "example/sample",
            "owner": {"login": "example"},
        },
        "installation": {"id": 456},
    }
    if event_name == "workflow_run":
        data[event_name] = {
            "id": 789,
            "head_sha": HEAD_SHA,
            "name": "CI",
            "conclusion": conclusion,
        }
    elif event_name == "workflow_job":
        data[event_name] = {
            "id": 987,
            "run_id": 789,
            "head_sha": HEAD_SHA,
            "workflow_name": "CI",
            "conclusion": conclusion,
        }
    elif event_name == "check_run":
        data[event_name] = {
            "id": 9876,
            "head_sha": HEAD_SHA,
            "name": "unit tests",
            "conclusion": conclusion,
            "check_suite": {"id": 654},
            "details_url": (
                "https://github.com/example/sample/actions/runs/789/job/987"
            ),
            "output": {
                "summary": "API_KEY=AIza"
                + ("A" * 35)
                + "\nAssertionError: expected 1",
            },
        }
    elif event_name == "check_suite":
        data[event_name] = {
            "id": 654,
            "head_sha": HEAD_SHA,
            "conclusion": conclusion,
        }
    return data


def _event(
    event_name=CIEventName.WORKFLOW_RUN,
    *,
    action="completed",
    conclusion="failure",
    delivery_id="delivery-1",
):
    return parse_ci_webhook_event(
        event_name.value,
        delivery_id,
        _payload(
            event_name.value,
            action=action,
            conclusion=conclusion,
        ),
    )


def _make_log_archive():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("build/1_Setup.txt", "setup succeeded")
        archive.writestr(
            "build/2_Install_dependencies.txt",
            "ModuleNotFoundError: missing_pkg\n"
            + "GITHUB_TOKEN=ghp_"
            + ("A" * 30),
        )
    return buffer.getvalue()


def _make_context(event=None):
    current_event = event or _event()
    dependency_signal = CIFailureSignal(
        category=CIFailureClass.DEPENDENCY,
        rule_id="ci.missing_dependency",
        evidence="ModuleNotFoundError: missing_pkg",
        line=1,
    )
    test_signal = CIFailureSignal(
        category=CIFailureClass.TEST,
        rule_id="ci.test_failure",
        evidence="AssertionError: failing assertion",
        line=2,
    )
    failure = CIJobEvidence(
        job_id="987",
        name="build",
        conclusion="failure",
        failed_steps=[
            CIWorkflowStep(
                number=2,
                name="Install dependencies",
                conclusion="failure",
            )
        ],
        log_excerpt=(
            "ModuleNotFoundError: missing_pkg\n"
            "AssertionError: failing assertion"
        ),
        log_truncated=False,
        log_fetch_status="available",
        signals=[dependency_signal, test_signal],
    )
    return CIContext(
        repository="example/sample",
        repository_id=123,
        source_commit_sha=current_event.head_sha,
        event=current_event,
        workflow_name="CI",
        workflow_run_id=789,
        workflow_run_url="https://github.com/example/sample/actions/runs/789",
        run_conclusion="failure",
        failures=[failure],
        repository_index_summary={"source_files": 3},
        dependency_graph_summary={"unresolved_imports": 0},
        repository_intelligence_strategy="cache_hit",
    )


def _make_draft():
    return CIDiagnosisDraft(
        summary="The workflow failed because a dependency is missing.",
        findings=[
            CIDiagnosisFinding(
                title="Missing Python dependency",
                failure_class=CIFailureClass.DEPENDENCY,
                severity=CIDiagnosisSeverity.MEDIUM,
                confidence=0.95,
                job_id="987",
                step_name="Install dependencies",
                root_cause=(
                    "The test job cannot import a package that is absent "
                    "from its environment."
                ),
                evidence="ModuleNotFoundError: missing_pkg",
                recommendations=[
                    "Declare the package in the project's dependency manifest."
                ],
            )
        ],
    )


def _signature(body, secret="webhook-secret"):
    digest = hmac.new(
        secret.encode("utf-8"),
        body,
        hashlib.sha256,
    ).hexdigest()
    return f"sha256={digest}"


def _post_webhook(client, event_name, payload, delivery_id):
    body = json.dumps(payload).encode("utf-8")
    return client.post(
        "/api/v1/webhooks/github",
        content=body,
        headers={
            "X-GitHub-Event": event_name,
            "X-GitHub-Delivery": delivery_id,
            "X-Hub-Signature-256": _signature(body),
            "Content-Type": "application/json",
        },
    )


@pytest.mark.parametrize(
    "event_name",
    ["workflow_run", "workflow_job", "check_run", "check_suite"],
)
def test_ci_event_parser_supports_all_required_event_types(event_name):
    event = parse_ci_webhook_event(
        event_name,
        f"delivery-{event_name}",
        _payload(event_name),
    )
    assert event.event_name.value == event_name
    assert event.repository_owner == "example"
    assert event.repository_name == "sample"
    assert event.head_sha == HEAD_SHA
    assert event.disposition == CIEventDisposition.DIAGNOSE


def test_event_lifecycle_ignores_nonterminal_and_success_events():
    running = _event(action="in_progress", conclusion=None)
    successful = _event(conclusion="success")
    failed = _event()
    assert running.disposition == CIEventDisposition.IGNORE
    assert successful.disposition == CIEventDisposition.IGNORE
    assert failed.disposition == CIEventDisposition.DIAGNOSE


def test_parser_redacts_check_output_and_parses_action_run_link():
    event = _event(CIEventName.CHECK_RUN)
    assert event.run_id == 789
    assert event.job_id == 987
    assert "AIza" not in event.check_output
    assert "[REDACTED" in event.check_output


def test_parser_rejects_malformed_commit_sha():
    payload = _payload("workflow_run")
    payload["workflow_run"]["head_sha"] = "not-a-commit"
    with pytest.raises(ValueError, match="Invalid CI webhook metadata"):
        parse_ci_webhook_event("workflow_run", "delivery-bad", payload)


def test_webhook_signature_verification_uses_raw_body(monkeypatch):
    monkeypatch.setattr(webhook, "WEBHOOK_SECRET", "webhook-secret")
    raw_body = b'{"action":"completed"}'
    assert webhook.verify_signature(raw_body, _signature(raw_body))
    assert not webhook.verify_signature(raw_body + b" ", _signature(raw_body))
    assert not webhook.verify_signature(raw_body, None)


def test_ci_webhook_deduplicates_signed_deliveries(monkeypatch):
    monkeypatch.setattr(webhook, "WEBHOOK_SECRET", "webhook-secret")
    monkeypatch.setattr(
        webhook,
        "settings",
        SimpleNamespace(
            ci_diagnosis_enabled=True,
            auto_repair_enabled=True,
            ci_delivery_lease_seconds=300,
        ),
    )
    store = InMemoryWebhookDeliveryStore()
    monkeypatch.setattr(
        webhook,
        "get_webhook_delivery_store",
        lambda: store,
    )
    client = TestClient(app)
    payload = _payload("workflow_run", conclusion="success")
    first = _post_webhook(client, "workflow_run", payload, "delivery-ok")
    second = _post_webhook(client, "workflow_run", payload, "delivery-ok")
    assert first.status_code == 200
    assert first.json()["status"] == "ignored"
    assert second.status_code == 200
    assert second.json()["status"] == "duplicate"


def test_ci_webhook_rejects_invalid_hmac_before_processing(monkeypatch):
    monkeypatch.setattr(webhook, "WEBHOOK_SECRET", "webhook-secret")
    store = InMemoryWebhookDeliveryStore()
    monkeypatch.setattr(
        webhook,
        "get_webhook_delivery_store",
        lambda: store,
    )
    body = json.dumps(_payload("workflow_run")).encode("utf-8")
    response = TestClient(app).post(
        "/api/v1/webhooks/github",
        content=body,
        headers={
            "X-GitHub-Event": "workflow_run",
            "X-GitHub-Delivery": "delivery-bad-signature",
            "X-Hub-Signature-256": "sha256=invalid",
        },
    )
    assert response.status_code == 401
    assert store.claim(
        "delivery-bad-signature",
        "workflow_run",
        "completed",
        "github:123",
        HEAD_SHA,
        300,
    )


def test_failed_ci_webhook_durably_queues_once_without_running_ai(monkeypatch):
    monkeypatch.setattr(webhook, "WEBHOOK_SECRET", "webhook-secret")
    monkeypatch.setattr(
        webhook,
        "settings",
        SimpleNamespace(
            ci_diagnosis_enabled=True,
            auto_repair_enabled=True,
            ci_delivery_lease_seconds=300,
        ),
    )
    store = InMemoryWebhookDeliveryStore()
    monkeypatch.setattr(
        webhook,
        "get_webhook_delivery_store",
        lambda: store,
    )

    calls = 0

    class FakePlatformStore:
        def find_repository_by_github_id(self, repository_id):
            assert repository_id == 123
            return (
                "00000000-0000-4000-8000-000000000001",
                456,
                "example/sample",
            )

    def create_job(
        request,
        *,
        idempotency_key,
        organization_id,
        created_by_issuer,
        created_by_subject,
    ):
        nonlocal calls
        calls += 1
        assert request.source_commit_sha == HEAD_SHA
        assert request.ci_event.delivery_id == "delivery-fail"
        assert organization_id == "00000000-0000-4000-8000-000000000001"
        assert idempotency_key == "delivery-fail"
        assert created_by_issuer == "github-webhook"
        assert created_by_subject == "456"
        return SimpleNamespace(job_id="job-1"), False

    monkeypatch.setattr(
        webhook,
        "get_platform_store",
        lambda: FakePlatformStore(),
    )
    monkeypatch.setattr(webhook, "create_delivery_job", create_job)
    client = TestClient(app)
    payload = _payload("workflow_run")
    first = _post_webhook(client, "workflow_run", payload, "delivery-fail")
    second = _post_webhook(client, "workflow_run", payload, "delivery-fail")
    assert first.status_code == 200
    assert first.json()["status"] == "queued"
    assert second.json()["status"] == "duplicate"
    assert calls == 1


def _pull_request_payload():
    return {
        "action": "opened",
        "repository": {
            "id": 123,
            "full_name": "example/sample",
        },
        "installation": {"id": 456},
        "pull_request": {
            "number": 7,
            "head": {
                "sha": HEAD_SHA,
                "ref": "feature",
                "repo": {"id": 123},
            },
            "base": {"ref": "main"},
            "user": {"login": "user"},
        },
    }


def _setup_pull_request_webhook(
    monkeypatch,
    *,
    registration=(
        "00000000-0000-4000-8000-000000000001",
        456,
        "example/sample",
    ),
    review_enabled=True,
):
    monkeypatch.setattr(webhook, "WEBHOOK_SECRET", "webhook-secret")
    monkeypatch.setattr(
        webhook,
        "settings",
        SimpleNamespace(
            review_enabled=review_enabled,
            auto_repair_enabled=True,
            ci_delivery_lease_seconds=300,
        ),
    )
    store = InMemoryWebhookDeliveryStore()
    monkeypatch.setattr(webhook, "get_webhook_delivery_store", lambda: store)
    monkeypatch.setattr(
        webhook,
        "get_platform_store",
        lambda: SimpleNamespace(
            find_repository_by_github_id=lambda _: registration,
        ),
    )
    requests = []

    def create_job(request, **_):
        requests.append(request)
        return SimpleNamespace(job_id=request.delivery_id), False

    monkeypatch.setattr(webhook, "create_delivery_job", create_job)
    return requests


def test_pull_request_webhook_queues_one_review_job(monkeypatch):
    requests = _setup_pull_request_webhook(monkeypatch)
    client = TestClient(app)
    payload = _pull_request_payload()
    first = _post_webhook(client, "pull_request", payload, "delivery-pr")
    second = _post_webhook(client, "pull_request", payload, "delivery-pr")

    assert first.status_code == 200
    assert first.json()["status"] == "queued"
    assert second.json()["status"] == "duplicate"
    assert len(requests) == 1
    assert first.json()["job_id"] == str(requests[0].delivery_id)
    assert requests[0].run_review
    assert requests[0].pull_number == 7
    assert requests[0].source_commit_sha == HEAD_SHA


@pytest.mark.parametrize("ref, repo_id, status, repairs", [
    ("feature", 123, "queued", True),
    ("feature", 999, "queued", False),
    ("ai-fix/abc", 123, "ignored", None),
])
def test_pull_request_repair_skips_forks_and_fix_branches(
    monkeypatch,
    ref,
    repo_id,
    status,
    repairs,
):
    requests = _setup_pull_request_webhook(monkeypatch)
    payload = _pull_request_payload()
    payload["pull_request"]["head"].update(ref=ref, repo={"id": repo_id})
    response = _post_webhook(
        TestClient(app), "pull_request", payload, "delivery-pr",
    )
    assert response.json()["status"] == status
    assert [item.run_repair for item in requests] == (
        [] if repairs is None else [repairs]
    )


@pytest.mark.parametrize("event_name, branch, repo_id, repairs", [
    ("workflow_run", "feature", 123, True),
    ("workflow_run", "feature", 999, False),
    ("workflow_run", "ai-fix/abc", 123, False),
    ("workflow_job", "feature", 123, False),
])
def test_ci_failure_repair_is_requested_once_and_never_for_forks(
    monkeypatch,
    event_name,
    branch,
    repo_id,
    repairs,
):
    requests = _setup_pull_request_webhook(monkeypatch)
    webhook.settings.ci_diagnosis_enabled = True
    payload = _payload(event_name)
    payload[event_name].update(
        head_branch=branch,
        head_repository={"id": repo_id},
    )
    response = _post_webhook(
        TestClient(app), event_name, payload, "delivery-ci",
    )
    assert response.json()["status"] == "queued"
    assert requests[0].run_repair is repairs
    assert requests[0].target_ref == (branch if repairs else None)


@pytest.mark.parametrize("overrides, status_code, status", [
    ({"registration": None}, 200, "ignored"),
    ({"review_enabled": False}, 200, "ignored"),
    (
        {"registration": ("org", 999, "example/sample")},
        503,
        None,
    ),
])
def test_pull_request_webhook_does_not_queue_ineligible_events(
    monkeypatch,
    overrides,
    status_code,
    status,
):
    requests = _setup_pull_request_webhook(monkeypatch, **overrides)
    response = _post_webhook(
        TestClient(app),
        "pull_request",
        _pull_request_payload(),
        "delivery-pr",
    )
    assert response.status_code == status_code
    assert response.json().get("status") == status
    assert requests == []


def test_redaction_covers_common_credentials_and_truncates_after_redacting():
    secret_values = [
        "ghp_" + ("A" * 30),
        "github_pat_" + ("B" * 30),
        "glpat-" + ("C" * 30),
        "xoxb-" + ("D" * 30),
        "AIza" + ("E" * 35),
        "AKIA" + ("F" * 16),
    ]
    text = "\n".join(
        f"GITHUB_TOKEN={secret}" for secret in secret_values
    )
    redacted = redact_secrets(text)
    for secret in secret_values:
        assert secret not in redacted

    shortened, truncated = redact_and_truncate(
        f"PASSWORD=private-value\n{('x' * 100)}",
        40,
    )
    assert truncated
    assert "private-value" not in shortened
    assert "[TRUNCATED]" in shortened


@pytest.mark.asyncio
async def test_workflow_log_download_bounds_bytes_and_strips_auth_on_redirect():
    observed = []

    def handle_request(request):
        observed.append(
            (request.url.host, request.headers.get("Authorization"))
        )
        if request.url.host == "api.github.com":
            return httpx.Response(
                302,
                headers={
                    "Location": "https://logs.example/archive.zip?sig=private"
                },
            )
        return httpx.Response(200, content=b"bounded archive")

    client = GitHubClient("github-access-token")
    await client.close()
    client._client = httpx.AsyncClient(
        base_url="https://api.github.com",
        headers={
            "Authorization": "Bearer github-access-token",
            "Accept": "application/vnd.github+json",
        },
        transport=httpx.MockTransport(handle_request),
    )
    try:
        archive = await client.get_workflow_job_logs(
            "example",
            "sample",
            987,
            max_bytes=100,
        )
        assert archive == b"bounded archive"
        assert observed == [
            ("api.github.com", "Bearer github-access-token"),
            ("logs.example", None),
        ]

        with pytest.raises(GitHubAPIError, match="size limit"):
            await client.get_workflow_job_logs(
                "example",
                "sample",
                987,
                max_bytes=5,
            )
    finally:
        await client.close()


def test_deterministic_failure_classification():
    signals = classify_failure_text(
        "ModuleNotFoundError: missing_pkg\nFAILED tests/test_math.py::test_a",
        conclusion="failure",
    )
    assert {signal.category for signal in signals} == {
        CIFailureClass.DEPENDENCY,
        CIFailureClass.TEST,
    }
    assert [signal.line for signal in signals] == [1, 2]


def test_ci_failure_classification_labeled_fixtures():
    cases = json.loads(
        (EVALUATION_DIR / "ci_diagnosis_cases.json").read_text(
            encoding="utf-8"
        )
    )
    expected = {
        (
            signal["category"],
            case["job_id"],
            signal["line"],
        )
        for case in cases
        for signal in case["expected_signals"]
    }
    predictions = [
        (case["job_id"], signal)
        for case in cases
        for signal in classify_failure_text(
            case["logs"],
            conclusion=case["conclusion"],
        )
    ]
    metrics = evaluate_ci_failure_classification(expected, predictions)
    assert isinstance(metrics, FindingMetrics)
    assert metrics.true_positives == 5
    assert metrics.false_positives == 0
    assert metrics.false_negatives == 0
    assert metrics.f1 == 1


def test_diagnosis_validator_rejects_ungrounded_findings_and_redacts_output(
    monkeypatch,
):
    monkeypatch.setattr(
        validator,
        "settings",
        SimpleNamespace(ci_min_confidence=0.75, ci_max_findings=10),
    )
    context = _make_context()
    good = _make_draft().findings[0]
    invalid_job = good.model_copy(update={"job_id": "other-job"})
    invalid_evidence = good.model_copy(update={
        "evidence": "There was no matching log line.",
    })
    leaked_text = good.model_copy(update={
        "failure_class": CIFailureClass.TEST,
        "evidence": "AssertionError: failing assertion",
        "root_cause": "GITHUB_TOKEN=ghp_" + ("A" * 30),
    })
    draft = CIDiagnosisDraft(
        summary="The failing job has a missing dependency.",
        findings=[good, invalid_job, invalid_evidence, leaked_text],
    )
    validated, stats = validator.validate_diagnosis(draft, context)
    assert stats.generated == 4
    assert stats.accepted == 2
    assert stats.rejected == 2
    assert "ghp_" not in validated.findings[1].root_cause
    assert stats.rejected_reasons == {
        "evidence_not_in_failed_job": 1,
        "job_not_failed_in_context": 1,
    }


@pytest.mark.asyncio
async def test_ci_context_builds_commit_consistent_redacted_failure_evidence(
    monkeypatch,
):
    event = _event(CIEventName.WORKFLOW_RUN)

    class FakeGitHub:
        async def get_workflow_run(self, owner, repo, run_id):
            return {
                "id": run_id,
                "head_sha": HEAD_SHA,
                "repository": {"id": 123},
                "name": "CI",
                "html_url": (
                    "https://github.com/example/sample/actions/runs/789"
                    "?token=private"
                ),
                "conclusion": "failure",
            }

        async def get_workflow_jobs(self, owner, repo, run_id, max_pages):
            return [{
                "id": 987,
                "name": "build",
                "status": "completed",
                "conclusion": "failure",
                "steps": [
                    {"number": 1, "name": "Setup", "conclusion": "success"},
                    {
                        "number": 2,
                        "name": "Install dependencies",
                        "conclusion": "failure",
                    },
                ],
            }]

        async def get_workflow_job_logs(
            self,
            owner,
            repo,
            job_id,
            max_bytes,
        ):
            assert job_id == 987
            return _make_log_archive()

    async def load_tsconfig(*args, **kwargs):
        return {}

    async def build_intelligence(**kwargs):
        assert kwargs["ref"] == HEAD_SHA
        assert kwargs["github_repository_id"] == 123
        return SimpleNamespace(
            source_commit_sha=HEAD_SHA,
            strategy="cache_hit",
            index={"summary": {"source_files": 3}},
            graph={"summary": {"unresolved_imports": 0}},
        )

    monkeypatch.setattr(
        context_builder,
        "settings",
        SimpleNamespace(
            ci_max_log_archive_bytes=1_000_000,
            ci_max_log_chars=12_000,
        ),
    )
    monkeypatch.setattr(
        context_builder,
        "load_tsconfig_at_commit",
        load_tsconfig,
    )
    monkeypatch.setattr(
        context_builder,
        "build_repository_intelligence",
        build_intelligence,
    )
    context = await context_builder.build_ci_context(FakeGitHub(), event)
    assert context.source_commit_sha == event.head_sha
    assert context.repository_intelligence_strategy == "cache_hit"
    assert context.failures[0].failed_steps[0].number == 2
    assert "ModuleNotFoundError" in context.failures[0].log_excerpt
    assert "Setup" not in context.failures[0].log_excerpt
    assert "ghp_" not in context.failures[0].log_excerpt
    assert "[REDACTED" in context.failures[0].log_excerpt
    assert "token=" not in context.workflow_run_url
    assert context.failures[0].signals[0].category == CIFailureClass.DEPENDENCY


@pytest.mark.asyncio
async def test_check_suite_context_correlates_failed_check_to_same_commit_run(
    monkeypatch,
):
    event = _event(CIEventName.CHECK_SUITE)

    class FakeGitHub:
        async def get_check_suite(self, owner, repo, check_suite_id):
            assert check_suite_id == event.check_suite_id
            return {"head_sha": HEAD_SHA}

        async def get_check_runs_for_suite(
            self,
            owner,
            repo,
            check_suite_id,
        ):
            return [{
                "id": 555,
                "name": "required tests",
                "conclusion": "failure",
                "details_url": (
                    "https://github.com/example/sample/actions/runs/789/job/987"
                ),
                "output": {
                    "summary": "FAILED tests/test_example.py::test_runs",
                },
            }]

        async def get_workflow_run(self, owner, repo, run_id):
            assert run_id == 789
            return {
                "id": run_id,
                "head_sha": HEAD_SHA,
                "repository": {"id": 123},
                "name": "CI",
                "conclusion": "failure",
            }

        async def get_workflow_jobs(self, owner, repo, run_id, max_pages):
            return []

    async def load_tsconfig(*args, **kwargs):
        return {}

    async def build_intelligence(**kwargs):
        assert kwargs["ref"] == HEAD_SHA
        return SimpleNamespace(
            source_commit_sha=HEAD_SHA,
            strategy="full_rebuild",
            index={"summary": {"source_files": 3}},
            graph={"summary": {"unresolved_imports": 0}},
        )

    monkeypatch.setattr(
        context_builder,
        "settings",
        SimpleNamespace(
            ci_max_log_archive_bytes=1_000_000,
            ci_max_log_chars=12_000,
        ),
    )
    monkeypatch.setattr(
        context_builder,
        "load_tsconfig_at_commit",
        load_tsconfig,
    )
    monkeypatch.setattr(
        context_builder,
        "build_repository_intelligence",
        build_intelligence,
    )
    context = await context_builder.build_ci_context(FakeGitHub(), event)

    assert context.source_commit_sha == HEAD_SHA
    assert context.workflow_run_id == 789
    check_failure = next(
        failure for failure in context.failures
        if failure.job_id == "check:555"
    )
    assert "FAILED tests/test_example.py::test_runs" in check_failure.log_excerpt
    assert check_failure.signals[0].category == CIFailureClass.TEST


@pytest.mark.asyncio
async def test_ci_context_rejects_run_from_another_commit(monkeypatch):
    event = _event()

    class FakeGitHub:
        async def get_workflow_run(self, owner, repo, run_id):
            return {"head_sha": "b" * 40}

    with pytest.raises(ValueError, match="does not match event commit SHA"):
        await context_builder._load_run_data(
            FakeGitHub(),
            event,
            event.run_id,
        )


@pytest.mark.asyncio
async def test_ci_diagnosis_graph_completes_offline(monkeypatch):
    event = _event()
    context = _make_context(event)
    model_calls = 0

    async def build_context(github, event):
        return context

    class FakeGeminiClient:
        async def generate_structured(self, prompt, schema):
            nonlocal model_calls
            model_calls += 1
            assert "untrusted" in prompt.casefold()
            assert schema.__name__ == "CIDiagnosisDraft"
            if model_calls == 1:
                raise RuntimeError("temporary provider failure")
            return _make_draft()

        async def close(self):
            return None

    monkeypatch.setattr(
        ci_diagnosis,
        "build_ci_context",
        build_context,
    )
    monkeypatch.setattr(
        ci_diagnosis,
        "GeminiClient",
        FakeGeminiClient,
    )
    state = await ci_diagnosis.run_ci_diagnosis_graph(
        object(),
        event,
        retry_policy=RetryPolicy(
            max_attempts=2,
            timeout_seconds=1,
            backoff_seconds=0,
        ),
    )
    assert state.status == WorkflowStatus.COMPLETED, state.error
    assert state.report is not None
    assert state.report.source_commit_sha == HEAD_SHA
    assert state.report.findings[0].failure_class == CIFailureClass.DEPENDENCY
    assert model_calls == 2


def test_ci_langsmith_trace_payloads_exclude_logs_and_model_text():
    event = _event(CIEventName.CHECK_RUN).model_copy(update={
        "check_output": "SENSITIVE_TRACE_SENTINEL",
    })
    context = _make_context(event)
    failure = context.failures[0].model_copy(update={
        "log_excerpt": "SENSITIVE_TRACE_SENTINEL",
    })
    context = context.model_copy(update={"failures": [failure]})
    state = CIDiagnosisWorkflowState(
        workflow_id="workflow-1",
        event=event,
        context=context,
    )

    trace_inputs = ci_diagnosis._trace_ci_inputs({
        "github": object(),
        "event": event,
        "retry_policy": RetryPolicy(),
    })
    trace_outputs = ci_diagnosis._trace_ci_outputs(state)
    assert "SENSITIVE_TRACE_SENTINEL" not in repr(trace_inputs)
    assert "SENSITIVE_TRACE_SENTINEL" not in repr(trace_outputs)
    assert trace_inputs["head_sha"] == HEAD_SHA
    assert trace_outputs["failure_count"] == 1


@pytest.mark.asyncio
async def test_ci_diagnosis_graph_handles_context_failure_and_timeout(monkeypatch):
    event = _event()

    async def fail_context(github, event):
        raise ValueError("private failure text")

    monkeypatch.setattr(ci_diagnosis, "build_ci_context", fail_context)
    failed = await ci_diagnosis.run_ci_diagnosis_graph(
        object(),
        event,
        retry_policy=RetryPolicy(
            max_attempts=1,
            timeout_seconds=1,
            backoff_seconds=0,
        ),
    )
    assert failed.status == WorkflowStatus.FAILED
    assert failed.error is not None
    assert "private failure text" not in failed.error.message

    async def slow_context(github, event):
        await asyncio.sleep(0.05)

    monkeypatch.setattr(ci_diagnosis, "build_ci_context", slow_context)
    timed_out = await ci_diagnosis.run_ci_diagnosis_graph(
        object(),
        event,
        retry_policy=RetryPolicy(
            max_attempts=1,
            timeout_seconds=0.001,
            backoff_seconds=0,
        ),
    )
    assert timed_out.status == WorkflowStatus.TIMED_OUT


@pytest.mark.asyncio
async def test_ci_diagnosis_graph_rejects_mixed_commit_context(monkeypatch):
    event = _event()
    mismatched_context = _make_context(event).model_copy(update={
        "source_commit_sha": "b" * 40,
    })

    async def build_context(github, event):
        return mismatched_context

    monkeypatch.setattr(ci_diagnosis, "build_ci_context", build_context)
    state = await ci_diagnosis.run_ci_diagnosis_graph(
        object(),
        event,
        retry_policy=RetryPolicy(
            max_attempts=1,
            timeout_seconds=1,
            backoff_seconds=0,
        ),
    )
    assert state.status == WorkflowStatus.FAILED
    assert state.error is not None
    assert state.error.category == "ValueError"


def test_in_memory_delivery_store_retries_failed_and_deduplicates_success():
    store = InMemoryWebhookDeliveryStore()
    claim_args = (
        "delivery-1",
        "workflow_run",
        "completed",
        "github:123",
        HEAD_SHA,
        300,
    )
    assert store.claim(*claim_args)
    assert not store.claim(*claim_args)
    store.finish("delivery-1", "failed", "RuntimeError")
    assert store.claim(*claim_args)
    store.finish("delivery-1", "processed")
    assert not store.claim(*claim_args)


def test_delivery_migration_and_postgres_store_semantics(tmp_path, monkeypatch):
    database_path = tmp_path / "ci-deliveries.sqlite"
    database_url = f"sqlite:///{database_path.as_posix()}"
    monkeypatch.setenv("REPOSITORY_INTELLIGENCE_DATABASE_URL", database_url)
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option(
        "script_location",
        str(BACKEND_DIR / "alembic"),
    )
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")

    engine = create_engine(database_url)
    store = SqlAlchemyWebhookDeliveryStore(
        sessionmaker(engine),
        retention_days=30,
    )
    args = (
        "delivery-db",
        "workflow_run",
        "completed",
        "github:123",
        HEAD_SHA,
        300,
    )
    assert store.claim(*args)
    assert not store.claim(*args)
    store.finish("delivery-db", "failed", "TimeoutError")
    assert store.claim(*args)
    store.finish("delivery-db", "processed")
    assert not store.claim(*args)
    assert "github_webhook_deliveries" in inspect(engine).get_table_names()
    engine.dispose()
