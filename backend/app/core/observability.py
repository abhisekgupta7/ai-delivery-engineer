import os


def configure_langsmith() -> dict[str, str]:
    """Return optional LangSmith settings without requiring credentials at startup."""
    enabled = os.getenv("LANGCHAIN_TRACING_V2", "").lower() == "true"

    if not enabled:
        return {}

    if not os.getenv("LANGCHAIN_API_KEY"):
        return {}

    return {
        "project": os.getenv("LANGCHAIN_PROJECT", "ai-delivery-engineer"),
        "tracing": "true",
    }
