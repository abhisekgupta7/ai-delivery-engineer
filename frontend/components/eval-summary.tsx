import { evalReport } from "@/lib/evals";

export function EvalSummary() {
  const { after } = evalReport.sets.first;
  const heldOut = evalReport.sets.held_out.after;
  const measures = [
    ["Bugs caught", after.bugs_caught, after.bugs_total],
    ["Fixes that pass a hidden test", after.fixes_passed, after.fixes_total],
    [
      "Bugs caught in pull requests kept aside from tuning",
      heldOut.bugs_caught,
      heldOut.bugs_total,
    ],
  ] as const;
  const falseAlarms = after.false_alarms + heldOut.false_alarms;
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
        {falseAlarms} false {falseAlarms === 1 ? "alarm" : "alarms"} in{" "}
        {after.runs_total + heldOut.runs_total} reviews. The AI reviewed each of{" "}
        {evalReport.cases.length} pull requests {evalReport.runs_per_case}{" "}
        times, using {evalReport.model}, on {evalReport.date}.
        {evalReport.unfinished_runs > 0 &&
          ` ${evalReport.unfinished_runs} reviews did not finish because the daily API quota ran out, and are not counted.`}
      </p>
    </>
  );
}
