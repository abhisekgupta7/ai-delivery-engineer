"""Measure the reviewer and repair workflows on labelled pull requests.

    python -m evals.run_suite --check        # validate the dataset, no API key
    python -m evals.run_suite                # one live run, needs Gemini, Docker
    python -m evals.run_suite --runs 3
    python -m evals.run_suite --set held-out --review-only
    python -m evals.run_suite --rescore results/<time>.json

Every finished run is saved at once. If Gemini is unavailable or out of quota,
runs stay unfinished; the same command later continues where it left off, as
long as the code, dataset, model and thinking level are unchanged. A complete
live run writes results/<time>.json and .md. Use evals.publish to show reports on the website.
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


class ProviderUnavailable(RuntimeError):
    """Gemini could not answer, which says nothing about the reviewer."""


class QuotaExhausted(ProviderUnavailable):
    """No further request will work for now."""


def _provider_error(message: str) -> type[ProviderUnavailable] | None:
    if "RESOURCE_EXHAUSTED" in message:
        # A per-minute limit clears by itself. A daily one does not.
        return (
            ProviderUnavailable if "PerMinute" in message else QuotaExhausted
        )
    if "UNAVAILABLE" in message:
        return ProviderUnavailable
    return None


class _Recorder:
    """What happened inside one run, beyond what the workflows return."""

    def __init__(self) -> None:
        # Why the latest model call failed, if the provider was at fault.
        self.provider_error: type[ProviderUnavailable] | None = None
        self.drafts: list[Any] = []
        self.tokens = {"input": 0, "output": 0}


_recorder: ContextVar[_Recorder] = ContextVar("recorder")


class _Pacer:
    """Space model calls evenly to stay under a per-minute limit."""

    def __init__(self, per_minute: int) -> None:
        self._interval = 60 / per_minute
        self._next = 0.0

    async def wait(self) -> None:
        now = time.monotonic()
        start = max(now, self._next)
        self._next = start + self._interval
        await asyncio.sleep(start - now)


def _record_model_calls(requests_per_minute: int) -> None:
    from app.integrations.gemini import client

    generate = client.GeminiClient.generate_structured
    read_usage = client._TokenUsageMetricsCallback._usage
    pacer = _Pacer(requests_per_minute)

    async def recorded(self, prompt, schema):
        await pacer.wait()
        try:
            result = await generate(self, prompt, schema)
        except client.GeminiAPIError as exc:
            _recorder.get().provider_error = _provider_error(str(exc))
            raise
        _recorder.get().provider_error = None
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


async def evaluate_once(
    case: Case,
    review_only: bool = False,
) -> dict[str, Any]:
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
    if recorder.provider_error and review.report is None:
        raise recorder.provider_error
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
    if review_only:
        result["fix"] = "not_run"
    if review_only or not review.report.findings:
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
    if recorder.provider_error and repair.proposal is None:
        raise recorder.provider_error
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


def _progress_file(model: str) -> Path:
    return PROGRESS.with_name(f"{PROGRESS.stem}-{model}.json")


def _load_progress(identity: list[str]) -> dict[str, Any]:
    """Return finished runs, unless they measured something else."""
    path = _progress_file(identity[2])
    if path.exists():
        progress = json.loads(path.read_text(encoding="utf-8"))
        if progress["identity"] == identity:
            return progress["runs"]
        print("Earlier progress used other code or cases. Restarting.")
    return {}


async def run_live(
    cases: list[Case],
    runs: int,
    concurrency: int,
    requests_per_minute: int = 60,
    review_only: bool = False,
    partial: bool = False,
) -> dict[str, Any] | None:
    """Return the report, or None when Gemini left runs unfinished.

    A partial report covers the runs saved so far and makes no requests.
    """
    from app.core.config import settings

    semaphore = asyncio.Semaphore(concurrency)
    quota_exhausted = asyncio.Event()
    if partial:
        quota_exhausted.set()
    identity = [
        _dataset_digest(load_cases()),
        _app_digest(),
        settings.gemini_model + ("-review-only" if review_only else ""),
        settings.gemini_thinking_level,
    ]
    finished = _load_progress(identity)
    _record_model_calls(requests_per_minute)

    async def run(case: Case, number: int) -> dict[str, Any] | None:
        key = f"{case.id}#{number + 1}"
        if key in finished:
            return finished[key]
        async with semaphore:
            if quota_exhausted.is_set():
                return None
            try:
                result = await evaluate_once(case, review_only)
            except ProviderUnavailable as exc:
                if isinstance(exc, QuotaExhausted):
                    quota_exhausted.set()
                print(f"{key}: {exc.__class__.__name__}", flush=True)
                return None
        finished[key] = result
        _progress_file(identity[2]).write_text(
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
    done = sum(outcome is not None for outcome in outcomes)
    if done < len(outcomes) and not (partial and done):
        reason = (
            "Gemini quota is exhausted"
            if quota_exhausted.is_set()
            else "Gemini was unavailable for some runs"
        )
        print(
            f"{reason}: {done} of {len(outcomes)} runs are saved. "
            "Run the same command later to continue."
        )
        return None
    report_cases = await describe_cases(
        cases,
        [
            [run for run in outcomes[index:index + runs] if run is not None]
            for index in range(0, len(outcomes), runs)
        ],
    )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        ),
        "model": settings.gemini_model,
        "thinking_level": settings.gemini_thinking_level or "model default",
        "commit": _git("rev-parse", "--short", "HEAD"),
        "uncommitted_changes": bool(_git("status", "--porcelain", "../app")),
        "app": identity[1],
        "dataset": identity[0],
        "review_only": review_only,
        "runs_per_case": runs,
        "unfinished_runs": len(outcomes) - done,
        "tokens": {
            direction: sum(
                run["tokens"][direction]
                for run in outcomes
                if run is not None
            )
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
            "held_out": case.held_out,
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


def rescore(report: dict[str, Any], cases: list[Case]) -> dict[str, Any]:
    """Apply the current labels to the findings of an earlier report."""
    by_id = {case.id: case for case in cases}
    for item in report["cases"]:
        case = by_id[item["id"]]
        item["held_out"] = case.held_out
        for run in item["runs"]:
            run["caught"], run["extra"] = match_findings(
                case.bugs,
                run["findings"],
            )
    report["dataset"] = _dataset_digest(
        [by_id[item["id"]] for item in report["cases"]]
    )
    report["summary"] = summarize(report["cases"])
    return report


def _save(report: dict[str, Any], name: str) -> str:
    (RESULTS / f"{name}.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    markdown = to_markdown(report)
    (RESULTS / f"{name}.md").write_text(
        markdown,
        encoding="utf-8",
        newline="\n",
    )
    return markdown


def _percent(part: int, whole: int) -> str:
    return f"{part}/{whole} ({part / whole:.0%})" if whole else "n/a"


def measures_below(summary: dict[str, int], percent: int) -> list[str]:
    return [
        label
        for label, part, whole in (
            ("bugs caught", "bugs_caught", "bugs_total"),
            ("working fixes", "fixes_passed", "fixes_total"),
            ("clean pull requests left alone", "clean_passed", "clean_total"),
        )
        if 100 * summary[part] < percent * summary[whole]
    ]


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
        f"| Unfinished runs | {report.get('unfinished_runs', 0)} |",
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
    parser.add_argument("--requests-per-minute", type=int, default=60)
    parser.add_argument("--only", nargs="*", help="case ids")
    parser.add_argument("--set", choices=["first", "held-out"])
    parser.add_argument("--review-only", action="store_true")
    parser.add_argument(
        "--partial",
        action="store_true",
        help="report the runs saved so far, without new requests",
    )
    parser.add_argument(
        "--fail-under",
        type=int,
        default=0,
        metavar="PERCENT",
        help="exit with 1 if fewer bugs are caught or fixed than this",
    )
    parser.add_argument("--rescore", type=Path, metavar="REPORT")
    args = parser.parse_args()

    cases = load_cases()
    if args.set:
        held_out = args.set == "held-out"
        cases = [case for case in cases if case.held_out == held_out]
    if args.only:
        unknown = set(args.only) - {case.id for case in cases}
        if unknown:
            parser.error(f"unknown cases: {', '.join(sorted(unknown))}")
        cases = [case for case in cases if case.id in args.only]

    problems = check_dataset(cases)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print(f"Dataset is valid: {len(cases)} pull requests.")
    if args.check:
        return 0
    if args.rescore:
        report = json.loads(args.rescore.read_text(encoding="utf-8"))
        print(_save(
            rescore(report, load_cases()),
            f"{args.rescore.stem}-rescored",
        ))
        return 0

    # Fail before spending tokens if patches could not be checked.
    run_check(cases[0], cases[0].head, use_docker=True)
    RESULTS.mkdir(exist_ok=True)
    report = asyncio.run(run_live(
        cases,
        args.runs,
        args.concurrency,
        args.requests_per_minute,
        args.review_only,
        args.partial,
    ))
    if report is None:
        return 2
    name = report["generated_at"][:19].replace(":", "").replace("T", "-")
    print(_save(report, name))
    if report["summary"]["failed_runs"]:
        print("Some runs failed. They are counted as misses.")
    if below := measures_below(report["summary"], args.fail_under):
        print(f"Below {args.fail_under}%: {', '.join(below)}.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
