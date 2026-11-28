
from collections import Counter
from typing import Any

from app.modules.reviews.schemas import (
    ReviewDraft,
    ReviewFinding,
    ValidationStats,
)
from app.modules.pull_requests.diff_utils import extract_added_lines


def validate_findings(
    draft: ReviewDraft,
    context: dict[str, Any],
    min_confidence: float,
    max_findings: int,
) -> tuple[ReviewDraft, ValidationStats]:
    changed_files = {
        file["filename"]: file
        for file in context.get("changed_files", [])
    }

    accepted: list[ReviewFinding] = []
    rejected_reasons: Counter[str] = Counter()
    seen: set[tuple[str, int, str]] = set()

    for finding in draft.findings:
        if finding.confidence < min_confidence:
            rejected_reasons["below_confidence_threshold"] += 1
            continue

        file = changed_files.get(finding.file_path)

        if not file:
            rejected_reasons["file_not_changed"] += 1
            continue

        if file["status"] == "removed":
            rejected_reasons["file_removed"] += 1
            continue

        if finding.line_start != finding.line_end:
            rejected_reasons["multi_line_location_not_supported"] += 1
            continue

        added_lines = extract_added_lines(file.get("patch"))
        source_line = added_lines.get(finding.line_start)

        if source_line is None:
            rejected_reasons["line_not_added_in_diff"] += 1
            continue

        evidence = finding.evidence.strip()

        if not evidence or evidence not in source_line:
            rejected_reasons["evidence_does_not_match_source"] += 1
            continue

        key = (
            finding.file_path,
            finding.line_start,
            finding.title.casefold(),
        )

        if key in seen:
            rejected_reasons["duplicate"] += 1
            continue

        seen.add(key)
        accepted.append(finding)

    accepted = accepted[:max_findings]

    result = ReviewDraft(
        summary=draft.summary,
        findings=accepted,
    )

    stats = ValidationStats(
        generated=len(draft.findings),
        accepted=len(accepted),
        rejected=len(draft.findings) - len(accepted),
        rejected_reasons=dict(rejected_reasons),
    )

    return result, stats
