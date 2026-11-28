import asyncio
import logging
from enum import Enum
from typing import Any, Awaitable, Callable, TypeVar

from pydantic import BaseModel, ConfigDict, Field

logger = logging.getLogger(__name__)
T = TypeVar("T")


class WorkflowOperationError(RuntimeError):
    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category


class WorkflowStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"


class WorkflowError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str
    message: str
    retryable: bool = False


class RetryPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_attempts: int = Field(default=3, ge=1, le=10)
    timeout_seconds: float = Field(default=60.0, gt=0)
    backoff_seconds: float = Field(default=1.0, ge=0)


class WorkflowState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_id: str
    status: WorkflowStatus = WorkflowStatus.PENDING
    attempt: int = 0
    error: WorkflowError | None = None


async def run_with_retry(
    operation: Callable[[], Awaitable[T]],
    *,
    policy: RetryPolicy,
    operation_name: str,
) -> T:
    last_error: BaseException | None = None
    last_category = "unknown"

    for attempt in range(1, policy.max_attempts + 1):
        try:
            return await asyncio.wait_for(
                operation(),
                timeout=policy.timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            last_error = exc
            category = "timeout"
            retryable = attempt < policy.max_attempts
            logger.warning(
                "Workflow operation timed out",
                extra={
                    "operation": operation_name,
                    "attempt": attempt,
                    "retryable": retryable,
                },
            )
        except Exception as exc:
            last_error = exc
            category = exc.__class__.__name__
            last_category = category
            retryable = attempt < policy.max_attempts
            logger.warning(
                "Workflow operation failed",
                extra={
                    "operation": operation_name,
                    "attempt": attempt,
                    "retryable": retryable,
                    "error_category": category,
                },
            )

        if attempt < policy.max_attempts:
            await asyncio.sleep(policy.backoff_seconds * attempt)

    if isinstance(last_error, asyncio.TimeoutError):
        raise TimeoutError(
            f"{operation_name} timed out after "
            f"{policy.max_attempts} attempts"
        ) from last_error

    raise WorkflowOperationError(
        last_category,
        f"{operation_name} failed after "
        f"{policy.max_attempts} attempts: {last_error}",
    ) from last_error
