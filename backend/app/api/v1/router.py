
from fastapi import APIRouter

from app.api.v1.reviews import router as reviews_router
from app.api.v1.quality import router as quality_router
from app.api.v1.webhooks.github import router as github_webhook_router
from app.api.v1.delivery import router as delivery_router


api_router = APIRouter()

api_router.include_router(
    github_webhook_router,
    prefix="/webhooks",
    tags=["GitHub Webhooks"],
)

api_router.include_router(
    reviews_router,
    prefix="/reviews",
    tags=["AI Reviews"],
)

api_router.include_router(
    quality_router,
    prefix="/quality",
    tags=["Code Quality"],
)

api_router.include_router(
    delivery_router,
    prefix="/delivery",
    tags=["Delivery Orchestration"],
)
