import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.v1.router import api_router
from app.core.config import settings
from app.modules.delivery.worker import get_delivery_worker


@asynccontextmanager
async def lifespan(_: FastAPI):
    worker_task = None
    worker = None
    if settings.delivery_worker_enabled:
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


app = FastAPI(title="AI Delivery Engineer", lifespan=lifespan)
app.include_router(api_router, prefix="/api/v1")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
