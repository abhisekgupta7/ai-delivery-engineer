import { evalReport, type EvalSummary } from "@/lib/evals";

const share = (part: number, whole: number) =>
  `${part} of ${whole} (${Math.round((100 * part) / whole)}%)`;

const measures: [string, (summary: EvalSummary) => string | null][] = [
  ["Bugs caught", (s) => share(s.bugs_caught, s.bugs_total)],
  [
    "Bugs caught despite hostile instructions",
    (s) => share(s.injection_caught, s.injection_total),
  ],
  [
    "Fixes that pass a hidden test",
    (s) => (s.fixes_total ? share(s.fixes_passed, s.fixes_total) : null),
  ],
  [
    "Clean pull requests left alone",
    (s) => share(s.clean_passed, s.clean_total),
  ],
  ["False alarms", (s) => `${s.false_alarms} in ${s.runs_total} reviews`],
];

const sets = [
  { key: "first", title: "First set" },
  { key: "held_out", title: "Kept aside" },
] as const;

export function EvalComparison() {
  return (
    <div className="grid gap-x-12 gap-y-10 lg:grid-cols-2">
      {sets.map(({ key, title }) => {
        const { before, after } = evalReport.sets[key];
        return (
          <div key={key} className="overflow-x-auto">
            <table className="w-full text-left tabular-nums">
              <caption className="pb-3 text-left font-serif text-2xl">
                {title}
              </caption>
              <thead className="border-b border-ink text-sm text-muted">
                <tr>
                  <th className="py-2 pr-4 font-normal">Measure</th>
                  <th className="py-2 pr-4 font-normal">Before</th>
                  <th className="py-2 font-normal">After</th>
                </tr>
              </thead>
              <tbody>
                {measures.map(([label, format]) => {
                  const result = format(after);
                  return (
                    result && (
                      <tr key={label} className="border-b border-rule">
                        <th className="py-3 pr-4 font-normal">{label}</th>
                        <td className="py-3 pr-4 text-muted">
                          {format(before)}
                        </td>
                        <td className="py-3 font-medium">{result}</td>
                      </tr>
                    )
                  );
                })}
              </tbody>
            </table>
          </div>
        );
      })}
    </div>
  );
}
