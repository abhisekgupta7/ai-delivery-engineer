
import os
import tempfile
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer.") from exc


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} must be a number.") from exc


def _optional_float_env(name: str) -> float | None:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    try:
        parsed = float(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number.") from exc
    if parsed < 0:
        raise ValueError(f"{name} must be non-negative.")
    return parsed


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str | None = os.getenv("GEMINI_API_KEY")
    gemini_model: str = os.getenv(
        "GEMINI_MODEL",
        "gemini-3.8-flash",
    )
    # minimal, low, medium or high. Leave it empty to use the model's default,
    # for example for models older than Gemini 3.
    gemini_thinking_level: str = os.getenv(
        "GEMINI_THINKING_LEVEL",
        "high",
    ).strip().lower()
    gemini_input_cost_per_million: float | None = _optional_float_env(
        "GEMINI_INPUT_COST_PER_MILLION"
    )
    gemini_output_cost_per_million: float | None = _optional_float_env(
        "GEMINI_OUTPUT_COST_PER_MILLION"
    )

    review_enabled: bool = (
        os.getenv("AI_REVIEW_ENABLED", "true").lower() == "true"
    )
    code_quality_enabled: bool = (
        os.getenv("AI_CODE_QUALITY_ENABLED", "true").lower() == "true"
    )
    code_quality_max_findings: int = _int_env(
        "AI_CODE_QUALITY_MAX_FINDINGS",
        30,
    )
    code_quality_max_context_chars: int = _int_env(
        "AI_CODE_QUALITY_MAX_CONTEXT_CHARS",
        100_000,
    )
    code_quality_min_confidence: float = _float_env(
        "AI_CODE_QUALITY_MIN_CONFIDENCE",
        0.75,
    )
    ci_diagnosis_enabled: bool = (
        os.getenv("CI_DIAGNOSIS_ENABLED", "true").lower() == "true"
    )
    ci_max_log_archive_bytes: int = _int_env(
        "CI_MAX_LOG_ARCHIVE_BYTES",
        5 * 1024 * 1024,
    )
    ci_max_log_chars: int = _int_env("CI_MAX_LOG_CHARS", 50_000)
    ci_max_context_chars: int = _int_env(
        "CI_MAX_CONTEXT_CHARS",
        75_000,
    )
    ci_max_findings: int = _int_env("CI_MAX_FINDINGS", 30)
    ci_min_confidence: float = _float_env("CI_MIN_CONFIDENCE", 0.75)
    ci_diagnosis_timeout_seconds: float = _float_env(
        "CI_DIAGNOSIS_TIMEOUT_SECONDS",
        120.0,
    )
    ci_delivery_lease_seconds: int = _int_env(
        "CI_DELIVERY_LEASE_SECONDS",
        600,
    )

    # Propose a patch for webhook findings. Publishing always needs approval.
    auto_repair_enabled: bool = (
        os.getenv("AUTO_REPAIR_ENABLED", "true").lower() == "true"
    )
    repair_max_files: int = _int_env("REPAIR_MAX_FILES", 5)
    repair_max_file_bytes: int = _int_env(
        "REPAIR_MAX_FILE_BYTES",
        128 * 1024,
    )
    repair_max_context_chars: int = _int_env(
        "REPAIR_MAX_CONTEXT_CHARS",
        75_000,
    )
    repair_operation_timeout_seconds: float = _float_env(
        "REPAIR_OPERATION_TIMEOUT_SECONDS",
        180.0,
    )
    repair_application_lease_seconds: int = _int_env(
        "REPAIR_APPLICATION_LEASE_SECONDS",
        600,
    )
    repair_workspace_root: str = os.getenv(
        "REPAIR_WORKSPACE_ROOT",
        os.path.join(tempfile.gettempdir(), "ai-delivery-engineer-repairs"),
    )
    verification_python_image: str | None = os.getenv(
        "VERIFICATION_PYTHON_IMAGE"
    )
    verification_node_image: str | None = os.getenv(
        "VERIFICATION_NODE_IMAGE"
    )
    verification_check_timeout_seconds: int = _int_env(
        "VERIFICATION_CHECK_TIMEOUT_SECONDS",
        180,
    )
    verification_operation_timeout_seconds: int = _int_env(
        "VERIFICATION_OPERATION_TIMEOUT_SECONDS",
        900,
    )
    verification_max_files: int = _int_env(
        "VERIFICATION_MAX_FILES",
        2000,
    )
    verification_max_file_bytes: int = _int_env(
        "VERIFICATION_MAX_FILE_BYTES",
        10 * 1024 * 1024,
    )
    verification_max_repository_bytes: int = _int_env(
        "VERIFICATION_MAX_REPOSITORY_BYTES",
        100 * 1024 * 1024,
    )
    verification_max_output_bytes: int = _int_env(
        "VERIFICATION_MAX_OUTPUT_BYTES",
        128 * 1024,
    )
    verification_workspace_root: str = os.getenv(
        "VERIFICATION_WORKSPACE_ROOT",
        os.path.join(
            tempfile.gettempdir(),
            "ai-delivery-engineer-verification",
        ),
    )
    delivery_worker_enabled: bool = (
        os.getenv(
            "AI_DELIVERY_WORKER_ENABLED",
            "true"
            if os.getenv("REPOSITORY_INTELLIGENCE_DATABASE_URL")
            else "false",
        ).lower()
        == "true"
    )
    delivery_max_concurrency: int = _int_env(
        "AI_DELIVERY_MAX_CONCURRENCY",
        2,
    )
    delivery_max_attempts: int = _int_env(
        "AI_DELIVERY_MAX_ATTEMPTS",
        3,
    )
    delivery_specialist_timeout_seconds: int = _int_env(
        "AI_DELIVERY_SPECIALIST_TIMEOUT_SECONDS",
        900,
    )
    delivery_job_timeout_seconds: int = _int_env(
        "AI_DELIVERY_JOB_TIMEOUT_SECONDS",
        3600,
    )
    delivery_job_lease_seconds: int = _int_env(
        "AI_DELIVERY_JOB_LEASE_SECONDS",
        3900,
    )
    delivery_poll_interval_seconds: float = _float_env(
        "AI_DELIVERY_POLL_INTERVAL_SECONDS",
        1.0,
    )

    # Reasoning models can take minutes on a large pull request.
    operation_timeout_seconds: float = _float_env(
        "AI_REVIEW_TIMEOUT_SECONDS",
        180.0,
    )
    max_findings: int = _int_env("AI_REVIEW_MAX_FINDINGS", 30)
    max_context_chars: int = _int_env(
        "AI_REVIEW_MAX_CONTEXT_CHARS",
        100_000,
    )
    min_confidence: float = _float_env(
        "AI_REVIEW_MIN_CONFIDENCE",
        0.75,
    )
    max_output_tokens: int = _int_env(
        "AI_REVIEW_MAX_OUTPUT_TOKENS",
        32_768,  # Includes the model's reasoning tokens.
    )


settings = Settings()


def validate_review_settings() -> None:
    if not settings.review_enabled:
        raise RuntimeError("AI reviews are disabled.")

    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    if not 0 <= settings.min_confidence <= 1:
        raise ValueError("AI_REVIEW_MIN_CONFIDENCE must be between 0 and 1.")

    if settings.max_findings < 1:
        raise ValueError("AI_REVIEW_MAX_FINDINGS must be at least 1.")

    if settings.operation_timeout_seconds <= 0:
        raise ValueError("AI_REVIEW_TIMEOUT_SECONDS must be positive.")

    if settings.max_context_chars < 1000:
        raise ValueError("AI_REVIEW_MAX_CONTEXT_CHARS must be at least 1000.")


def validate_code_quality_settings() -> None:
    if not settings.code_quality_enabled:
        raise RuntimeError("AI code-quality analysis is disabled.")

    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    if not 0 <= settings.code_quality_min_confidence <= 1:
        raise ValueError(
            "AI_CODE_QUALITY_MIN_CONFIDENCE must be between 0 and 1."
        )

    if settings.code_quality_max_findings < 1:
        raise ValueError(
            "AI_CODE_QUALITY_MAX_FINDINGS must be at least 1."
        )

    if settings.code_quality_max_context_chars < 1000:
        raise ValueError(
            "AI_CODE_QUALITY_MAX_CONTEXT_CHARS must be at least 1000."
        )


def validate_ci_settings() -> None:
    if not settings.ci_diagnosis_enabled:
        raise RuntimeError("CI diagnosis is disabled.")

    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    if settings.ci_max_log_archive_bytes < 1024:
        raise ValueError("CI_MAX_LOG_ARCHIVE_BYTES must be at least 1024.")

    if settings.ci_max_log_chars < 1000:
        raise ValueError("CI_MAX_LOG_CHARS must be at least 1000.")

    if settings.ci_max_context_chars < 1000:
        raise ValueError("CI_MAX_CONTEXT_CHARS must be at least 1000.")

    if settings.ci_max_findings < 1:
        raise ValueError("CI_MAX_FINDINGS must be at least 1.")

    if not 0 <= settings.ci_min_confidence <= 1:
        raise ValueError("CI_MIN_CONFIDENCE must be between 0 and 1.")

    if settings.ci_diagnosis_timeout_seconds <= 0:
        raise ValueError("CI_DIAGNOSIS_TIMEOUT_SECONDS must be positive.")

    if settings.ci_delivery_lease_seconds <= 0:
        raise ValueError("CI_DELIVERY_LEASE_SECONDS must be positive.")

    minimum_lease = (
        settings.ci_diagnosis_timeout_seconds * 4 + 3
    )
    if settings.ci_delivery_lease_seconds <= minimum_lease:
        raise ValueError(
            "CI_DELIVERY_LEASE_SECONDS must exceed the maximum "
            "context and model retry window."
        )


def validate_repair_settings() -> None:
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")
    if not 1 <= settings.repair_max_files <= 5:
        raise ValueError("REPAIR_MAX_FILES must be between 1 and 5.")
    if not 1024 <= settings.repair_max_file_bytes <= 1024 * 1024:
        raise ValueError(
            "REPAIR_MAX_FILE_BYTES must be between 1024 and 1048576."
        )
    if settings.repair_max_context_chars < 1000:
        raise ValueError("REPAIR_MAX_CONTEXT_CHARS must be at least 1000.")
    if settings.repair_operation_timeout_seconds <= 0:
        raise ValueError(
            "REPAIR_OPERATION_TIMEOUT_SECONDS must be positive."
        )
    if settings.repair_application_lease_seconds <= 0:
        raise ValueError(
            "REPAIR_APPLICATION_LEASE_SECONDS must be positive."
        )


def validate_verification_settings() -> None:
    if not 1 <= settings.verification_check_timeout_seconds <= 900:
        raise ValueError(
            "VERIFICATION_CHECK_TIMEOUT_SECONDS must be between 1 and 900."
        )
    if not 1 <= settings.verification_operation_timeout_seconds <= 3600:
        raise ValueError(
            "VERIFICATION_OPERATION_TIMEOUT_SECONDS must be between 1 and 3600."
        )
    if not 1 <= settings.verification_max_files <= 5000:
        raise ValueError("VERIFICATION_MAX_FILES must be between 1 and 5000.")
    if not 1024 <= settings.verification_max_file_bytes <= 50 * 1024 * 1024:
        raise ValueError(
            "VERIFICATION_MAX_FILE_BYTES must be between 1024 and 52428800."
        )
    if not 1024 <= settings.verification_max_repository_bytes <= (
        1024 * 1024 * 1024
    ):
        raise ValueError(
            "VERIFICATION_MAX_REPOSITORY_BYTES must be between 1024 and 1073741824."
        )
    if not 1024 <= settings.verification_max_output_bytes <= 1024 * 1024:
        raise ValueError(
            "VERIFICATION_MAX_OUTPUT_BYTES must be between 1024 and 1048576."
        )


def validate_delivery_settings() -> None:
    if not 1 <= settings.delivery_max_concurrency <= 32:
        raise ValueError(
            "AI_DELIVERY_MAX_CONCURRENCY must be between 1 and 32."
        )
    if not 1 <= settings.delivery_max_attempts <= 10:
        raise ValueError("AI_DELIVERY_MAX_ATTEMPTS must be between 1 and 10.")
    if not 1 <= settings.delivery_specialist_timeout_seconds <= 3600:
        raise ValueError(
            "AI_DELIVERY_SPECIALIST_TIMEOUT_SECONDS must be between 1 and 3600."
        )
    if not 1 <= settings.delivery_job_timeout_seconds <= 7200:
        raise ValueError(
            "AI_DELIVERY_JOB_TIMEOUT_SECONDS must be between 1 and 7200."
        )
    if (
        settings.delivery_job_lease_seconds
        <= settings.delivery_job_timeout_seconds
    ):
        raise ValueError(
            "AI_DELIVERY_JOB_LEASE_SECONDS must exceed the job timeout."
        )
    if not 0.1 <= settings.delivery_poll_interval_seconds <= 60:
        raise ValueError(
            "AI_DELIVERY_POLL_INTERVAL_SECONDS must be between 0.1 and 60."
        )
