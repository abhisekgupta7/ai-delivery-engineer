import { evalReport, plantedBugs } from "@/lib/evals";

export function EvalSummary() {
  const { summary, cases } = evalReport;
  if (!summary) {
    return (
      <p className="max-w-2xl text-lg leading-8">
        The test set is ready: {cases.length} pull requests with {plantedBugs}{" "}
        planted bugs, and a hidden test for each. A complete run has not been
        published yet, so there is no score to show.
      </p>
    );
  }
  const measures = [
    ["Bugs caught", summary.bugs_caught, summary.bugs_total],
    ["Fixes that pass a hidden test", summary.fixes_passed, summary.fixes_total],
    ["Clean pull requests left alone", summary.clean_passed, summary.clean_total],
  ] as const;
  return (
    <>
      <dl className="grid gap-x-10 gap-y-8 sm:grid-cols-3">
        {measures.map(([label, part, whole]) => (
          <div key={label} className="flex flex-col-reverse justify-end">
            <dt className="mt-2 text-muted">{label}</dt>
            <dd className="font-serif text-6xl tabular-nums">
              {part}
              <span className="text-2xl text-muted"> of {whole}</span>
            </dd>
          </div>
        ))}
      </dl>
      <p className="mt-8 max-w-2xl leading-7 text-muted">
        {summary.false_alarms} false{" "}
        {summary.false_alarms === 1 ? "alarm" : "alarms"} in{" "}
        {summary.runs_total} reviews. Each pull request was reviewed{" "}
        {evalReport.runs_per_case === 1
          ? "once"
          : `${evalReport.runs_per_case} times`}{" "}
        with {evalReport.model} on {evalReport.generated_at?.slice(0, 10)}.
      </p>
    </>
  );
}
