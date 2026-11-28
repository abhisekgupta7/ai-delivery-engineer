from collections.abc import Iterable

from app.modules.evaluation.metrics import (
    FindingKey,
    FindingMetrics,
    calculate_finding_metrics,
)
from app.modules.reviews.schemas import ReviewFinding


def evaluate_review_findings(
    expected: Iterable[FindingKey],
    findings: Iterable[ReviewFinding],
) -> FindingMetrics:
    predicted = (
        (
            finding.category.value,
            finding.file_path,
            finding.line_start,
        )
        for finding in findings
    )
    return calculate_finding_metrics(expected, predicted)
