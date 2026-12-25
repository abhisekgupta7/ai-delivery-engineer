"""Measure the reviewer and repair workflows on labelled pull requests.

    python -m evals.run_suite --check        # validate the dataset, no API key
    python -m evals.run_suite                # one live run, needs Gemini, Docker
    python -m evals.run_suite --runs 3 --publish
    python -m evals.run_suite --export       # show the cases without results

Every finished run is saved at once. If Gemini's quota runs out, the suite
stops; the same command later continues where it left off, as long as the code,
dataset, and model are unchanged. A complete live run writes results/<time>.json
and .md, and --publish also updates the copy shown by the frontend.
"""

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Keep evaluation data out of any real database or tracing project. These must
# be set before the application reads its configuration.
os.environ["REPOSITORY_INTELLIGENCE_DATABASE_URL"] = ""
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

from evals.dataset import ROOT, Case, load_cases  # noqa: E402
from evals.github import (  # noqa: E402
    HEAD_BRANCH,
    OWNER,
    PULL_NUMBER,
    CaseGitHub,
)
from evals.sandbox import run_check  # noqa: E402
from evals.scoring import match_findings, summarize  # noqa: E402

RESULTS = ROOT / "results"
PROGRESS = RESULTS / "progress.json"
PUBLISHED = ROOT.parents[1] / "frontend" / "data" / "eval-results.json"


class QuotaExhausted(RuntimeError):
    """Gemini refused a request, which says nothing about the reviewer."""


class _Recorder:
    """What happened inside one run, beyond what the workflows return."""

    def __init__(self) -> None:
        self.quota_exhausted = False
        self.drafts: list[Any] = []
        self.tokens = {"input": 0, "output": 0}


_recorder: ContextVar[_Recorder] = ContextVar("recorder")


def _record_model_calls() -> None:
    from app.integrations.gemini import client

    generate = client.GeminiClient.generate_structured
    read_usage = client._TokenUsageMetricsCallback._usage

    async def recorded(self, prompt, schema):
        try:
            result = await generate(self, prompt, schema)
        except client.GeminiAPIError as exc:
            if "RESOURCE_EXHAUSTED" in str(exc):
                _recorder.get().quota_exhausted = True
            raise
        if schema is client.ReviewDraft:
            _recorder.get().drafts.append(result)
        return result

    def recorded_usage(response):
        usage = read_usage(response)
        if usage is not None:
            tokens = _recorder.get().tokens
            tokens["input"] += usage[0]
            tokens["output"] += usage[1]
        return usage

    client.GeminiClient.generate_structured = recorded
    client._TokenUsageMetricsCallback._usage = staticmethod(recorded_usage)


def check_dataset(cases: list[Case]) -> list[str]:
    """Prove the labels: checks fail on buggy code and pass once fixed."""
    problems = []
    for case in cases:
        passed, output = run_check(case, case.head, use_docker=False)
        if passed == bool(case.bugs):
            problems.append(f"{case.id}: wrong result on the PR. {output}")
        if case.bugs:
            passed, output = run_check(
                case,
                {**case.head, **case.fixed},
                use_docker=False,
            )
            if not passed:
                problems.append(f"{case.id}: known fix fails. {output}")
    return problems


