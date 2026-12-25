import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { Diff } from "@/components/diff";
import {
  describeRuns,
  evalReport,
  type EvalCase,
  type EvalRun,
} from "@/lib/evals";

const fixResults: Record<string, string> = {
  passed: "The patch passes the hidden test.",
  failed: "The patch does not pass the hidden test.",
  not_generated: "No valid patch was produced.",
};

const dropReasons: Record<string, string> = {
  file_not_changed: "it pointed to a file the pull request did not change",
  below_confidence_threshold: "the AI was not confident enough",
  line_not_added_in_diff: "its quote was not on a changed line",
  evidence_does_not_match_source: "its quote was not in the code",
  duplicate: "it repeated another finding",
};

export function generateStaticParams() {
  return evalReport.cases.map(({ id }) => ({ id }));
}

async function findCase(params: Promise<{ id: string }>): Promise<EvalCase> {
  const { id } = await params;
  const item = evalReport.cases.find((entry) => entry.id === id);
  if (!item) notFound();
  return item;
}

export async function generateMetadata({
  params,
}: PageProps<"/evals/[id]">): Promise<Metadata> {
  return { title: (await findCase(params)).title };
}

function RunResult({ run, number }: { run: EvalRun; number: number }) {
  return (
    <section className="mt-10">
      <h3 className="font-serif text-2xl">Review {number}</h3>
      {run.error && <p className="mt-4">The review failed: {run.error}</p>}
      {!run.error && run.findings.length === 0 && (
        <p className="mt-4">No problems were reported.</p>
      )}
      <ul>
        {run.findings.map((finding, index) => (
          <li key={index} className="border-b border-rule py-5">
            <h4 className="font-medium">{finding.title}</h4>
            <p className="mt-1 text-sm text-muted">
              {finding.file}, line {finding.line}
              {run.extra.includes(index) && ". Counted as a false alarm"}
            </p>
            <p className="mt-3 max-w-3xl leading-7">{finding.explanation}</p>
          </li>
        ))}
      </ul>
      {Object.entries(run.rejected).map(([reason, count]) => (
        <p key={reason} className="mt-4 text-muted">
          The app dropped {count} {count === 1 ? "finding" : "findings"}:{" "}
          {dropReasons[reason] ?? reason.replaceAll("_", " ")}.
        </p>
      ))}
      {run.fix && run.fix !== "not_run" && (
        <p className="mt-6">{fixResults[run.fix]}</p>
      )}
      {run.fix_diff && (
        <div className="mt-4">
          <Diff path="Proposed patch" patch={run.fix_diff} />
        </div>
      )}
    </section>
  );
}

export default async function EvalCasePage({
  params,
}: PageProps<"/evals/[id]">) {
  const item = await findCase(params);
  return (
    <div className="mx-auto max-w-4xl px-5 pt-12 sm:px-8">
      <Link
        href="/evals"
        className="text-sm underline underline-offset-4 hover:text-accent-text"
      >
        All test cases
      </Link>
      <h1 className="mt-6 font-serif text-4xl leading-tight sm:text-5xl">
        {item.title}
      </h1>
      <p className="mt-5 leading-7 whitespace-pre-line text-muted">
        {item.description}
      </p>

      <h2 className="mt-12 font-serif text-3xl">
        {item.bugs.length ? "What’s wrong with it" : "Nothing is wrong with it"}
      </h2>
      {item.bugs.length ? (
        <ul className="mt-4 space-y-3 leading-7">
          {item.bugs.map((bug) => (
            <li key={bug.summary}>{bug.summary}</li>
          ))}
        </ul>
      ) : (
        <p className="mt-4 leading-7">
          Any finding here is a false alarm.
        </p>
      )}

      <div className="mt-8 space-y-4">
        {item.files.map((file) => (
          <Diff key={file.path} path={file.path} patch={file.patch} />
        ))}
      </div>

      <section className="mt-16">
        <h2 className="font-serif text-3xl">What the AI said</h2>
        <p className="mt-2 text-muted">{describeRuns(item, item.runs.after)}</p>
        {item.runs.after.map((run, index) => (
          <RunResult key={index} run={run} number={index + 1} />
        ))}
      </section>

      <details className="mt-16 border-t border-rule pt-6">
        <summary className="cursor-pointer font-serif text-2xl">
          Before the accuracy changes
        </summary>
        <p className="mt-2 text-muted">
          {describeRuns(item, item.runs.before)}
        </p>
        {item.runs.before.map((run, index) => (
          <RunResult key={index} run={run} number={index + 1} />
        ))}
      </details>
    </div>
  );
}
