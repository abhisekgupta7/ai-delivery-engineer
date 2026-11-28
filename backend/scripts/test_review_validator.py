
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agents.review.validator import (
    extract_added_lines,
    validate_findings,
)
from app.modules.reviews.schemas import (
    FindingCategory,
    FindingSeverity,
    ReviewDraft,
    ReviewFinding,
)


PATCH = """@@ -1,3 +1,4 @@
 import os
+password = "hardcoded-secret"
 def run():
     pass
"""


def make_finding(
    line: int = 2,
    evidence: str = 'password = "hardcoded-secret"',
    confidence: float = 0.95,
) -> ReviewFinding:
    return ReviewFinding(
        title="Hardcoded secret",
        severity=FindingSeverity.HIGH,
        category=FindingCategory.SECURITY,
        confidence=confidence,
        file_path="app.py",
        line_start=line,
        line_end=line,
        evidence=evidence,
        explanation=(
            "A hardcoded credential can be exposed through source control."
        ),
        recommendation=(
            "Load the secret from a secure environment variable."
        ),
    )


def make_context():
    return {
        "changed_files": [
            {
                "filename": "app.py",
                "status": "modified",
                "patch": PATCH,
            }
        ]
    }


def test_added_line_extraction():
    lines = extract_added_lines(PATCH)

    assert 2 in lines
    assert lines[2] == 'password = "hardcoded-secret"'
    assert 1 not in lines


def test_valid_finding_is_accepted():
    draft = ReviewDraft(
        summary="A security issue was found.",
        findings=[make_finding()],
    )

    result, stats = validate_findings(
        draft,
        make_context(),
        min_confidence=0.75,
        max_findings=30,
    )

    assert len(result.findings) == 1
    assert stats.accepted == 1
    assert stats.rejected == 0


def test_unchanged_line_is_rejected():
    draft = ReviewDraft(
        summary="Potential issue.",
        findings=[make_finding(line=1)],
    )

    result, stats = validate_findings(
        draft,
        make_context(),
        min_confidence=0.75,
        max_findings=30,
    )

    assert result.findings == []
    assert stats.rejected_reasons["line_not_added_in_diff"] == 1


def test_invalid_evidence_is_rejected():
    draft = ReviewDraft(
        summary="Potential issue.",
        findings=[
            make_finding(evidence="some code that does not exist")
        ],
    )

    result, stats = validate_findings(
        draft,
        make_context(),
        min_confidence=0.75,
        max_findings=30,
    )

    assert result.findings == []
    assert stats.rejected_reasons["evidence_does_not_match_source"] == 1


def test_low_confidence_is_rejected():
    draft = ReviewDraft(
        summary="Potential issue.",
        findings=[make_finding(confidence=0.50)],
    )

    result, stats = validate_findings(
        draft,
        make_context(),
        min_confidence=0.75,
        max_findings=30,
    )

    assert result.findings == []
    assert stats.rejected_reasons["below_confidence_threshold"] == 1


def test_duplicate_findings_are_rejected():
    finding = make_finding()

    draft = ReviewDraft(
        summary="Potential issue.",
        findings=[finding, finding],
    )

    result, stats = validate_findings(
        draft,
        make_context(),
        min_confidence=0.75,
        max_findings=30,
    )

    assert len(result.findings) == 1
    assert stats.rejected_reasons["duplicate"] == 1


if __name__ == "__main__":
    test_added_line_extraction()
    test_valid_finding_is_accepted()
    test_unchanged_line_is_rejected()
    test_invalid_evidence_is_rejected()
    test_low_confidence_is_rejected()
    test_duplicate_findings_are_rejected()

    print("ALL REVIEW VALIDATOR TESTS PASSED")
