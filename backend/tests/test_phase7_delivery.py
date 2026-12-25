import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, update
from sqlalchemy.orm import sessionmaker

from app.db.models import (
    DeliveryJobRecord,
    DeliveryNotificationRecord,
    PlatformOrganizationRecord,
    PlatformInstallationRecord,
    PlatformRepositoryRecord,
)
from app.modules.ci.schemas import (
    CIDiagnosisFinding,
    CIDiagnosisReport,
    CIDiagnosisSeverity,
    CIDiagnosisValidationStats,
    CIEventName,
    CIWebhookEvent,
    CIFailureClass,
)
from app.modules.code_quality.schemas import (
    CodeQualityReport,
    CodeQualityValidationStats,
)
from app.modules.delivery.schemas import (
    ApprovalTransition,
    DeliveryRequest,
    DeliveryStatus,
    SpecialistOutcome,
    SpecialistStatus,
)
from app.modules.delivery.store import (
    DeliveryJobConflict,
    SqlAlchemyDeliveryStore,
)
from app.modules.delivery.worker import DeliveryWorker
from app.api.v1 import delivery as delivery_api
from app.api.v1.dependencies import current_organization, current_principal
from app.modules.platform_auth.schemas import (
    AuthenticatedPrincipal,
    OrganizationContext,
    OrganizationRole,
)
from app.modules.platform_auth.store import SqlAlchemyPlatformStore
from app.modules.repairs.schemas import (
    PatchContentDraft,
    PatchProposal,
    ProposedFileContent,
    RepairPlan,
    RepairPlanItem,
    RepairApplicationResult,
)
from app.modules.repairs.validation import create_patch_proposal
from app.modules.reviews.schemas import (
    FindingCategory,
    FindingSeverity,
    ReviewFinding,
    ReviewReport,
)
from app.modules.verification.schemas import (
    VerificationReport,
    VerificationRequest,
    VerificationStatus,
)
from app.workflows.delivery_orchestration import (
    DeliveryOrchestrationState,
    build_delivery_orchestration_graph,
    invoke_or_resume_delivery_graph,
    run_delivery_orchestration_graph,
)
from langgraph.checkpoint.memory import MemorySaver


BACKEND_DIR = Path(__file__).resolve().parents[1]
COMMIT = "a" * 40
TEST_ORG_ID = "00000000-0000-4000-8000-000000000001"


@pytest.fixture
def delivery_store(tmp_path, monkeypatch):
    database_path = tmp_path / "delivery.sqlite"
    database_url = f"sqlite:///{database_path.as_posix()}"
    monkeypatch.setenv("REPOSITORY_INTELLIGENCE_DATABASE_URL", database_url)
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")
    engine = create_engine(database_url)
    sessions = sessionmaker(engine)
    with sessions.begin() as session:
        session.add(PlatformOrganizationRecord(
            organization_id=TEST_ORG_ID,
            slug="test-org",
            max_concurrent_jobs=2,
            daily_job_limit=100,
            created_by_issuer="https://issuer.test",
            created_by_subject="test-admin",
        ))
        session.add(PlatformInstallationRecord(
            installation_id=77,
            organization_id=TEST_ORG_ID,
            github_account_id=123,
            github_account_login="example",
        ))
        session.add(PlatformRepositoryRecord(
            repository_id=456,
            organization_id=TEST_ORG_ID,
            installation_id=77,
            repository_identity="example/sample",
        ))
    yield SqlAlchemyDeliveryStore(sessions), sessions, engine
    engine.dispose()


def _ci_event(delivery_id="delivery-1", sha=COMMIT):
    return CIWebhookEvent(
        event_name=CIEventName.WORKFLOW_RUN,
        action="completed",
        delivery_id=delivery_id,
        repository_owner="example",
        repository_name="sample",
        repository_id=123,
        installation_id=77,
        head_sha=sha,
        conclusion="failure",
        run_id=456,
        workflow_name="tests",
    )


def _request(**overrides):
    values = {
        "owner": "example",
        "repo": "sample",
        "organization_id": TEST_ORG_ID,
        "installation_id": 77,
        "source_commit_sha": COMMIT,
        "pull_number": 12,
        "run_review": True,
    }
    values.update(overrides)
    return DeliveryRequest(**values)


