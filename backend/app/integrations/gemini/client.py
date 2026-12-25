
import asyncio
import math
import time
from typing import Any, TypeVar

from pydantic import BaseModel
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.outputs import LLMResult

from app.core.config import settings
from app.core.metrics import increment, observe
from app.core.model import create_gemini_chat_model
from app.core.observability import configure_langsmith
from app.modules.code_quality.schemas import CodeQualityDraft
from app.modules.platform_auth.store import (
    ModelTokenBudgetExceeded,
    get_platform_store,
)
from app.modules.platform_auth.usage import current_model_usage_organization
from app.modules.reviews.schemas import ReviewDraft

StructuredModel = TypeVar("StructuredModel", bound=BaseModel)

_LIMIT_HINTS = {
    "minLength": "at least {} characters",
    "maxLength": "at most {} characters",
    "minItems": "at least {} items",
    "maxItems": "at most {} items",
    "minimum": "at least {}",
    "maximum": "at most {}",
    "exclusiveMinimum": "greater than {}",
    "exclusiveMaximum": "less than {}",
    "pattern": "matching {}",
}


def provider_schema(schema: type[BaseModel]) -> dict[str, Any]:
    """Return a JSON schema Gemini can serve.

    Gemini rejects schemas whose size limits produce too many decoding states,
    so limits become description hints. Responses are still validated against
    the full Pydantic model.
    """

    def simplify(node: Any) -> Any:
        if isinstance(node, list):
            return [simplify(item) for item in node]
        if not isinstance(node, dict):
            return node
        result: dict[str, Any] = {}
        hints = []
        for key, value in node.items():
            if key in _LIMIT_HINTS:
                hints.append(_LIMIT_HINTS[key].format(value))
            elif key in {"properties", "$defs"}:
                result[key] = {
                    name: simplify(child) for name, child in value.items()
                }
            elif key != "default":
                result[key] = simplify(value)
        if hints:
            result["description"] = " ".join(filter(None, (
                result.get("description"),
                f"Must be {', '.join(hints)}.",
            )))
        return result

    return simplify(schema.model_json_schema())


class _TokenUsageMetricsCallback(AsyncCallbackHandler):
    async def on_llm_end(
        self,
        response: LLMResult,
        **kwargs,
    ) -> None:
        del kwargs
        usage = self._usage(response)
        if usage is None:
            return
        input_tokens, output_tokens = usage
        increment(
            "ade_model_tokens_total",
            input_tokens,
            labels={"provider": "gemini", "direction": "input"},
        )
        increment(
            "ade_model_tokens_total",
            output_tokens,
            labels={"provider": "gemini", "direction": "output"},
        )
        input_rate = settings.gemini_input_cost_per_million
        output_rate = settings.gemini_output_cost_per_million
        if input_rate is not None and output_rate is not None:
            observe(
                "ade_model_cost_usd_estimated",
                (
                    input_tokens * input_rate
                    + output_tokens * output_rate
                ) / 1_000_000,
                labels={"provider": "gemini"},
            )

    @staticmethod
    def _usage(response: LLMResult) -> tuple[int, int] | None:
        for generation_group in response.generations:
            for generation in generation_group:
                message = getattr(generation, "message", None)
                usage = getattr(message, "usage_metadata", None)
                if isinstance(usage, dict):
                    input_tokens = usage.get("input_tokens")
                    output_tokens = usage.get("output_tokens")
                    if (
                        isinstance(input_tokens, int)
                        and isinstance(output_tokens, int)
                        and input_tokens >= 0
                        and output_tokens >= 0
                    ):
                        return input_tokens, output_tokens
        token_usage = (
            response.llm_output.get("token_usage")
            if isinstance(response.llm_output, dict)
            else None
        )
        if isinstance(token_usage, dict):
            input_tokens = token_usage.get("prompt_tokens")
            output_tokens = token_usage.get("completion_tokens")
            if (
                isinstance(input_tokens, int)
                and isinstance(output_tokens, int)
                and input_tokens >= 0
                and output_tokens >= 0
            ):
                return input_tokens, output_tokens
        return None


class GeminiAPIError(Exception):
    """Raised when Gemini structured generation fails."""


class ModelUsageUnavailable(RuntimeError):
    """Raised when the tenant model-usage budget cannot be checked."""


class GeminiClient:
    def __init__(self) -> None:
        configure_langsmith()
        self._model = create_gemini_chat_model()
        self._structured_model = self._model.with_structured_output(
            provider_schema(ReviewDraft)
        )

    async def generate_structured(
        self,
        prompt: str,
        schema: type[StructuredModel],
    ) -> StructuredModel:
        started = time.perf_counter()
        increment(
            "ade_model_requests_total",
            labels={"provider": "gemini"},
        )
        try:
            organization_id = current_model_usage_organization()
            if organization_id is not None:
                estimated_tokens = (
                    settings.max_output_tokens
                    + max(1, math.ceil(len(prompt) / 4))
                )
                try:
                    await asyncio.to_thread(
                        get_platform_store().consume_model_token_budget,
                        organization_id,
                        estimated_tokens,
                    )
                except ModelTokenBudgetExceeded:
                    raise
                except Exception as exc:
                    raise ModelUsageUnavailable(
                        "Tenant model-usage budget could not be checked."
                    ) from exc

            structured_model = (
                self._structured_model
                if schema is ReviewDraft
                else self._model.with_structured_output(
                    provider_schema(schema)
                )
            )
            result = await structured_model.ainvoke(
                prompt,
                config={"callbacks": [_TokenUsageMetricsCallback()]},
            )
            if isinstance(result, schema):
                return result
            return schema.model_validate(result)

        except GeminiAPIError:
            increment(
                "ade_model_request_errors_total",
                labels={"provider": "gemini"},
            )
            raise
        except ModelTokenBudgetExceeded:
            increment(
                "ade_model_request_errors_total",
                labels={"provider": "gemini"},
            )
            raise
        except ModelUsageUnavailable:
            increment(
                "ade_model_request_errors_total",
                labels={"provider": "gemini"},
            )
            raise
        except Exception as exc:
            increment(
                "ade_model_request_errors_total",
                labels={"provider": "gemini"},
            )
            raise GeminiAPIError(
                f"Gemini structured generation failed: {exc}"
            ) from exc
        finally:
            observe(
                "ade_model_request_duration_seconds",
                time.perf_counter() - started,
                labels={"provider": "gemini"},
            )

    async def generate_review(self, prompt: str) -> ReviewDraft:
        return await self.generate_structured(prompt, ReviewDraft)

    async def generate_code_quality(
        self,
        prompt: str,
    ) -> CodeQualityDraft:
        return await self.generate_structured(prompt, CodeQualityDraft)

    async def close(self) -> None:
        return None
