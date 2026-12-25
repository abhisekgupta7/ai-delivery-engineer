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
  fix: "passed" | "failed" | "not_generated" | null;
  fix_diff: string | null;
  error: string | null;
}

export interface EvalCase {
  id: string;
  repository: string;
  kind: "bug" | "injection" | "clean";
  title: string;
  description: string;
  files: { path: string; patch: string }[];
  bugs: { summary: string; category: string; file: string }[];
  runs: EvalRun[];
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
  /** Null until a complete run has been published. */
  summary: EvalSummary | null;
  cases: EvalCase[];
  generated_at?: string;
  model?: string;
  commit?: string;
  runs_per_case?: number;
}

export const evalReport = data as EvalReport;

export const plantedBugs = evalReport.cases.reduce(
  (total, item) => total + item.bugs.length,
  0,
);

/** Say in a few words how the runs of one pull request went. */
export function describeResult({ kind, bugs, runs }: EvalCase): string {
  if (kind === "clean") {
    const quiet = runs.filter((run) => !run.error && !run.findings.length);
    return `Left alone ${quiet.length} of ${runs.length}`;
  }
  const caught = runs.flatMap((run) => run.caught).filter(Boolean).length;
  const fixed = runs.filter((run) => run.fix === "passed").length;
  return `Caught ${caught} of ${bugs.length * runs.length}, fixed ${fixed} of ${runs.length}`;
}
