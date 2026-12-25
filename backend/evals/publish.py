"""Show saved reports on the website.

    python -m evals.publish --before results/a.json results/b.json \\
                            --after results/c.json results/d.json

Before and after each need every pull request exactly once, reviewed by one
version of the app. The model must be the same in all of them. All of them are scored with the current labels.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from evals.dataset import ROOT, Case, load_cases
from evals.run_suite import rescore
from evals.scoring import summarize

PUBLISHED = ROOT.parents[1] / "frontend" / "data" / "eval-results.json"
SETS = {"first": False, "held_out": True}


def _merge(
    reports: list[dict[str, Any]],
    cases: list[Case],
) -> dict[str, dict[str, Any]]:
    """Return the described pull requests of several reports, by id."""
    merged: dict[str, dict[str, Any]] = {}
    for report in reports:
        for item in rescore(report, cases)["cases"]:
            if item["id"] in merged:
                raise ValueError(f"{item['id']} is in two reports.")
            merged[item["id"]] = item
    missing = {case.id for case in cases} - merged.keys()
    if missing:
        raise ValueError(f"No result for {', '.join(sorted(missing))}.")
    return merged


def _same(reports: list[dict[str, Any]], field: str) -> Any:
    # Reports made before a field was added do not have it.
    values = {report[field] for report in reports if field in report}
    if len(values) != 1:
        raise ValueError(f"The reports differ in {field}: {values}")
    return values.pop()


def build(
    before: list[dict[str, Any]],
    after: list[dict[str, Any]],
    cases: list[Case],
) -> dict[str, Any]:
    versions = {
        "before": _merge(before, cases),
        "after": _merge(after, cases),
    }
    for reports in (before, after):
        _same(reports, "commit")
        _same(reports, "app")
    return {
        "model": _same(before + after, "model"),
        "runs_per_case": _same(before + after, "runs_per_case"),
        "unfinished_runs": sum(
            report.get("unfinished_runs", 0) for report in after
        ),
        "date": max(report["generated_at"] for report in after)[:10],
        "sets": {
            name: {
                version: summarize([
                    item
                    for item in merged.values()
                    if item["held_out"] == held_out
                ])
                for version, merged in versions.items()
            }
            for name, held_out in SETS.items()
        },
        "cases": [
            {
                **versions["after"][case.id],
                "runs": {
                    version: merged[case.id]["runs"]
                    for version, merged in versions.items()
                },
            }
            for case in cases
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--before", nargs="+", type=Path, required=True)
    parser.add_argument("--after", nargs="+", type=Path, required=True)
    args = parser.parse_args()

    def read(paths: list[Path]) -> list[dict[str, Any]]:
        return [json.loads(path.read_text(encoding="utf-8")) for path in paths]

    try:
        published = build(read(args.before), read(args.after), load_cases())
    except ValueError as exc:
        parser.error(str(exc))
    PUBLISHED.write_text(
        json.dumps(published, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(f"Published {len(published['cases'])} pull requests.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