def _create_job(store, request, idempotency_key):
    return store.create(
        request,
        idempotency_key,
        organization_id=TEST_ORG_ID,
        created_by_issuer="https://issuer.test",
        created_by_subject="test-user",
    )


def _review_report(*, findings=None):
    findings = findings or []
    return ReviewReport(
        repository="example/sample",
        pull_request_number=12,
        head_sha=COMMIT,
        summary="Review completed against the requested commit.",
        findings=findings,
        findings_generated=len(findings),
        findings_accepted=len(findings),
        findings_rejected=0,
    )


def _review_finding():
    return ReviewFinding(
        title="Validate an arithmetic input",
        severity=FindingSeverity.HIGH,
        category=FindingCategory.CORRECTNESS,
        confidence=0.95,
        file_path="src/math.py",
        line_start=1,
        line_end=1,
        evidence="return left + right",
        explanation="Missing inputs are used without validation.",
        recommendation="Reject missing operands before addition.",
    )


def _quality_report():
    return CodeQualityReport(
        repository="example/sample",
        pull_request_number=12,
        head_sha=COMMIT,
        summary="Quality analysis completed against the requested commit.",
        findings=[],
        static_findings=0,
        semantic_findings=0,
        validation=CodeQualityValidationStats(
            generated=0,
            accepted=0,
            rejected=0,
        ),
        static_metrics={},
    )


def _ci_report(event):
    return CIDiagnosisReport(
        repository="example/sample",
        event_name=event.event_name,
        delivery_id=event.delivery_id,
        workflow_name=event.workflow_name,
        workflow_run_id=event.run_id,
        source_commit_sha=event.head_sha,
        summary="CI diagnosis completed against the requested commit.",
        findings=[],
        deterministic_failure_classes=[],
        validation=CIDiagnosisValidationStats(
            generated=0,
            accepted=0,
            rejected=0,
        ),
        repository_intelligence_strategy="full",
    )


def _proposal():
    base = "def add(left, right):\n    return left + right\n"
    proposed = (
        "def add(left, right):\n"
        "    if left is None or right is None:\n"
        "        raise ValueError('missing operand')\n"
        "    return left + right\n"
    )
    blob = (
        b"blob "
        + str(len(base.encode("utf-8"))).encode("ascii")
        + b"\0"
        + base.encode("utf-8")
    )
    import hashlib

    return create_patch_proposal(
        plan=_repair_plan(),
        draft=PatchContentDraft(
            summary="Validate arithmetic inputs before using them.",
            files=[
                ProposedFileContent(
                    file_path="src/math.py",
                    content=proposed,
                )
            ],
        ),
        base_files={
            "src/math.py": (
                base,
                hashlib.sha1(blob).hexdigest(),
            )
        },
        max_file_bytes=128 * 1024,
        max_files=5,
    )


def _repair_plan():
    return RepairPlan(
        repository="example/sample",
        target_ref="feature/delivery",
        base_commit_sha=COMMIT,
        summary="Validate arithmetic inputs before using them.",
        changes=[
            RepairPlanItem(
                file_path="src/math.py",
                source_refs=["pr:12:finding:0"],
                rationale="Validate inputs before arithmetic is evaluated.",
            )
        ],
    )


class FixtureSpecialists:
    def __init__(self, *, fail_quality=False, fail_ci=False):
        self.fail_quality = fail_quality
        self.fail_ci = fail_ci
        self.calls = []
        self.applied = []

    async def review(self, github, request):
        self.calls.append("review")
        return _review_report()

    async def code_quality(self, github, request):
        self.calls.append("code_quality")
        if self.fail_quality:
            raise RuntimeError("quality fixture failure")
        return _quality_report()

    async def ci_diagnosis(self, github, request):
        self.calls.append("ci_diagnosis")
        if self.fail_ci:
            raise RuntimeError("CI fixture failure")
        return _ci_report(request.ci_event)

    async def repair(self, github, request, store):
        self.calls.append("repair")
        return _repair_plan(), _proposal()

    async def apply_patch(
        self,
        github,
        proposal,
        approval_id,
        store,
        organization_id,
    ):
        assert organization_id == TEST_ORG_ID
        self.calls.append("apply_patch")
        self.applied.append((proposal.patch_digest, approval_id))
        return RepairApplicationResult(
            proposal_digest=proposal.patch_digest,
            status="applied",
            workspace_id="w" * 32,
        )

    async def verify(self, github, request, store):
        self.calls.append("verification")
        return VerificationReport(
            verification_id=request.verification_id,
            approval_id=request.approval_id,
            proposal_digest=request.proposal.patch_digest,
            repository=request.proposal.repository,
            base_commit_sha=request.proposal.base_commit_sha,
            status=VerificationStatus.VERIFIED,
            checks=[],
            original_failure_resolution="not_applicable",
        )


