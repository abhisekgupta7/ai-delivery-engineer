import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, func, inspect, select, update
from sqlalchemy.orm import sessionmaker
from sqlalchemy.orm.session import Session

from app.db.models import (
    DeliveryJobRecord,
    PlatformMembershipRecord,
    PlatformOrganizationRecord,
)
from app.modules.ci.delivery_store import SqlAlchemyWebhookDeliveryStore
from app.modules.delivery.schemas import DeliveryRequest
from app.modules.delivery.store import SqlAlchemyDeliveryStore
from app.modules.platform_auth.schemas import (
    AuthenticatedPrincipal,
    CreateOrganizationRequest,
)
from app.modules.platform_auth.store import (
    PlatformAuthorizationError,
    SqlAlchemyPlatformStore,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
DATABASE_URL = os.getenv("ADE_POSTGRES_TEST_URL")

pytestmark = pytest.mark.skipif(
    not DATABASE_URL,
    reason="Set ADE_POSTGRES_TEST_URL to an isolated PostgreSQL test database.",
)


@pytest.fixture(scope="session")
def postgres_engine():
    assert DATABASE_URL is not None
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)
    if engine.dialect.name != "postgresql":
        pytest.fail("ADE_POSTGRES_TEST_URL must use PostgreSQL.")

    os.environ["REPOSITORY_INTELLIGENCE_DATABASE_URL"] = DATABASE_URL
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    command.upgrade(config, "head")
    yield engine
    engine.dispose()


@pytest.fixture
def tenant(postgres_engine):
    sessions = sessionmaker(postgres_engine)
    organization_id = str(uuid4())
    with sessions.begin() as session:
        session.add(PlatformOrganizationRecord(
            organization_id=organization_id,
            slug=f"phase8-{uuid4().hex}",
            max_concurrent_jobs=1,
            daily_job_limit=100,
            created_by_issuer="https://issuer.example",
            created_by_subject="postgres-test",
        ))
    return organization_id, sessions, SqlAlchemyDeliveryStore(sessions)


def _request() -> DeliveryRequest:
    return DeliveryRequest(
        owner="example",
        repo="postgres-test",
        installation_id=987654,
        source_commit_sha="a" * 40,
        pull_number=1,
        run_review=True,
    )


def _create(store, organization_id: str, request: DeliveryRequest, key: str):
    return store.create(
        request,
        key,
        organization_id=organization_id,
        created_by_issuer="https://issuer.example",
        created_by_subject="postgres-test",
    )


def _clear_active_jobs(sessions):
    with sessions.begin() as session:
        session.execute(
            update(DeliveryJobRecord)
            .where(
                DeliveryJobRecord.status.in_([
                    "pending",
                    "running",
                    "cancel_requested",
                ])
            )
            .values(
                status="completed",
                lease_expires_at=None,
                worker_id=None,
            )
        )


def test_postgres_migrations_and_idempotent_delivery(
    postgres_engine,
    tenant,
):
    organization_id, _, store = tenant
    tables = set(inspect(postgres_engine).get_table_names())
    assert {
        "platform_organizations",
        "platform_memberships",
        "delivery_jobs",
        "delivery_worker_slots",
        "repair_approvals",
        "verification_runs",
    } <= tables

    request = _request()
    key = f"phase8-idempotent-{uuid4()}"
    first, first_duplicate = _create(store, organization_id, request, key)
    second, second_duplicate = _create(store, organization_id, request, key)
    assert not first_duplicate
    assert second_duplicate
    assert first.job_id == second.job_id


def test_postgres_concurrent_job_claim_respects_tenant_limit(tenant):
    organization_id, sessions, store = tenant
    _clear_active_jobs(sessions)
    requests = [_request(), _request()]
    for request in requests:
        _create(store, organization_id, request, f"claim-{uuid4()}")

    def claim(worker_id: str):
        return store.claim_next(
            worker_id,
            lease_seconds=60,
            max_attempts=3,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(claim, ["pg-worker-a", "pg-worker-b"]))
    assert sum(result is not None for result in results) == 1


def test_postgres_expired_worker_lease_is_reclaimed(tenant):
    organization_id, sessions, store = tenant
    _clear_active_jobs(sessions)
    request = _request()
    _create(store, organization_id, request, f"recovery-{uuid4()}")

    first = store.claim_next(
        "interrupted-worker",
        lease_seconds=60,
        max_attempts=3,
    )
    assert first is not None
    with sessions.begin() as session:
        record = session.get(DeliveryJobRecord, str(request.delivery_id))
        record.lease_expires_at = datetime.now(timezone.utc) - timedelta(
            seconds=1
        )

    recovered = store.claim_next(
        "recovery-worker",
        lease_seconds=60,
        max_attempts=3,
    )
    assert recovered is not None
    assert recovered["job"].job_id == request.delivery_id
    assert recovered["job"].attempts == 2
    assert recovered["job"].status.value == "running"


