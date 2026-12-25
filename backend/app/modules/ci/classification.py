import re

from app.modules.ci.redaction import redact_secrets
from app.modules.ci.schemas import CIFailureClass, CIFailureSignal


_RULES: tuple[tuple[CIFailureClass, str, re.Pattern[str]], ...] = (
    (
        CIFailureClass.DEPENDENCY,
        "ci.missing_dependency",
        re.compile(
            r"ModuleNotFoundError|No module named|Cannot find module|"
            r"package .* not found|Could not resolve",
            re.IGNORECASE,
        ),
    ),
    (
        CIFailureClass.TEST,
        "ci.test_failure",
        re.compile(
            r"AssertionError|FAILED\s+.+::|tests? failed|"
            r"failures? occurred|test suite failed",
            re.IGNORECASE,
        ),
    ),
    (
        CIFailureClass.TYPE_CHECK,
        "ci.type_check_failure",
        re.compile(
            r"Type error:|TS\d{4,5}:|mypy: error:|type checking failed",
            re.IGNORECASE,
        ),
    ),
    (
        CIFailureClass.LINT,
        "ci.lint_failure",
        re.compile(
            r"\b(?:eslint|ruff|flake8|pylint)\b.*(?:error|failed)|"
            r"lint(?:ing)? failed",
            re.IGNORECASE,
        ),
    ),
    (
        CIFailureClass.TIMEOUT,
        "ci.timeout",
        re.compile(
            r"timed out|timeout exceeded|deadline exceeded",
            re.IGNORECASE,
        ),
    ),
    (
        CIFailureClass.PERMISSION,
        "ci.permission_failure",
        re.compile(
            r"permission denied|access denied|\bHTTP 403\b|"
            r"Resource not accessible by integration",
            re.IGNORECASE,
        ),
    ),
    (
        CIFailureClass.INFRASTRUCTURE,
        "ci.infrastructure_failure",
        re.compile(
            r"No space left on device|Could not resolve host|"
            r"runner.*(?:lost|unavailable)|connection reset|"
            r"rate limit exceeded",
            re.IGNORECASE,
        ),
    ),
    (
        CIFailureClass.BUILD,
        "ci.build_failure",
        re.compile(
            r"build failed|compilation failed|npm ERR!|"
            r"failed to compile|error: command .* exited",
            re.IGNORECASE,
        ),
    ),
)


def classify_failure_text(
    text: str,
    *,
    conclusion: str | None = None,
    max_signals: int = 50,
) -> list[CIFailureSignal]:
    redacted = redact_secrets(text)
    signals: list[CIFailureSignal] = []
    seen: set[tuple[CIFailureClass, str, str]] = set()

    for line_number, line in enumerate(redacted.splitlines(), start=1):
        candidate = line.strip()
        if not candidate:
            continue
        for category, rule_id, pattern in _RULES:
            if not pattern.search(candidate):
                continue
            evidence = candidate[:500]
            key = (category, rule_id, evidence)
            if key in seen:
                continue
            seen.add(key)
            signals.append(CIFailureSignal(
                category=category,
                rule_id=rule_id,
                evidence=evidence,
                line=line_number,
            ))
            if len(signals) >= max_signals:
                return signals

    if conclusion == "cancelled":
        signals.append(CIFailureSignal(
            category=CIFailureClass.CANCELLATION,
            rule_id="ci.cancelled",
            evidence="GitHub reported the job as cancelled.",
        ))
    elif conclusion in {
        "failure",
        "timed_out",
        "action_required",
        "startup_failure",
        "stale",
    } and not signals:
        category = (
            CIFailureClass.TIMEOUT
            if conclusion == "timed_out"
            else CIFailureClass.UNKNOWN
        )
        signals.append(CIFailureSignal(
            category=category,
            rule_id=f"ci.conclusion.{conclusion}",
            evidence=f"GitHub reported the conclusion as {conclusion}.",
        ))

    return signals[:max_signals]