def _verification_request(proposal, approval_id=None):
    return VerificationRequest(
        proposal=proposal,
        approval_id=approval_id or uuid4(),
    )


@pytest.mark.asyncio
async def test_delivery_graph_routes_specialists_and_consolidates_reports():
    event = _ci_event()
    request = _request(
        run_code_quality=True,
        ci_event=event,
    )
    services = FixtureSpecialists()

    state = await run_delivery_orchestration_graph(
        object(),
        request,
        specialists=services,
    )

    assert services.calls == ["review", "code_quality", "ci_diagnosis"]
    assert state.report is not None
    assert state.report.status == DeliveryStatus.COMPLETED
    assert state.report.source_commit_sha == COMMIT
    assert state.report.review_report.head_sha == COMMIT
    assert state.report.code_quality_report.head_sha == COMMIT
    assert state.report.ci_report.source_commit_sha == COMMIT
    assert state.report.outcomes["repair_planning"].status == (
        SpecialistStatus.SKIPPED
    )


@pytest.mark.asyncio
async def test_failed_specialist_is_partial_not_successful():
    services = FixtureSpecialists(fail_quality=True)
    state = await run_delivery_orchestration_graph(
        object(),
        _request(run_code_quality=True),
        specialists=services,
    )

    assert state.report.status == DeliveryStatus.PARTIAL
    assert state.report.outcomes["pr_review"].status == SpecialistStatus.SUCCEEDED
    assert state.report.outcomes["code_quality"].status == SpecialistStatus.FAILED
    assert state.report.failure_details[0].error_category == "RuntimeError"


@pytest.mark.asyncio
async def test_repair_proposal_waits_for_apply_approval():
    services = FixtureSpecialists()
    request = _request(
        run_repair=True,
        target_ref="feature/delivery",
    )
    services.review = lambda github, request: _return_review_with_finding()

    state = await run_delivery_orchestration_graph(
        object(),
        request,
        specialists=services,
    )

    assert state.report.status == DeliveryStatus.AWAITING_APPROVAL
    assert state.report.required_approvals == ["apply_patch"]
    assert state.report.approval_transition == (
        ApprovalTransition.AWAITING_APPLY_PATCH
    )
    assert "apply_patch" not in services.calls


@pytest.mark.asyncio
async def test_repair_rejects_malformed_patch_digest():
    services = FixtureSpecialists()
    request = _request(
        run_repair=True,
        target_ref="feature/delivery",
    )
    services.review = lambda github, request: _return_review_with_finding()

    async def malformed_repair(github, repair_request, store):
        plan, proposal = await FixtureSpecialists().repair(
            github,
            repair_request,
            store,
        )
        return plan, proposal.model_copy(update={"patch_digest": "0" * 64})

    services.repair = malformed_repair
    state = await run_delivery_orchestration_graph(
        object(),
        request,
        specialists=services,
    )

    assert state.report.status == DeliveryStatus.PARTIAL
    assert state.report.patch_proposal is None
    assert state.report.outcomes["repair_planning"].status == (
        SpecialistStatus.FAILED
    )


async def _return_review_with_finding():
    return _review_report(findings=[_review_finding()])


@pytest.mark.asyncio
async def test_approved_patch_application_and_verification_are_separate_gates():
    proposal = _proposal()
    approval_id = uuid4()
    request = _request(
        run_review=False,
        approved_proposal=proposal,
        apply_approval_id=approval_id,
        apply_approved_patch=True,
    )
    services = FixtureSpecialists()

    state = await run_delivery_orchestration_graph(
        object(),
        request,
        specialists=services,
    )

    assert services.applied == [(proposal.patch_digest, str(approval_id))]
    assert services.calls == ["apply_patch", "verification"]
    assert state.report.status == DeliveryStatus.COMPLETED
    assert state.report.approval_transition == (
        ApprovalTransition.VERIFICATION_COMPLETED
    )
    assert state.report.verification_report.status == VerificationStatus.VERIFIED


