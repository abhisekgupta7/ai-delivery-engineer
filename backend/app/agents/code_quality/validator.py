from collections import Counter
from typing import Any

from app.core.config import settings
from app.modules.code_quality.schemas import (
    CodeQualityDraft,
    CodeQualityFinding,
    CodeQualityValidationStats,
    FindingSource,
)
from app.modules.pull_requests.diff_utils import extract_added_lines


def validate_quality_findings(
    draft: CodeQualityDraft,
    context: dict[str, Any],
    *,
    min_confidence: float | None = None,
    max_findings: int | None = None,
) -> tuple[CodeQualityDraft, CodeQualityValidationStats]:
    threshold = (
        settings.code_quality_min_confidence
        if min_confidence is None
        else min_confidence
    )
    limit = (
        settings.code_quality_max_findings
        if max_findings is None
        else max_findings
    )
    changed_files = {
        file.get("filename"): file
        for file in context.get("changed_files", [])
    }
    accepted: list[CodeQualityFinding] = []
    rejected: Counter[str] = Counter()
    seen: set[tuple[str, int, str]] = set()

    for finding in draft.findings:
        if finding.confidence < threshold:
            rejected["below_confidence_threshold"] += 1
            continue
        file = changed_files.get(finding.file_path)
        if file is None:
            rejected["file_not_changed"] += 1
            continue
        if file.get("status") == "removed":
            rejected["file_removed"] += 1
            continue
        added_line = extract_added_lines(file.get("patch")).get(finding.line)
        if added_line is None:
            rejected["line_not_added_in_diff"] += 1
            continue
        if finding.evidence.strip() not in added_line:
            rejected["evidence_does_not_match_source"] += 1
            continue
        key = (
            finding.file_path,
            finding.line,
            finding.category.value,
        )
        if key in seen:
            rejected["duplicate"] += 1
            continue
        seen.add(key)
        accepted.append(finding.model_copy(
            update={"source": FindingSource.SEMANTIC}
        ))

    accepted = accepted[:limit]
    return (
        CodeQualityDraft(summary=draft.summary, findings=accepted),
        CodeQualityValidationStats(
            generated=len(draft.findings),
            accepted=len(accepted),
            rejected=len(draft.findings) - len(accepted),
            rejected_reasons=dict(rejected),
        ),
    )
