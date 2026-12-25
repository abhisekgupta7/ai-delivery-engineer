import asyncio
import hmac
import os
import re
import shutil
import subprocess
import sys
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Response
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError

from app.api.v1.router import api_router
from app.core.logging import configure_logging
from app.core.metrics import (
    increment,
    observe,
    render_prometheus,
    set_gauge,
)
from app.core.config import settings
from app.integrations.github.auth import get_private_key
from app.modules.delivery.store import get_delivery_store
from app.modules.delivery.worker import get_delivery_worker


EXPECTED_SCHEMA_REVISION = "0007_model_usage_budget"
_DIGEST_PINNED_IMAGE = re.compile(
    r"[A-Za-z0-9./:_-]+@sha256:[0-9a-f]{64}"
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_logging()
    worker_task = None
    worker = None
    if settings.delivery_worker_enabled:
        _require_worker_compatible_event_loop()
        worker = get_delivery_worker()
        worker_task = asyncio.create_task(worker.run_forever())
    try:
        yield
    finally:
        if worker_task is not None:
            worker_task.cancel()
            await asyncio.gather(worker_task, return_exceptions=True)
        if worker is not None:
            await worker.stop()


def _require_worker_compatible_event_loop() -> None:
    if sys.platform != "win32":
        return
    if isinstance(asyncio.get_running_loop(), asyncio.ProactorEventLoop):
        raise RuntimeError(
            "The delivery worker cannot use the default Windows event loop. "
            "Start the API with `python -m app` instead of `uvicorn`."
        )


app = FastAPI(title="AI Delivery Engineer", lifespan=lifespan)
app.include_router(api_router, prefix="/api/v1")


@app.middleware("http")
async def collect_request_metrics(request, call_next):
    started = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        route = request.scope.get("route")
        route_path = getattr(route, "path", "unmatched")
        labels = {
            "method": request.method,
            "route": str(route_path),
            "status": str(status_code),
        }
        increment("ade_http_requests_total", labels=labels)
        observe(
            "ade_http_request_duration_seconds",
            time.perf_counter() - started,
            labels={"method": request.method, "route": str(route_path)},
        )


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
@app.get("/health/ready")
def readiness(response: Response) -> dict[str, object]:
    checks = {
        "oidc": all(os.getenv(key, "").strip() for key in (
            "OIDC_ISSUER",
            "OIDC_AUDIENCE",
            "OIDC_JWKS_URL",
        )),
        "github_app": _github_configuration_ready(),
        "ai_provider": (
            not settings.review_enabled
            and not settings.code_quality_enabled
            and not settings.ci_diagnosis_enabled
            or bool(settings.gemini_api_key)
        ),
        "database": _database_ready(),
    }
    # Verification is optional: it only gates readiness once configured.
    verification_configured = bool(
        settings.verification_python_image
        or settings.verification_node_image
    )
    if verification_configured:
        checks["verification_images"] = _verification_images_ready()
        checks["docker_runtime"] = _docker_runtime_ready()
    is_ready = all(checks.values())
    response.status_code = 200 if is_ready else 503
    return {
        "status": "ready" if is_ready else "not_ready",
        "checks": {
            name: "ok" if healthy else "unavailable"
            for name, healthy in checks.items()
        },
        "verification": (
            "configured" if verification_configured else "not_configured"
        ),
    }


@app.get("/metrics", include_in_schema=False)
def metrics(authorization: str | None = Header(None)) -> Response:
    # Set METRICS_TOKEN wherever this address can be reached from outside.
    token = os.getenv("METRICS_TOKEN", "").strip()
    if token and not hmac.compare_digest(
        (authorization or "").encode(),
        f"Bearer {token}".encode(),
    ):
        raise HTTPException(status_code=401, detail="Metrics need a token.")
    try:
        current = get_delivery_store().operational_metrics()
        set_metrics_gauges(current)
    except (RuntimeError, SQLAlchemyError):
        increment("ade_metrics_collection_errors_total")
    return Response(
        content=render_prometheus(),
        media_type="text/plain; version=0.0.4",
    )


def set_metrics_gauges(values: dict[str, int | float]) -> None:
    names = {
        "queue_depth": "ade_delivery_queue_depth",
        "active_leases": "ade_delivery_active_leases",
        "failures_24h": "ade_delivery_failures_24h",
        "oldest_pending_seconds": "ade_delivery_oldest_pending_seconds",
    }
    for key, name in names.items():
        set_gauge(name, float(values[key]))


def _github_configuration_ready() -> bool:
    app_id = os.getenv("GITHUB_APP_ID", "").strip()
    webhook_secret = os.getenv("GITHUB_WEBHOOK_SECRET", "").strip()
    if not app_id.isdigit() or not webhook_secret:
        return False
    try:
        return "PRIVATE KEY" in get_private_key()
    except (OSError, RuntimeError, UnicodeDecodeError):
        return False


def _database_ready() -> bool:
    database_url = os.getenv("REPOSITORY_INTELLIGENCE_DATABASE_URL")
    if not database_url:
        return False
    try:
        parsed = make_url(database_url)
    except ArgumentError:
        return False
    if parsed.drivername not in {"postgresql", "postgresql+psycopg"}:
        return False
    try:
        engine = create_engine(
            database_url,
            pool_pre_ping=True,
            connect_args={"connect_timeout": 3},
        )
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one_or_none()
        return revision == EXPECTED_SCHEMA_REVISION
    except (ArgumentError, SQLAlchemyError):
        return False
    finally:
        if "engine" in locals():
            engine.dispose()


def _verification_images_ready() -> bool:
    return all(
        _DIGEST_PINNED_IMAGE.fullmatch(image)
        for image in (
            settings.verification_python_image,
            settings.verification_node_image,
        )
        if image
    )


def _docker_runtime_ready() -> bool:
    executable = shutil.which("docker")
    if executable is None:
        return False
    try:
        result = subprocess.run(
            [executable, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            check=False,
            timeout=3,
            text=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and bool(result.stdout.strip())