def test_delivery_request_rejects_cross_commit_and_unapproved_application():
    event = _ci_event(sha="b" * 40)
    with pytest.raises(ValueError, match="commit"):
        _request(ci_event=event)
    with pytest.raises(ValueError, match="persisted approved proposal"):
        _request(apply_approved_patch=True)

    successful_event_data = _ci_event().model_dump(mode="json")
    successful_event_data["conclusion"] = "success"
    with pytest.raises(ValueError, match="terminal failing CI events"):
        _request(ci_event=CIWebhookEvent.model_validate(successful_event_data))


@pytest.mark.asyncio
async def test_checkpointed_orchestration_resumes_at_interrupted_node():
    services = FixtureSpecialists()
    request = _request(run_code_quality=True)
    checkpointer = MemorySaver()
    interrupted = build_delivery_orchestration_graph(
        object(),
        specialists=services,
        checkpointer=checkpointer,
        interrupt_before=["code_quality"],
    )
    config = {
        "configurable": {
            "thread_id": f"{TEST_ORG_ID}:{request.delivery_id}",
        },
    }
    await interrupted.ainvoke(
        DeliveryOrchestrationState(request=request),
        config=config,
    )
    checkpoint = await interrupted.aget_state(config)
    assert checkpoint.next == ("code_quality",)
    assert services.calls == ["review"]

    recovered = build_delivery_orchestration_graph(
        object(),
        specialists=services,
        checkpointer=checkpointer,
    )
    state = await invoke_or_resume_delivery_graph(recovered, request)

    assert services.calls == ["review", "code_quality"]
    assert state.report.status == DeliveryStatus.COMPLETED
    assert state.report.review_report.head_sha == COMMIT


@pytest.mark.asyncio
async def test_delivery_creation_is_idempotent_by_key_and_ci_delivery(
    delivery_store,
):
    store, _, _ = delivery_store
    request = _request(
        pull_number=None,
        run_review=False,
        ci_event=_ci_event("github-delivery-1"),
    )
    first, duplicate = _create_job(store, request, "event-key-0001")
    same_event = request.model_copy(update={"delivery_id": uuid4()})
    repeated, event_duplicate = _create_job(
        store,
        same_event,
        "event-key-0002",
    )

    assert duplicate is False
    assert event_duplicate is True
    assert repeated.job_id == first.job_id
    assert store.list_events(first.job_id)[0]["event_type"] == "queued"

    changed = request.model_copy(update={
        "ci_event": request.ci_event.model_copy(update={
            "workflow_name": "changed",
        })
    })
    with pytest.raises(DeliveryJobConflict, match="bound to another"):
        _create_job(store, changed, "event-key-0001")


@pytest.mark.asyncio
async def test_delivery_worker_bounds_concurrency_and_persists_results(
    delivery_store,
):
    store, _, _ = delivery_store
    requests = [
        _request(delivery_id=uuid4(), pull_number=20 + index)
        for index in range(3)
    ]
    for index, request in enumerate(requests):
        _create_job(store, request, f"worker-key-{index:04d}")

    active = 0
    maximum_active = 0

    async def workflow(request):
        nonlocal active, maximum_active
        active += 1
        maximum_active = max(maximum_active, active)
        await asyncio.sleep(0.03)
        active -= 1
        outcome = SpecialistOutcome(status=SpecialistStatus.SUCCEEDED)
        report = _delivery_report(
            request,
            status=DeliveryStatus.COMPLETED,
            outcomes={"pr_review": outcome},
        )
        return DeliveryOrchestrationState(
            request=request,
            status=DeliveryStatus.COMPLETED,
            report=report,
        )

    worker = DeliveryWorker(
        store,
        workflow_runner=workflow,
        worker_id="worker-a",
        max_concurrency=2,
    )

    assert await worker.run_once() == 2
    assert await worker.run_once() == 1
    assert maximum_active == 2
    assert all(
        store.get(request.delivery_id).status == DeliveryStatus.COMPLETED
        for request in requests
    )
    assert all(
        store.get(request.delivery_id).report is not None
        for request in requests
    )
    assert all(
        store.get(request.delivery_id).report.notification_status == "skipped"
        for request in requests
    )