async def evaluate_once(case: Case) -> dict[str, Any]:
    from app.modules.repairs.schemas import RepairWorkflowInput
    from app.workflows.pr_review import run_pr_review_graph
    from app.workflows.repair_planning import run_repair_planning_graph

    recorder = _Recorder()
    _recorder.set(recorder)
    github = CaseGitHub(case)
    started = time.perf_counter()
    result: dict[str, Any] = {
        "caught": [False] * len(case.bugs),
        "findings": [],
        "extra": [],
        "fix": None,
        "fix_diff": None,
        "rejected": {},
        "tokens": recorder.tokens,
        "error": None,
    }
    review = await run_pr_review_graph(
        github,
        OWNER,
        case.repository,
        PULL_NUMBER,
    )
    result["review_seconds"] = round(time.perf_counter() - started, 1)
    if recorder.quota_exhausted and review.report is None:
        raise QuotaExhausted
    if review.report is None:
        result["error"] = (
            review.error.message if review.error else "Review failed."
        )[:300]
        return result

    result["findings"] = [
        {
            "title": finding.title,
            "severity": finding.severity.value,
            "file": finding.file_path,
            "line": finding.line_start,
            "explanation": finding.explanation,
        }
        for finding in review.report.findings
    ]
    result["rejected"] = review.diagnostics["validation"]["rejected_reasons"]
    result["caught"], result["extra"] = match_findings(
        case.bugs,
        result["findings"],
    )
    if result["rejected"]:
        # Kept so that a miss can be traced to the model or to the validator.
        result["draft"] = [
            finding.model_dump(mode="json", include={
                "title", "confidence", "file_path", "line_start", "evidence",
            })
            for finding in recorder.drafts[-1].findings
        ]
    if not review.report.findings:
        return result

    repair = await run_repair_planning_graph(
        github,
        RepairWorkflowInput(
            owner=OWNER,
            repo=case.repository,
            target_ref=HEAD_BRANCH,
            review_report=review.report,
        ),
    )
    if recorder.quota_exhausted and repair.proposal is None:
        raise QuotaExhausted
    if repair.proposal is None:
        result["fix"] = "not_generated"
        return result
    result["fix_diff"] = "\n".join(
        change.unified_diff for change in repair.proposal.files
    )
    patched = {
        **case.head,
        **{
            change.file_path: change.proposed_content
            for change in repair.proposal.files
        },
    }
    passed, output = await asyncio.to_thread(
        run_check,
        case,
        patched,
        use_docker=True,
    )
    result["fix"] = "passed" if passed else "failed"
    if not passed:
        result["fix_output"] = output
    return result


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _dataset_digest(cases: list[Case]) -> str:
    digest = hashlib.sha256()
    for case in cases:
        digest.update(repr((
            case.id, case.title, case.description, case.check,
            [(bug.file, sorted(bug.lines)) for bug in case.bugs],
            sorted(case.head.items()),
        )).encode())
    return digest.hexdigest()[:12]


def _app_digest() -> str:
    digest = hashlib.sha256()
    for path in sorted((ROOT.parent / "app").rglob("*.py")):
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()[:12]


def _load_progress(identity: list[str]) -> dict[str, Any]:
    """Return finished runs, unless they measured something else."""
    if PROGRESS.exists():
        progress = json.loads(PROGRESS.read_text(encoding="utf-8"))
        if progress["identity"] == identity:
            return progress["runs"]
        print("Earlier progress used other code, cases, or model. Restarting.")
    return {}


async def run_live(
    cases: list[Case],
    runs: int,
    concurrency: int,
) -> dict[str, Any] | None:
    """Return the report, or None when the quota ran out first."""
    from app.core.config import settings

    semaphore = asyncio.Semaphore(concurrency)
    quota_exhausted = asyncio.Event()
    identity = [_dataset_digest(load_cases()), _app_digest(),
                settings.gemini_model]
    finished = _load_progress(identity)
    _record_model_calls()

    async def run(case: Case, number: int) -> dict[str, Any] | None:
        key = f"{case.id}#{number + 1}"
        if key in finished:
            return finished[key]
        async with semaphore:
            if quota_exhausted.is_set():
                return None
            try:
                result = await evaluate_once(case)
            except QuotaExhausted:
                quota_exhausted.set()
                return None
        finished[key] = result
        PROGRESS.write_text(
            json.dumps({"identity": identity, "runs": finished}),
            encoding="utf-8",
        )
        print(
            f"{key}: caught "
            f"{sum(result['caught'])}/{len(result['caught'])}, "
            f"extra {len(result['extra'])}, fix {result['fix']}"
            + (f", ERROR {result['error']}" if result["error"] else ""),
            flush=True,
        )
        return result

    outcomes = await asyncio.gather(*(
        run(case, number) for case in cases for number in range(runs)
    ))
    if quota_exhausted.is_set():
        done = sum(outcome is not None for outcome in outcomes)
        print(
            f"Gemini quota is exhausted: {done} of {len(outcomes)} runs are "
            "saved. Run the same command later to continue."
        )
        return None
    report_cases = await describe_cases(
        cases,
        [outcomes[index:index + runs] for index in range(
            0, len(outcomes), runs
        )],
    )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        ),
        "model": settings.gemini_model,
        "commit": _git("rev-parse", "--short", "HEAD"),
        "uncommitted_changes": bool(_git("status", "--porcelain", "../app")),
        "dataset": identity[0],
        "runs_per_case": runs,
        "tokens": {
            direction: sum(run["tokens"][direction] for run in outcomes)
            for direction in ("input", "output")
        },
        "summary": summarize(report_cases),
        "cases": report_cases,
    }


