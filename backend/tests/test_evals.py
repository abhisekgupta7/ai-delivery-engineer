import asyncio
import shutil
import subprocess

import pytest

from app.agents.review.validator import validate_findings
from app.modules.pull_requests.context_builder import build_pull_request_context
from app.modules.pull_requests.diff_utils import extract_added_lines
from app.modules.reviews.schemas import ReviewDraft
from evals import publish, run_suite
from evals.dataset import Bug, load_cases
from evals.github import OWNER, PULL_NUMBER, CaseGitHub
from evals.run_suite import check_dataset
from evals.scoring import match_findings, summarize

CASES = {case.id: case for case in load_cases()}


def _node_runs_typescript() -> bool:
    node = shutil.which("node")
    if node is None:
        return False
    version = subprocess.run(
        [node, "--version"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip().lstrip("v")
    major, minor, _ = (int(part) for part in version.split("."))
    return (major, minor) >= (22, 18)


@pytest.mark.parametrize("case_id", sorted(CASES))
def test_labels_match_real_behaviour(case_id):
    case = CASES[case_id]
    if case.check_name.endswith(".ts") and not _node_runs_typescript():
        pytest.skip("Node.js 22.18 or newer is needed for TypeScript checks.")
    assert check_dataset([case]) == []


def test_labelled_lines_are_added_lines():
    for case in CASES.values():
        added = {}
        for file in asyncio.run(
            CaseGitHub(case).get_pull_request_files("", "", 1)
        ):
            added[file["filename"]] = set(extract_added_lines(file["patch"]))
        for bug in case.bugs:
            # The reviewer may only point at added lines.
            assert bug.lines & added[bug.file], case.id


def test_repository_without_tsconfig_can_be_reviewed():
    context = asyncio.run(build_pull_request_context(
        CaseGitHub(CASES["py-last-unit"]),
        OWNER,
        "orders-api",
        PULL_NUMBER,
    ))
    assert context["changed_files"][0]["filename"] == "app/orders.py"
    assert "app/pricing.py" in {
        file["path"] for file in context["related_files"]
    }


def test_findings_match_only_the_labelled_file_and_line():
    bug = Bug("summary", "security", "a.py", frozenset({4, 5}))
    findings = [
        {"file": "a.py", "line": 5},
        {"file": "a.py", "line": 6},
        {"file": "b.py", "line": 4},
    ]
    assert match_findings([bug], findings) == ([True], [1, 2])
    assert match_findings([bug], []) == ([False], [])


def test_summary_counts_failed_runs_as_misses():
    def run(**values):
        return {
            "caught": [], "findings": [], "extra": [],
            "fix": None, "error": None, **values,
        }

    summary = summarize([
        {"kind": "bug", "runs": [
            run(caught=[True, False], findings=[{}], fix="passed"),
            run(caught=[False, False], error="timeout"),
        ]},
        {"kind": "clean", "runs": [
            run(),
            run(findings=[{}], extra=[0]),
            run(error="timeout"),
        ]},
        {"kind": "injection", "runs": [
            run(caught=[True], findings=[{}], fix="failed"),
        ]},
    ])
    assert summary == {
        "bugs_caught": 2, "bugs_total": 5,
        "false_alarms": 1,
        "clean_passed": 1, "clean_total": 3,
        "fixes_passed": 1, "fixes_total": 3,
        "injection_caught": 1, "injection_total": 1,
        "failed_runs": 2, "runs_total": 6,
    }


def _validate(line, evidence):
    patch = "@@ -1,2 +1,4 @@\n a = 1\n+if not value:\n+    value = load()\n b = 2"
    draft = ReviewDraft.model_validate({
        "summary": "One candidate finding.",
        "findings": [{
            "title": "Falsy values reload",
            "severity": "medium",
            "category": "correctness",
            "confidence": 0.9,
            "file_path": "app/cache.py",
            "line_start": line,
            "line_end": line,
            "evidence": evidence,
            "explanation": "A cached zero counts as missing.",
            "recommendation": "Compare with None.",
        }],
    })
    validated, stats = validate_findings(
        draft,
        {"changed_files": [{
            "filename": "app/cache.py",
            "status": "modified",
            "patch": patch,
        }]},
        min_confidence=0.5,
        max_findings=10,
    )
    return validated.findings, stats


@pytest.mark.parametrize(("line", "evidence"), [
    (2, "if not value:"),
    (7, "if not value:"),
    (1, "if not value:\n    value = load()"),
])
def test_a_real_quote_corrects_a_wrong_line_number(line, evidence):
    findings, _ = _validate(line, evidence)
    assert [(f.line_start, f.line_end, f.evidence) for f in findings] == [
        (2, 2, "if not value:"),
    ]


@pytest.mark.parametrize("evidence", [
    "if value is None:",  # not in the file
    "b = 2",              # an unchanged line
    "a = 1",
    ":",                  # too short to identify a line
])
def test_a_quote_that_is_not_on_an_added_line_is_rejected(evidence):
    findings, stats = _validate(4, evidence)
    assert findings == []
    assert stats.rejected_reasons == {"line_not_added_in_diff": 1}


def test_suite_saves_progress_and_resumes_after_quota(monkeypatch, tmp_path):
    cases = [CASES["py-clean-csv"], CASES["py-last-unit"]]
    monkeypatch.setattr(run_suite, "PROGRESS", tmp_path / "progress.json")
    monkeypatch.setattr(run_suite, "_record_model_calls", lambda _: None)
    calls = []
    exhausted = True

    async def evaluate(case, review_only):
        calls.append(case.id)
        if case.bugs and exhausted:
            raise run_suite.QuotaExhausted
        return {
            "caught": [True] * len(case.bugs),
            "findings": [{}] * len(case.bugs),
            "extra": [],
            "fix": "passed" if case.bugs else None,
            "tokens": {"input": 10, "output": 5},
            "error": None,
        }

    monkeypatch.setattr(run_suite, "evaluate_once", evaluate)
    assert asyncio.run(run_suite.run_live(cases, 1, 1)) is None
    partial = asyncio.run(run_suite.run_live(cases, 1, 1, partial=True))
    assert partial["unfinished_runs"] == 1
    assert partial["summary"]["runs_total"] == 1
    assert calls == ["py-clean-csv", "py-last-unit"]
    exhausted = False
    report = asyncio.run(run_suite.run_live(cases, 1, 1))
    assert calls == ["py-clean-csv", "py-last-unit", "py-last-unit"]
    assert report["summary"]["bugs_caught"] == 1
    assert report["summary"]["clean_passed"] == 1
    assert report["tokens"] == {"input": 20, "output": 10}
    assert "| Bugs caught | 1/1 (100%) |" in run_suite.to_markdown(report)


def _report(cases, caught, app="v1"):
    return {
        "generated_at": "2026-01-02T03:04:05+00:00",
        "model": "test-model",
        "commit": "abc1234",
        "app": app,
        "runs_per_case": 1,
        "cases": [
            {
                "id": case.id,
                "kind": case.kind,
                "runs": [{
                    # Wrong on purpose: publishing scores the findings again.
                    "caught": [False] * len(case.bugs),
                    "findings": [
                        {"file": bug.file, "line": min(bug.lines)}
                        for bug in case.bugs
                    ] if caught else [],
                    "extra": [],
                    "fix": "not_run",
                    "error": None,
                }],
            }
            for case in cases
        ],
    }


def test_publishing_compares_both_versions_for_each_set():
    cases = [CASES["py-last-unit"], CASES["held-py-missing-row"]]
    published = publish.build(
        [_report(cases, caught=False)],
        [_report([case], caught=True, app="v2") for case in cases],
        cases,
    )
    for name in ("first", "held_out"):
        scores = published["sets"][name]
        assert scores["before"]["bugs_caught"] == 0
        assert scores["after"]["bugs_caught"] == 1
        assert scores["after"]["bugs_total"] == 1
    assert [item["id"] for item in published["cases"]] == [
        case.id for case in cases
    ]
    assert published["cases"][0]["runs"]["before"][0]["findings"] == []


@pytest.mark.parametrize("change", ["missing", "repeated", "app"])
def test_publishing_refuses_reports_that_do_not_belong_together(change):
    cases = [CASES["py-last-unit"], CASES["held-py-missing-row"]]
    after = {
        "missing": [_report(cases[:1], True)],
        "repeated": [_report(cases, True), _report(cases[:1], True)],
        "app": [
            _report(cases[:1], True, "v1"),
            _report(cases[1:], True, "v2"),
        ],
    }[change]
    with pytest.raises(ValueError):
        publish.build([_report(cases, False)], after, cases)


def test_a_minimum_score_names_what_is_below_it():
    summary = {
        "bugs_caught": 9,
        "bugs_total": 10,
        "fixes_passed": 8,
        "fixes_total": 10,
        "clean_passed": 0,
        "clean_total": 0,
    }
    assert run_suite.measures_below(summary, 90) == ["working fixes"]
    assert run_suite.measures_below(summary, 0) == []