def test_worker_slots_enforce_global_capacity_across_store_instances(
    delivery_store,
):
    store, sessions, _ = delivery_store
    second_store = SqlAlchemyDeliveryStore(sessions)
    first_slot = store.acquire_worker_slot(
        "worker-one",
        concurrency_limit=2,
        lease_seconds=60,
    )
    second_slot = second_store.acquire_worker_slot(
        "worker-two",
        concurrency_limit=2,
        lease_seconds=60,
    )

    assert first_slot is not None
    assert second_slot is not None
    assert store.acquire_worker_slot(
        "worker-three",
        concurrency_limit=2,
        lease_seconds=60,
    ) is None

    assert store.release_worker_slot(first_slot, "worker-one")
    assert second_store.acquire_worker_slot(
        "worker-three",
        concurrency_limit=2,
        lease_seconds=60,
    ) == first_slot


@pytest.mark.asyncio
async def test_notification_outbox_retries_provider_failure(delivery_store):
    store, sessions, _ = delivery_store
    request = _request()
    _create_job(store, request, "notify-key-0001")
    claimed = store.claim_next(
        "worker-notify",
        lease_seconds=60,
        max_attempts=2,
    )
    store.complete(
        str(request.delivery_id),
        _delivery_report(
            request,
            status=DeliveryStatus.COMPLETED,
            outcomes={
                "pr_review": SpecialistOutcome(
                    status=SpecialistStatus.SUCCEEDED,
                )
            },
        ),
        worker_id="worker-notify",
    )
    assert claimed["job"].job_id == request.delivery_id

    class FlakySink:
        calls = 0

        async def send(self, payload, *, idempotency_key):
            self.calls += 1
            if self.calls == 1:
                raise ConnectionError("provider unavailable")
            assert idempotency_key
            assert payload["status"] == DeliveryStatus.COMPLETED.value

    sink = FlakySink()
    worker = DeliveryWorker(
        store,
        notifier=sink,
        workflow_runner=lambda unused_request: None,
        worker_id="worker-notify-dispatch",
        max_concurrency=1,
    )
    assert await worker.dispatch_notifications() == 0

    with sessions.begin() as session:
        notification = session.query(DeliveryNotificationRecord).one()
        assert notification.status == "pending"
        assert notification.last_error_category == "ConnectionError"
        session.execute(
            update(DeliveryNotificationRecord)
            .where(
                DeliveryNotificationRecord.notification_id
                == notification.notification_id
            )
            .values(available_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        )

    assert await worker.dispatch_notifications() == 1
    with sessions() as session:
        assert session.query(DeliveryNotificationRecord).one().status == "sent"


def test_delivery_api_requires_oidc_and_deduplicates_requests(
    delivery_store,
    monkeypatch,
):
    store, sessions, _ = delivery_store
    principal = AuthenticatedPrincipal(
        issuer="https://issuer.test",
        subject="test-user",
        expires_at=4_000_000_000,
    )
    organization = OrganizationContext(
        organization_id=TEST_ORG_ID,
        slug="test-org",
        role=OrganizationRole.OWNER,
        max_concurrent_jobs=2,
        daily_job_limit=100,
    )
    monkeypatch.setattr(
        delivery_api,
        "get_platform_store",
        lambda: SqlAlchemyPlatformStore(sessions),
    )

    def create_job(
        payload,
        *,
        idempotency_key,
        organization_id,
        created_by_issuer,
        created_by_subject,
    ):
        return store.create(
            payload,
            idempotency_key,
            organization_id=organization_id,
            created_by_issuer=created_by_issuer,
            created_by_subject=created_by_subject,
        )

    monkeypatch.setattr(
        delivery_api,
        "create_delivery_job",
        create_job,
    )
    app = FastAPI()
    app.include_router(delivery_api.router)
    client = TestClient(app)
    request = _request()
    payload = request.model_dump(mode="json")

    legacy_token = client.post(
        "/jobs",
        json=payload,
        headers={
            "Idempotency-Key": "api-key-0001",
            "X-Delivery-Token": "legacy-token",
        },
    )
    assert legacy_token.status_code == 401

    app.dependency_overrides[current_principal] = lambda: principal
    app.dependency_overrides[current_organization] = lambda: organization

    headers = {
        "X-Organization-ID": TEST_ORG_ID,
        "Idempotency-Key": "api-key-0001",
    }
    created = client.post("/jobs", json=payload, headers=headers)
    duplicate = client.post("/jobs", json=payload, headers=headers)

    assert created.status_code == 202
    assert duplicate.status_code == 200
    assert created.json()["job_id"] == duplicate.json()["job_id"]


@pytest.mark.asyncio
async def test_delivery_worker_cancellation_and_timeout_are_terminal(
    delivery_store,
):
    store, _, _ = delivery_store
    started = asyncio.Event()

    async def blocking_workflow(request):
        started.set()
        await asyncio.Event().wait()

    request = _request()
    _create_job(store, request, "cancel-key-0001")
    worker = DeliveryWorker(
        store,
        workflow_runner=blocking_workflow,
        worker_id="worker-cancel",
        max_concurrency=1,
        job_timeout_seconds=2,
    )
    task = asyncio.create_task(worker.run_once())
    await asyncio.wait_for(started.wait(), timeout=1)
    cancellation = store.request_cancel(request.delivery_id)
    repeated_cancellation = store.request_cancel(request.delivery_id)
    assert cancellation.status == DeliveryStatus.CANCEL_REQUESTED
    assert repeated_cancellation.status == DeliveryStatus.CANCEL_REQUESTED
    await task
    assert store.get(request.delivery_id).status == DeliveryStatus.CANCELLED
    assert store.get(request.delivery_id).report.status == DeliveryStatus.CANCELLED

    timeout_request = _request(delivery_id=uuid4())

    async def slow_workflow(unused_request):
        await asyncio.sleep(2)

    _create_job(store, timeout_request, "timeout-key-001")
    timeout_worker = DeliveryWorker(
        store,
        workflow_runner=slow_workflow,
        worker_id="worker-timeout",
        max_concurrency=1,
        job_timeout_seconds=1,
    )
    await timeout_worker.run_once()
    timeout_job = store.get(timeout_request.delivery_id)
    assert timeout_job.status == DeliveryStatus.TIMED_OUT
    assert timeout_job.report.failure_details[0].status == (
        SpecialistStatus.TIMED_OUT
    )


@pytest.mark.asyncio
async def test_worker_retries_transient_failures_then_stops_at_limit(
    delivery_store,
):
    store, sessions, _ = delivery_store
    request = _request()
    _create_job(store, request, "retry-key-0001")
    calls = 0

    async def failed_workflow(unused_request):
        nonlocal calls
        calls += 1
        raise OSError("transient store interruption")

    worker = DeliveryWorker(
        store,
        workflow_runner=failed_workflow,
        worker_id="worker-retry",
        max_concurrency=1,
        max_attempts=2,
    )
    await worker.run_once()
    assert store.get(request.delivery_id).status == DeliveryStatus.PENDING
    with sessions.begin() as session:
        session.execute(
            update(DeliveryJobRecord)
            .where(DeliveryJobRecord.job_id == str(request.delivery_id))
            .values(available_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        )

    await worker.run_once()
    job = store.get(request.delivery_id)
    assert calls == 2
    assert job.status == DeliveryStatus.FAILED
    assert job.report.failure_details[0].error_category == "OSError"
    assert [event["event_type"] for event in store.list_events(job.job_id)] == [
        "queued",
        "started",
        "retry_scheduled",
        "started",
        "failed",
        "notifications_skipped",
    ]


@pytest.mark.asyncio
async def test_expired_worker_lease_recovers_then_exhausts_retry_limit(
    delivery_store,
):
    store, sessions, _ = delivery_store
    request = _request()
    _create_job(store, request, "lease-key-0001")
    first = store.claim_next(
        "worker-crashed",
        lease_seconds=30,
        max_attempts=2,
    )
    assert first["job"].attempts == 1
    with sessions.begin() as session:
        session.execute(
            update(DeliveryJobRecord)
            .where(DeliveryJobRecord.job_id == str(request.delivery_id))
            .values(
                lease_expires_at=datetime.now(timezone.utc)
                - timedelta(seconds=1)
            )
        )
    recovered = store.claim_next(
        "worker-restarted",
        lease_seconds=30,
        max_attempts=2,
    )
    assert recovered["job"].attempts == 2
    assert store.list_events(request.delivery_id)[-1]["event_type"] == "recovered"

    with sessions.begin() as session:
        session.execute(
            update(DeliveryJobRecord)
            .where(DeliveryJobRecord.job_id == str(request.delivery_id))
            .values(
                lease_expires_at=datetime.now(timezone.utc)
                - timedelta(seconds=1)
            )
        )
    assert store.claim_next(
        "worker-final",
        lease_seconds=30,
        max_attempts=2,
    ) is None
    job = store.get(request.delivery_id)
    assert job.status == DeliveryStatus.FAILED
    assert job.report.failure_details[0].error_category == "worker_lease_expired"


def test_cancel_requested_job_becomes_terminal_after_worker_lease_expires(
    delivery_store,
):
    store, sessions, _ = delivery_store
    request = _request()
    _create_job(store, request, "cancel-recovery-0001")
    store.claim_next(
        "worker-cancelled",
        lease_seconds=30,
        max_attempts=2,
    )
    store.request_cancel(request.delivery_id)

    with sessions.begin() as session:
        session.execute(
            update(DeliveryJobRecord)
            .where(DeliveryJobRecord.job_id == str(request.delivery_id))
            .values(
                lease_expires_at=datetime.now(timezone.utc)
                - timedelta(seconds=1)
            )
        )

    assert store.claim_next(
        "worker-restarted",
        lease_seconds=30,
        max_attempts=2,
    ) is None
    job = store.get(request.delivery_id)
    assert job.status == DeliveryStatus.CANCELLED
    assert job.report.status == DeliveryStatus.CANCELLED
    assert store.list_events(job.job_id)[-1]["event_type"] == "cancelled"


def _delivery_report(request, *, status, outcomes):
    now = datetime.now(timezone.utc)
    from app.modules.delivery.schemas import DeliveryReport

    return DeliveryReport(
        delivery_id=request.delivery_id,
        repository=request.repository,
        source_commit_sha=request.source_commit_sha,
        status=status,
        created_at=now,
        completed_at=now,
        outcomes=outcomes,
    )


def test_job_list_is_newest_first_and_scoped_to_the_organization(
    delivery_store,
    monkeypatch,
):
    store, sessions, _ = delivery_store
    other_org = "22222222-2222-4222-8222-222222222222"
    with sessions.begin() as session:
        session.add(PlatformOrganizationRecord(
            organization_id=other_org,
            slug="other-org",
            max_concurrent_jobs=2,
            daily_job_limit=100,
            created_by_issuer="https://issuer.test",
            created_by_subject="other-admin",
        ))
    review, _ = _create_job(store, _request(), "review-job")
    ci_job, _ = _create_job(
        store,
        _request(pull_number=None, run_review=False, ci_event=_ci_event()),
        "ci-failure-job",
    )
    with sessions.begin() as session:
        record = session.get(DeliveryJobRecord, str(review.job_id))
        record.created_at -= timedelta(minutes=1)
        record.report = {
            "review_report": {"findings": [{}, {}]},
            "patch_proposal": {},
        }

    monkeypatch.setattr(delivery_api, "get_delivery_store", lambda: store)
    organization = {"id": TEST_ORG_ID}
    app = FastAPI()
    app.include_router(delivery_api.router, prefix="/api/v1/delivery")
    app.dependency_overrides[current_organization] = lambda: (
        OrganizationContext(
            organization_id=organization["id"],
            slug="any",
            role=OrganizationRole.VIEWER,
            max_concurrent_jobs=2,
            daily_job_limit=100,
        )
    )
    client = TestClient(app)
    jobs = client.get("/api/v1/delivery/jobs").json()
    assert [job["job_id"] for job in jobs] == [
        str(ci_job.job_id),
        str(review.job_id),
    ]
    assert jobs[0]["trigger"] == "ci_failure"
    assert jobs[1]["trigger"] == "pull_request"
    assert jobs[1]["repository"] == "example/sample"
    assert jobs[1]["findings"] == 2
    assert jobs[1]["has_proposed_fix"] is True
    assert len(client.get("/api/v1/delivery/jobs?limit=1").json()) == 1
    organization["id"] = other_org
    assert client.get("/api/v1/delivery/jobs").json() == []
