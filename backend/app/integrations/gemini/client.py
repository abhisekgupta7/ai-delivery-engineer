
from typing import TypeVar

from pydantic import BaseModel

from app.core.model import create_gemini_chat_model
from app.core.observability import configure_langsmith
from app.modules.code_quality.schemas import CodeQualityDraft
from app.modules.reviews.schemas import ReviewDraft

StructuredModel = TypeVar("StructuredModel", bound=BaseModel)


class GeminiAPIError(Exception):
    """Raised when Gemini structured generation fails."""


class GeminiClient:
    def __init__(self) -> None:
        configure_langsmith()
        self._model = create_gemini_chat_model()
        self._structured_model = self._model.with_structured_output(
            ReviewDraft
        )

    async def generate_structured(
        self,
        prompt: str,
        schema: type[StructuredModel],
    ) -> StructuredModel:
        try:
            structured_model = (
                self._structured_model
                if schema is ReviewDraft
                else self._model.with_structured_output(schema)
            )
            result = await structured_model.ainvoke(prompt)
            if isinstance(result, schema):
                return result
            return schema.model_validate(result)

        except GeminiAPIError:
            raise
        except Exception as exc:
            raise GeminiAPIError(
                f"Gemini structured generation failed: {exc}"
            ) from exc

    async def generate_review(self, prompt: str) -> ReviewDraft:
        return await self.generate_structured(prompt, ReviewDraft)

    async def generate_code_quality(
        self,
        prompt: str,
    ) -> CodeQualityDraft:
        return await self.generate_structured(prompt, CodeQualityDraft)

    async def close(self) -> None:
        return None