def test_postgres_worker_slots_enforce_global_capacity(tenant):
    _, _, store = tenant
    owners = [f"phase8-slot-{uuid4()}" for _ in range(12)]
    acquired = []

    def acquire(owner: str):
        return owner, store.acquire_worker_slot(
            owner,
            concurrency_limit=2,
            lease_seconds=60,
        )

    try:
        with ThreadPoolExecutor(max_workers=len(owners)) as executor:
            results = list(executor.map(acquire, owners))
        acquired = [(owner, slot) for owner, slot in results if slot is not None]
        assert len(acquired) == 2
        assert len({slot for _, slot in acquired}) == 2
    finally:
        for owner, slot in acquired:
            store.release_worker_slot(slot, owner)


def test_postgres_transaction_rollback_leaves_no_membership(postgres_engine):
    store = SqlAlchemyPlatformStore(sessionmaker(postgres_engine))
    owner = AuthenticatedPrincipal(
        issuer="https://issuer.example",
        subject=f"rollback-owner-{uuid4()}",
        expires_at=4_102_444_800,
    )
    slug = f"rollback-{uuid4().hex}"

    def fail_before_commit(session):
        if any(
            isinstance(record, PlatformOrganizationRecord)
            and record.slug == slug
            for record in session.identity_map.values()
        ):
            raise RuntimeError("Injected commit failure.")

    event.listen(Session, "before_commit", fail_before_commit)
    try:
        with pytest.raises(RuntimeError, match="Injected commit failure"):
            store.create_organization(
                CreateOrganizationRequest(slug=slug),
                owner,
            )
    finally:
        event.remove(Session, "before_commit", fail_before_commit)

    with sessionmaker(postgres_engine)() as session:
        organizations = session.scalar(
            select(func.count())
            .select_from(PlatformOrganizationRecord)
            .where(PlatformOrganizationRecord.slug == slug)
        )
        memberships = session.scalar(
            select(func.count())
            .select_from(PlatformMembershipRecord)
            .where(PlatformMembershipRecord.subject == owner.subject)
        )
    assert organizations == 0
    assert memberships == 0


def test_postgres_membership_is_tenant_scoped(postgres_engine):
    platform = SqlAlchemyPlatformStore(sessionmaker(postgres_engine))
    owner = AuthenticatedPrincipal(
        issuer="https://issuer.example",
        subject=f"tenant-owner-{uuid4()}",
        expires_at=4_102_444_800,
    )
    organization = platform.create_organization(
        CreateOrganizationRequest(slug=f"tenant-{uuid4().hex}"),
        owner,
    )
    assert (
        platform.get_context(organization.organization_id, owner).role.value
        == "owner"
    )
    with pytest.raises(PlatformAuthorizationError):
        platform.get_context(
            organization.organization_id,
            AuthenticatedPrincipal(
                issuer=owner.issuer,
                subject=f"other-user-{uuid4()}",
                expires_at=owner.expires_at,
            ),
        )


def test_postgres_webhook_delivery_deduplicates_and_retries_failed(
    postgres_engine,
):
    store = SqlAlchemyWebhookDeliveryStore(
        sessionmaker(postgres_engine),
        retention_days=30,
    )
    delivery_id = f"phase8-{uuid4()}"
    args = (
        delivery_id,
        "workflow_run",
        "completed",
        "github:12345",
        "b" * 40,
        60,
    )
    assert store.claim(*args)
    assert not store.claim(*args)
    store.finish(delivery_id, "failed", "TransientTestError")
    assert store.claim(*args)
    store.finish(delivery_id, "processed")
    assert not store.claim(*args)


def test_postgres_checkpoint_survives_process_restart():
    assert DATABASE_URL is not None
    script = """
import asyncio
import os
from typing import TypedDict
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, StateGraph
from sqlalchemy.engine import make_url

class State(TypedDict):
    value: str

async def persist(state: State) -> State:
    return state

async def main():
    url = make_url(os.environ["ADE_POSTGRES_TEST_URL"]).set(
        drivername="postgresql"
    ).render_as_string(hide_password=False)
    thread_id = os.environ["ADE_CHECKPOINT_THREAD_ID"]
    config = {"configurable": {"thread_id": thread_id}}
    builder = StateGraph(State)
    builder.add_node("persist", persist)
    builder.set_entry_point("persist")
    builder.add_edge("persist", END)
    async with AsyncPostgresSaver.from_conn_string(url) as saver:
        await saver.setup()
        graph = builder.compile(checkpointer=saver)
        if os.environ["ADE_CHECKPOINT_ACTION"] == "write":
            await graph.ainvoke({"value": "durable-state"}, config=config)
        else:
            recovered = await graph.aget_state(config)
            print(recovered.values["value"])

asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
"""
    thread_id = f"phase8-recovery-{uuid4()}"
    environment = os.environ.copy()
    environment["ADE_CHECKPOINT_THREAD_ID"] = thread_id
    for action in ("write", "read"):
        environment["ADE_CHECKPOINT_ACTION"] = action
        result = subprocess.run(
            [sys.executable, "-c", script],
            check=True,
            capture_output=True,
            text=True,
            env=environment,
        )
    assert result.stdout.strip() == "durable-state"
