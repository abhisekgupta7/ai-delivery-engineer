from collections.abc import Iterable

from app.modules.ci.schemas import CIFailureSignal
from app.modules.evaluation.metrics import (
    FindingKey,
    FindingMetrics,
    calculate_finding_metrics,
)


def evaluate_ci_failure_classification(
    expected: Iterable[FindingKey],
    predictions: Iterable[tuple[str, CIFailureSignal]],
) -> FindingMetrics:
    predicted_keys = (
        (
            signal.category.value,
            job_id,
            signal.line or 1,
        )
        for job_id, signal in predictions
    )
    return calculate_finding_metrics(expected, predicted_keys)
