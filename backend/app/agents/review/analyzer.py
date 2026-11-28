
from typing import Any

from app.agents.review.prompts import build_review_prompt
from app.integrations.gemini.client import GeminiClient
from app.modules.reviews.schemas import ReviewDraft


async def analyze_pull_request(
    context: dict[str, Any],
    gemini: GeminiClient,
) -> ReviewDraft:
    prompt = build_review_prompt(context)

    return await gemini.generate_review(prompt)
