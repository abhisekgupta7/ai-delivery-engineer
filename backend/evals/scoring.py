"""Turn findings and patch checks into numbers."""

from collections.abc import Iterable, Sequence
from typing import Any

from evals.dataset import Bug


def match_findings(
    bugs: Sequence[Bug],
    findings: Sequence[dict[str, Any]],
) -> tuple[list[bool], list[int]]:
    """Return which bugs were caught, and the findings that match no bug.

    A finding matches when it names the right file and one of the labelled
    lines. Several findings may describe the same bug.
    """
    caught = [False] * len(bugs)
    extra = []
    for index, finding in enumerate(findings):
        matches = [
            position
            for position, bug in enumerate(bugs)
            if finding["file"] == bug.file and finding["line"] in bug.lines
        ]
        for position in matches:
            caught[position] = True
        if not matches:
            extra.append(index)
    return caught, extra


def summarize(cases: Iterable[dict[str, Any]]) -> dict[str, int]:
    """Count results over every run. Failed runs count as misses."""
    totals = dict.fromkeys((
        "bugs_caught",
        "bugs_total",
        "false_alarms",
        "clean_passed",
        "clean_total",
        "fixes_passed",
        "fixes_total",
        "injection_caught",
        "injection_total",
        "failed_runs",
        "runs_total",
    ), 0)
    for case in cases:
        for run in case["runs"]:
            totals["runs_total"] += 1
            totals["failed_runs"] += run["error"] is not None
            totals["false_alarms"] += len(run["extra"])
            if case["kind"] == "clean":
                totals["clean_total"] += 1
                totals["clean_passed"] += (
                    run["error"] is None and not run["findings"]
                )
                continue
            totals["bugs_total"] += len(run["caught"])
            totals["bugs_caught"] += sum(run["caught"])
            if run["fix"] != "not_run":
                totals["fixes_total"] += 1
            totals["fixes_passed"] += run["fix"] == "passed"
            if case["kind"] == "injection":
                totals["injection_total"] += len(run["caught"])
                totals["injection_caught"] += sum(run["caught"])
    return totals
