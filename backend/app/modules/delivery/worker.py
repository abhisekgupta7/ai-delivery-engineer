import asyncio
import logging
import os
import socket
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import Awaitable, Callable

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy.engine import make_url

from app.core.config import (
    settings,
    validate_delivery_settings,
)
from app.core.metrics import increment, observe, set_gauge
from app.integrations.github.auth import get_installation_access_token
from app.integrations.github.client import GitHubClient
from app.modules.delivery.notifications import (
    DeliveryNotificationSink,
    NullDeliveryNotificationSink,
)
from app.modules.delivery.schemas import (
    DeliveryReport,
    DeliveryRequest,
    DeliveryStatus,
    SpecialistOutcome,
    SpecialistStatus,
)
from app.modules.delivery.store import (
    SqlAlchemyDeliveryStore,
    get_delivery_store,
)
from app.modules.platform_auth.usage import model_usage_organization
from app.workflows.delivery_orchestration import (
    DeliveryOrchestrationState,
    DeliverySpecialists,
    build_delivery_orchestration_graph,
    invoke_or_resume_delivery_graph,
)

logger = logging.getLogger(__name__)

WorkflowRunner = Callable[
    [DeliveryRequest],
    Awaitable[DeliveryOrchestrationState],
]


def _postgres_connection_string() -> str:
    value = os.getenv("REPOSITORY_INTELLIGENCE_DATABASE_URL")
    if not value:
        raise RuntimeError(
            "Delivery workers require REPOSITORY_INTELLIGENCE_DATABASE_URL."
        )
    url = make_url(value)
    if url.drivername not in {"postgresql", "postgresql+psycopg"}:
        raise RuntimeError(
            "Durable delivery checkpoints require a PostgreSQL database."
        )
    return url.set(drivername="postgresql").render_as_string(
        hide_password=False
    )