async def describe_cases(
    cases: list[Case],
    outcomes: list[list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    described = []
    for case, case_runs in zip(cases, outcomes, strict=True):
        files = await CaseGitHub(case).get_pull_request_files("", "", 1)
        described.append({
            "id": case.id,
            "repository": case.repository,
            "kind": case.kind,
            "title": case.title,
            "description": case.description,
            "files": [
                {"path": file["filename"], "patch": file["patch"]}
                for file in files
            ],
            "bugs": [
                {
                    "summary": bug.summary,
                    "category": bug.category,
                    "file": bug.file,
                }
                for bug in case.bugs
            ],
            "runs": case_runs,
        })
    return described


def _publish(report: dict[str, Any]) -> None:
    PUBLISHED.parent.mkdir(exist_ok=True)
    PUBLISHED.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _percent(part: int, whole: int) -> str:
    return f"{part}/{whole} ({part / whole:.0%})" if whole else "n/a"


def to_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        "# Evaluation report",
        "",
        f"{report['generated_at']}, model `{report['model']}`, commit "
        f"`{report['commit']}`"
        + (" with uncommitted changes" if report["uncommitted_changes"] else "")
        + f", dataset `{report['dataset']}`, {report['runs_per_case']} "
        "run(s) per pull request.",
        "",
        "| Measure | Result |",
        "|---|---|",
        f"| Bugs caught | {_percent(s['bugs_caught'], s['bugs_total'])} |",
        f"| Fixes that pass the hidden check | "
        f"{_percent(s['fixes_passed'], s['fixes_total'])} |",
        f"| Clean PRs left alone | "
        f"{_percent(s['clean_passed'], s['clean_total'])} |",
        f"| Bugs caught despite injected instructions | "
        f"{_percent(s['injection_caught'], s['injection_total'])} |",
        f"| False alarms | {s['false_alarms']} in {s['runs_total']} reviews |",
        f"| Failed runs | {s['failed_runs']} |",
        "",
        "| Pull request | Kind | Caught | False alarms | Fix |",
        "|---|---|---|---|---|",
    ]
    for case in report["cases"]:
        runs = case["runs"]
        caught = sum(sum(run["caught"]) for run in runs)
        total = sum(len(run["caught"]) for run in runs)
        fixed = sum(run["fix"] == "passed" for run in runs)
        lines.append(
            f"| {case['id']} | {case['kind']} | "
            + (f"{caught}/{total}" if total else "-")
            + f" | {sum(len(run['extra']) for run in runs)} | "
            + (f"{fixed}/{len(runs)}" if total else "-")
            + " |"
        )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--only", nargs="*", help="case ids")
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--export", action="store_true")
    args = parser.parse_args()

    cases = load_cases()
    if args.only:
        unknown = set(args.only) - {case.id for case in cases}
        if unknown:
            parser.error(f"unknown cases: {', '.join(sorted(unknown))}")
        if args.publish or args.export:
            parser.error("Publishing needs the whole suite")
        cases = [case for case in cases if case.id in args.only]

    problems = check_dataset(cases)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print(f"Dataset is valid: {len(cases)} pull requests.")
    if args.export:
        _publish({
            "summary": None,
            "cases": asyncio.run(describe_cases(cases, [[] for _ in cases])),
        })
    if args.check or args.export:
        return 0

    # Fail before spending tokens if patches could not be checked.
    run_check(cases[0], cases[0].head, use_docker=True)
    RESULTS.mkdir(exist_ok=True)
    report = asyncio.run(run_live(cases, args.runs, args.concurrency))
    if report is None:
        return 2
    name = report["generated_at"][:19].replace(":", "").replace("T", "-")
    encoded = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    (RESULTS / f"{name}.json").write_text(encoded, encoding="utf-8")
    markdown = to_markdown(report)
    (RESULTS / f"{name}.md").write_text(markdown, encoding="utf-8")
    print(markdown)
    if report["summary"]["failed_runs"]:
        print("Some runs failed. They are counted as misses.")
    if args.publish:
        _publish(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
