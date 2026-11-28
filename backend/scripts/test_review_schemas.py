
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import ValidationError

from app.modules.reviews.schemas import (
    FindingCategory,
    FindingSeverity,
    ReviewFinding,
    ReviewDraft,
)


def test_valid_finding():
    finding = ReviewFinding(
        title="Hardcoded secret",
        severity=FindingSeverity.HIGH,
        category=FindingCategory.SECURITY,
        confidence=0.95,
        file_path="src/config.ts",
        line_start=10,
        line_end=10,
        evidence='const password = "secret"',
        explanation="The password is committed to source control.",
        recommendation="Use a secure environment variable.",
    )

    assert finding.line_start == 10


def test_invalid_confidence():
    try:
        ReviewFinding(
            title="Invalid finding",
            severity=FindingSeverity.LOW,
            category=FindingCategory.CORRECTNESS,
            confidence=1.5,
            file_path="src/app.ts",
            line_start=1,
            line_end=1,
            evidence="const x = 1",
            explanation="An example explanation.",
            recommendation="An example recommendation.",
        )
    except ValidationError:
        return

    raise AssertionError("Invalid confidence should fail validation.")


def test_path_traversal_rejected():
    try:
        ReviewFinding(
            title="Invalid path",
            severity=FindingSeverity.LOW,
            category=FindingCategory.CORRECTNESS,
            confidence=0.9,
            file_path="../secrets.txt",
            line_start=1,
            line_end=1,
            evidence="secret",
            explanation="An example explanation.",
            recommendation="An example recommendation.",
        )
    except ValidationError:
        return

    raise AssertionError("Path traversal should fail validation.")


def test_review_draft():
    draft = ReviewDraft(
        summary="No actionable defects were found.",
        findings=[],
    )

    assert draft.findings == []


if __name__ == "__main__":
    test_valid_finding()
    test_invalid_confidence()
    test_path_traversal_rejected()
    test_review_draft()

    print("ALL REVIEW SCHEMA TESTS PASSED")