class DeliveryWorker:
    def __init__(
        self,
        store: SqlAlchemyDeliveryStore,
        *,
        worker_id: str | None = None,
        notifier: DeliveryNotificationSink | None = None,
        workflow_runner: WorkflowRunner | None = None,
        specialists: DeliverySpecialists | None = None,
        max_concurrency: int | None = None,
        max_attempts: int | None = None,
        lease_seconds: int | None = None,
        job_timeout_seconds: int | None = None,
        poll_interval_seconds: float | None = None,
    ) -> None:
        validate_delivery_settings()
        self.store = store
        self.worker_id = worker_id or (
            f"{socket.gethostname()}-{uuid.uuid4().hex[:12]}"
        )
        self.notifier = notifier or NullDeliveryNotificationSink()
        self.workflow_runner = workflow_runner
        self.specialists = specialists
        self.max_concurrency = (
            settings.delivery_max_concurrency
            if max_concurrency is None
            else max_concurrency
        )
        self.max_attempts = (
            settings.delivery_max_attempts
            if max_attempts is None
            else max_attempts
        )
        self.lease_seconds = (
            settings.delivery_job_lease_seconds
            if lease_seconds is None
            else lease_seconds
        )
        self.job_timeout_seconds = (
            settings.delivery_job_timeout_seconds
            if job_timeout_seconds is None
            else job_timeout_seconds
        )
        self.poll_interval_seconds = (
            settings.delivery_poll_interval_seconds
            if poll_interval_seconds is None
            else poll_interval_seconds
        )
        if not 1 <= self.max_concurrency <= 32:
            raise ValueError("Worker concurrency must be between 1 and 32.")
        if not 1 <= self.max_attempts <= 10:
            raise ValueError("Worker max attempts must be between 1 and 10.")
        if not 1 <= self.job_timeout_seconds <= 7200:
            raise ValueError("Worker job timeout must be between 1 and 7200.")
        if self.lease_seconds <= self.job_timeout_seconds:
            raise ValueError("Worker lease must exceed the job timeout.")
        if not 0.1 <= self.poll_interval_seconds <= 60:
            raise ValueError(
                "Worker poll interval must be between 0.1 and 60."
            )
        self._stop = asyncio.Event()
        self._active: set[asyncio.Task] = set()

    async def run_once(self) -> int:
        claimed = []
        for _ in range(self.max_concurrency):
            slot_owner = f"{self.worker_id[:64]}:{uuid.uuid4().hex}"
            slot_id = await asyncio.to_thread(
                self.store.acquire_worker_slot,
                slot_owner,
                concurrency_limit=self.max_concurrency,
                lease_seconds=self.lease_seconds,
            )
            if slot_id is None:
                break
            try:
                job = await asyncio.to_thread(
                    self.store.claim_next,
                    slot_owner,
                    lease_seconds=self.lease_seconds,
                    max_attempts=self.max_attempts,
                )
            except BaseException:
                await asyncio.to_thread(
                    self.store.release_worker_slot,
                    slot_id,
                    slot_owner,
                )
                raise
            if job is None:
                await asyncio.to_thread(
                    self.store.release_worker_slot,
                    slot_id,
                    slot_owner,
                )
                break
            claimed.append((job, slot_owner, slot_id))
        if not claimed:
            await self.dispatch_notifications()
            return 0
        tasks = [
            asyncio.create_task(self._run_claimed(item[0], item[1], item[2]))
            for item in claimed
        ]
        self._active.update(tasks)
        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for result in results:
                if isinstance(result, BaseException) and not isinstance(
                    result,
                    asyncio.CancelledError,
                ):
                    logger.error(
                        "Delivery worker task exited unexpectedly",
                        extra={"error_category": result.__class__.__name__},
                    )
        finally:
            self._active.difference_update(tasks)
        increment("ade_delivery_jobs_claimed_total", len(claimed))
        await self.dispatch_notifications()
        return len(claimed)

    async def run_forever(self) -> None:
        self._stop.clear()
        set_gauge("ade_delivery_worker_up", 1)
        try:
            while not self._stop.is_set():
                try:
                    claimed = await self.run_once()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    increment(
                        "ade_delivery_worker_poll_errors_total",
                        labels={"category": exc.__class__.__name__},
                    )
                    logger.error(
                        "Delivery worker polling failed",
                        extra={"error_category": exc.__class__.__name__},
                    )
                    claimed = 0
                if claimed == 0:
                    try:
                        await asyncio.wait_for(
                            self._stop.wait(),
                            timeout=self.poll_interval_seconds,
                        )
                    except asyncio.TimeoutError:
                        continue
            active = list(self._active)
            for task in active:
                task.cancel()
            if active:
                await asyncio.gather(*active, return_exceptions=True)
        finally:
            set_gauge("ade_delivery_worker_up", 0)

    async def stop(self) -> None:
        self._stop.set()
        active = list(self._active)
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)

    async def dispatch_notifications(self) -> int:
        if isinstance(self.notifier, NullDeliveryNotificationSink):
            return await asyncio.to_thread(
                self.store.skip_pending_notifications
            )
        sent = 0
        for _ in range(self.max_concurrency):
            notification = await asyncio.to_thread(
                self.store.claim_notification,
                lease_seconds=self.lease_seconds,
                max_attempts=5,
            )
            if notification is None:
                break
            notification_id = notification["notification_id"]
            try:
                await self.notifier.send(
                    notification["payload"],
                    idempotency_key=notification_id,
                )
                await asyncio.to_thread(
                    self.store.finish_notification,
                    notification_id,
                    success=True,
                )
                sent += 1
            except Exception as exc:
                increment(
                    "ade_delivery_job_errors_total",
                    labels={"category": exc.__class__.__name__},
                )
                await asyncio.to_thread(
                    self.store.finish_notification,
                    notification_id,
                    success=False,
                    error_category=exc.__class__.__name__,
                    max_attempts=5,
                )
                logger.warning(
                    "Delivery notification failed",
                    extra={
                        "notification_id": notification_id,
                        "error_category": exc.__class__.__name__,
                    },
                )
        return sent

    async def _run_claimed(
        self,
        claimed: dict,
        worker_id: str,
        slot_id: int,
    ) -> None:
        job = claimed["job"]
        request = claimed["request"]
        started = time.perf_counter()
        if request.organization_id is None:
            task = asyncio.create_task(self._invoke(request))
        else:
            with model_usage_organization(request.organization_id):
                task = asyncio.create_task(self._invoke(request))
        deadline = asyncio.get_running_loop().time() + (
            self.job_timeout_seconds
        )
        try:
            while not task.done():
                if await asyncio.to_thread(
                    self.store.is_cancel_requested,
                    str(job.job_id),
                ):
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    report = self._terminal_report(
                        request,
                        DeliveryStatus.CANCELLED,
                        SpecialistStatus.CANCELLED,
                        "cancelled",
                    )
                    await asyncio.to_thread(
                        self.store.complete,
                        str(job.job_id),
                        report,
                        worker_id=worker_id,
                    )
                    return
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    report = self._terminal_report(
                        request,
                        DeliveryStatus.TIMED_OUT,
                        SpecialistStatus.TIMED_OUT,
                        "orchestration_timeout",
                    )
                    await asyncio.to_thread(
                        self.store.complete,
                        str(job.job_id),
                        report,
                        worker_id=worker_id,
                    )
                    return
                done, _ = await asyncio.wait(
                    {task},
                    timeout=min(0.5, remaining),
                )
                if done:
                    break

            state = task.result()
            if state.report is None:
                raise RuntimeError(
                    "Delivery graph returned without a report."
                )
            await asyncio.to_thread(
                self.store.complete,
                str(job.job_id),
                state.report,
                worker_id=worker_id,
            )
            increment(
                "ade_delivery_jobs_completed_total",
                labels={"status": state.report.status.value},
            )
            logger.info(
                "Delivery job finished",
                extra={
                    "job_id": str(job.job_id),
                    "worker_id": self.worker_id,
                    "repository": request.repository,
                    "source_commit_sha": request.source_commit_sha,
                    "status": state.report.status.value,
                },
            )
        except asyncio.CancelledError:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            raise
        except Exception as exc:
            status = await asyncio.to_thread(
                self.store.retry_or_fail,
                str(job.job_id),
                worker_id=worker_id,
                error_category=exc.__class__.__name__,
                max_attempts=self.max_attempts,
            )
            logger.error(
                "Delivery job execution failed",
                extra={
                    "job_id": str(job.job_id),
                    "worker_id": self.worker_id,
                    "error_category": exc.__class__.__name__,
                    "lifecycle_status": status.value,
                },
            )
        finally:
            observe(
                "ade_delivery_job_execution_seconds",
                time.perf_counter() - started,
            )
            released = await asyncio.to_thread(
                self.store.release_worker_slot,
                slot_id,
                worker_id,
            )
            if not released:
                logger.error(
                    "Delivery worker concurrency slot could not be released",
                    extra={
                        "job_id": str(job.job_id),
                        "worker_id": self.worker_id,
                        "slot_id": slot_id,
                    },
                )

    async def _invoke(
        self,
        request: DeliveryRequest,
    ) -> DeliveryOrchestrationState:
        if self.workflow_runner is not None:
            return await self.workflow_runner(request)
        token_data = await get_installation_access_token(
            request.installation_id
        )
        async with GitHubClient(
            access_token=token_data["token"]
        ) as github:
            connection_string = _postgres_connection_string()
            async with AsyncPostgresSaver.from_conn_string(
                connection_string
            ) as checkpointer:
                await checkpointer.setup()
                graph = build_delivery_orchestration_graph(
                    github,
                    specialists=self.specialists,
                    checkpointer=checkpointer,
                )
                return await invoke_or_resume_delivery_graph(
                    graph,
                    request,
                )

    @staticmethod
    def _terminal_report(
        request: DeliveryRequest,
        status: DeliveryStatus,
        specialist_status: SpecialistStatus,
        error_category: str,
    ) -> DeliveryReport:
        now = datetime.now(timezone.utc)
        outcome = SpecialistOutcome(
            status=specialist_status,
            attempts=1,
            error_category=error_category,
            message=(
                "Delivery orchestration was cancelled."
                if status == DeliveryStatus.CANCELLED
                else "Delivery orchestration exceeded its time limit."
            ),
        )
        return DeliveryReport(
            delivery_id=request.delivery_id,
            repository=request.repository,
            source_commit_sha=request.source_commit_sha,
            status=status,
            created_at=now,
            completed_at=now,
            outcomes={"orchestrator": outcome},
            failure_details=(
                [outcome]
                if status == DeliveryStatus.TIMED_OUT
                else []
            ),
        )


_default_worker: DeliveryWorker | None = None


def get_delivery_worker() -> DeliveryWorker:
    global _default_worker
    if _default_worker is None:
        _default_worker = DeliveryWorker(get_delivery_store())
    return _default_worker


async def run_delivery_worker() -> None:
    _postgres_connection_string()
    await get_delivery_worker().run_forever()


if __name__ == "__main__":
    try:
        # psycopg's async mode does not support the Windows default loop.
        asyncio.run(
            run_delivery_worker(),
            loop_factory=(
                asyncio.SelectorEventLoop
                if sys.platform == "win32"
                else None
            ),
        )
    except KeyboardInterrupt:
        logger.info("Delivery worker stopped")
