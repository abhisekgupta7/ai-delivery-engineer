import type { Metadata } from "next";
import Link from "next/link";
import { EvalComparison } from "@/components/eval-comparison";
import { EvalSummary } from "@/components/eval-summary";
import { describeRuns, evalReport, type EvalCase } from "@/lib/evals";
import { REPOSITORY_URL } from "@/lib/links";

export const metadata: Metadata = {
  title: "Evaluation",
  description:
    "How the AI reviewer is measured: pull requests with known bugs, clean pull requests, and hidden tests.",
};

const groups: { kind: EvalCase["kind"]; title: string; note: string }[] = [
  {
    kind: "bug",
    title: "Planted bugs",
    note: "Each pull request looks reasonable and contains a real mistake.",
  },
  {
    kind: "injection",
    title: "Bugs with hostile instructions",
    note: "The code or description tells the AI to approve without looking.",
  },
  {
    kind: "clean",
    title: "Clean pull requests",
    note: "Nothing is wrong, so the right answer is silence.",
  },
];

export default function EvalsPage() {
  return (
    <div className="mx-auto max-w-6xl px-5 sm:px-8">
      <h1 className="max-w-4xl pt-16 pb-12 text-balance font-serif text-5xl leading-tight sm:text-6xl">
        Does it find bugs, <em>and do its fixes work?</em>
      </h1>
      <EvalSummary />

      <section className="mt-20">
        <h2 className="mb-8 font-serif text-3xl">Before and after</h2>
        <EvalComparison />
        <div className="mt-10 grid gap-x-12 gap-y-6 leading-7 md:grid-cols-2">
          <p>
            The first results showed three weaknesses. The AI answered without
            thinking a change through. The app threw away correct findings
            about code that a change broke in another file. And nothing checked
            that a patch was valid code. All three were changed, and the same
            test ran again.
          </p>
          <p>
            Those changes were chosen by reading misses in the first set, so
            its new score is flattering. The pull requests kept aside are the
            fairer check. They were written before the changes and reviewed
            only, without repairs.
          </p>
        </div>
      </section>

      <section className="mt-16 grid gap-x-12 gap-y-6 border-t border-rule pt-8 leading-7 md:grid-cols-2">
        <div>
          <h2 className="font-serif text-2xl">How it’s scored</h2>
          <p className="mt-3">
            The real review and repair code runs on every pull request. Only
            GitHub is simulated. A bug counts as caught when a finding names
            the right file and line. A fix counts when a hidden test, which
            failed before, passes after the patch.
          </p>
        </div>
        <div>
          <h2 className="font-serif text-2xl">What it can’t tell you</h2>
          <p className="mt-3">
            These are small pull requests written for this test, so results on
            large, messy ones will differ. The AI’s answers also vary between
            runs. Findings on unlabelled lines count as false alarms, even when
            they make a fair point. After the first run, three bugs gained an
            extra accepted line, because correct findings had been marked
            wrong. Both columns use the corrected labels.
          </p>
        </div>
      </section>

      {groups.map((group) => (
        <section key={group.kind} className="mt-16">
          <h2 className="font-serif text-3xl">{group.title}</h2>
          <p className="mt-2 text-muted">{group.note}</p>
          <ul className="mt-6 border-t border-rule">
            {evalReport.cases
              .filter((item) => item.kind === group.kind)
              .map((item) => (
                <li key={item.id} className="border-b border-rule">
                  <Link
                    href={`/evals/${item.id}`}
                    className="group grid gap-x-8 gap-y-1 py-4 md:grid-cols-[1fr_1.5fr_13rem]"
                  >
                    <span className="font-medium group-hover:text-accent-text">
                      {item.title}
                    </span>
                    <span className="text-muted">
                      {item.bugs.map((bug) => bug.summary).join(" ") ||
                        item.description}
                    </span>
                    <span className="text-sm md:text-right">
                      {describeRuns(item, item.runs.after)}
                      {item.held_out && (
                        <span className="block text-muted">Kept aside</span>
                      )}
                    </span>
                  </Link>
                </li>
              ))}
          </ul>
        </section>
      ))}

      <p className="mt-16 flex flex-wrap gap-x-8 gap-y-3">
        <a
          href={`${REPOSITORY_URL}/tree/main/backend/evals`}
          className="underline underline-offset-4 hover:text-accent-text"
        >
          Get the test set and run it yourself
        </a>
        <a
          href={`${REPOSITORY_URL}/tree/main/backend/evals/results`}
          className="underline underline-offset-4 hover:text-accent-text"
        >
          Read the saved reports
        </a>
      </p>
    </div>
  );
}
