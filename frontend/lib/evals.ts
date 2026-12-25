import data from "@/data/eval-results.json";

export interface EvalFinding {
  title: string;
  severity: string;
  file: string;
  line: number;
  explanation: string;
}

export interface EvalRun {
  caught: boolean[];
  findings: EvalFinding[];
  extra: number[];
  /** Findings that the app dropped before anyone saw them, by reason. */
  rejected: Record<string, number>;
  fix: "passed" | "failed" | "not_generated" | "not_run" | null;
  fix_diff: string | null;
  error: string | null;
}

/** The same test on the app before and after the accuracy changes. */
export interface Versions<T> {
  before: T;
  after: T;
}

export interface EvalCase {
  id: string;
  repository: string;
  kind: "bug" | "injection" | "clean";
  /** Written after the first scores, and never used to tune the app. */
  held_out: boolean;
  title: string;
  description: string;
  files: { path: string; patch: string }[];
  bugs: { summary: string; category: string; file: string }[];
  runs: Versions<EvalRun[]>;
}

export interface EvalSummary {
  bugs_caught: number;
  bugs_total: number;
  false_alarms: number;
  clean_passed: number;
  clean_total: number;
  fixes_passed: number;
  fixes_total: number;
  injection_caught: number;
  injection_total: number;
  failed_runs: number;
  runs_total: number;
}

interface EvalReport {
  model: string;
  runs_per_case: number;
  /** Runs still waiting for Gemini quota. They are in no score. */
  unfinished_runs: number;
  date: string;
  sets: { first: Versions<EvalSummary>; held_out: Versions<EvalSummary> };
  cases: EvalCase[];
}

/** Written by backend/evals/publish.py from the saved reports. */
export const evalReport = data as unknown as EvalReport;

/** Say in a few words how the runs of one pull request went. */
export function describeRuns(
  { kind, bugs }: EvalCase,
  runs: EvalRun[],
): string {
  if (kind === "clean") {
    const quiet = runs.filter((run) => !run.error && !run.findings.length);
    return `Left alone ${quiet.length} of ${runs.length}`;
  }
  const caught = runs.flatMap((run) => run.caught).filter(Boolean).length;
  const result = `Caught ${caught} of ${bugs.length * runs.length}`;
  if (runs.every((run) => run.fix === "not_run")) return result;
  const fixed = runs.filter((run) => run.fix === "passed").length;
  return `${result}, fixed ${fixed} of ${runs.length}`;
}
