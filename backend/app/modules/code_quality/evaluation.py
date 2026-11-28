from collections.abc import Iterable

from app.modules.code_quality.schemas import CodeQualityFinding
from app.modules.evaluation.metrics import (
    FindingKey,
    FindingMetrics,
    calculate_finding_metrics,
)


def evaluate_code_quality_findings(
    expected: Iterable[FindingKey],
    findings: Iterable[CodeQualityFinding],
) -> FindingMetrics:
    predicted = (
        (
            finding.category.value,
            finding.file_path,
            finding.line,
        )
        for finding in findings
    )
    return calculate_finding_metrics(expected, predicted)
