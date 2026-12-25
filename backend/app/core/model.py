from langchain_google_genai import ChatGoogleGenerativeAI

from app.core.config import settings


def create_gemini_chat_model():
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    model = ChatGoogleGenerativeAI(
        model=settings.gemini_model,
        google_api_key=settings.gemini_api_key,
        temperature=0.1,
        max_output_tokens=settings.max_output_tokens,
        thinking_level=settings.gemini_thinking_level or None,
    )

    return model
