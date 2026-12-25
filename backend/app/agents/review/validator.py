
from collections import Counter
from typing import Any

from app.modules.reviews.schemas import (
    ReviewDraft,
    ReviewFinding,
    ValidationStats,
)
from app.modules.pull_requests.diff_utils import extract_added_lines


_MIN_EVIDENCE_CHARS = 8


def _locate_evidence(
    finding: ReviewFinding,
    added_lines: dict[int, str],
) -> tuple[int, str] | None:
    """Return the added line that the finding quotes.

    Models quote code more reliably than they count lines, so a quote that is
    really in the diff may correct a wrong line number. A quote that is not on
    an added line is never accepted.
    """
    evidence = finding.evidence.strip()
    if evidence and evidence in added_lines.get(finding.line_start, ""):
        return finding.line_start, evidence

    matches = []
    for quoted in evidence.splitlines():
        quoted = quoted.strip()
        if len(quoted) < _MIN_EVIDENCE_CHARS:
            continue
        matches.extend(
            (abs(number - finding.line_start), number, quoted)
            for number, source in added_lines.items()
            if quoted in source
        )
    if not matches:
        return None
    _, number, quoted = min(matches)
    return number, quoted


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

        added_lines = extract_added_lines(file.get("patch"))
        located = _locate_evidence(finding, added_lines)
        if located is None:
            rejected_reasons[
                "evidence_does_not_match_source"
                if finding.line_start in added_lines
                else "line_not_added_in_diff"
            ] += 1
            continue

        line, evidence = located
        finding = finding.model_copy(update={
            "line_start": line,
            "line_end": line,
            "evidence": evidence,
        })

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
