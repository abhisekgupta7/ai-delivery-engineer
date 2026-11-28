
from google import genai

from app.core.config import settings


def main() -> None:
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    client = genai.Client(api_key=settings.gemini_api_key)

    print("Configured model:", settings.gemini_model)
    print("\nModels available to this API key:\n")

    for model in client.models.list():
        name = getattr(model, "name", "unknown")
        actions = getattr(model, "supported_actions", None) or []

        if not actions or "generateContent" in actions:
            print(name)


if __name__ == "__main__":
    main()
