
import asyncio
import json

from google import genai
from google.genai import types

from app.core.config import settings


MODEL = "gemini-3.6-flash"


async def main() -> None:
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    client = genai.Client(api_key=settings.gemini_api_key)

    try:
        print(f"Testing model: {MODEL}")

        response = await client.aio.models.generate_content(
            model=MODEL,
            contents="Reply with exactly GEMINI_OK. Do not explain anything.",
            config=types.GenerateContentConfig(
                temperature=0,
                max_output_tokens=1024,
            ),
        )

        print("\nResponse text:", repr(response.text))
        print("Prompt feedback:", response.prompt_feedback)

        print("\nCandidates:")
        for index, candidate in enumerate(response.candidates or []):
            print(f"\nCandidate {index + 1}")
            print("Finish reason:", candidate.finish_reason)
            print("Content:", candidate.content)

        if hasattr(response, "model_dump"):
            print("\nComplete response:")
            print(json.dumps(
                response.model_dump(exclude_none=True),
                indent=2,
                default=str,
            ))

        if not response.text:
            raise RuntimeError(
                "Generation returned no text. Inspect the response above."
            )

        print("\nGENERATION TEST PASSED:", response.text)

    finally:
        await client.aio.aclose()


if __name__ == "__main__":
    asyncio.run(main())
