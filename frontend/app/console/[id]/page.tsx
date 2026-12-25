import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";
import { Suspense } from "react";
import { Diff } from "@/components/diff";
import { ApiError, getJob, type Job } from "@/lib/api";
import { formatTime, statusLabel } from "@/lib/jobs";
import { ApproveForm } from "./approve-form";

export const metadata: Metadata = { title: "Review" };

function Problem({
  title,
  detail,
  children,
}: {
  title: string;
  detail: string;
  children: string;
}) {
  return (
    <li className="border-b border-rule py-5">
      <h3 className="font-medium">{title}</h3>
      <p className="mt-1 text-sm break-words text-muted">{detail}</p>
      <p className="mt-3 max-w-3xl leading-7">{children}</p>
    </li>
  );
}

async function JobDetails({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  let job: Job | null;
  try {
    job = await getJob(id);
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    return (
      <p role="alert" className="mt-8">
        {error.status === 404 || error.status === 422
          ? "This review doesn’t exist, or belongs to another organization."
          : error.message}
      </p>
    );
  }
  if (!job) redirect("/console");

  const { report } = job;
  const review = report?.review_report;
  const diagnosis = report?.ci_report;
  const proposal = report?.patch_proposal;
  const failures = Object.values(report?.outcomes ?? {}).filter(
    ({ status, message }) =>
      message && (status === "failed" || status === "timed_out"),
  );
  const problems =
    (review?.findings.length ?? 0) + (diagnosis?.findings.length ?? 0);

  return (
    <>
      <h1 className="mt-6 font-serif text-4xl leading-tight break-words sm:text-5xl">
        {report ? report.repository : "Review"}
        {review && (
          <>
            {" "}
            <a
              href={`https://github.com/${report.repository}/pull/${review.pull_request_number}`}
              className="italic underline decoration-1 underline-offset-8 hover:text-accent-text"
            >
              #{review.pull_request_number}
            </a>
          </>
        )}
      </h1>
      <p className="mt-4 text-muted">
        {statusLabel(job.status)}, started {formatTime(job.created_at)}
        {report && `, commit ${report.source_commit_sha.slice(0, 7)}`}
      </p>
      {!report && (
        <p className="mt-10">
          There are no results yet. Reload this page in a minute.
        </p>
      )}
      {failures.map(({ message }) => (
        <p key={message} role="alert" className="mt-6 text-accent-text">
          {message}
        </p>
      ))}

      {(review || diagnosis) && (
        <section className="mt-12">
          <h2 className="font-serif text-3xl">
            {problems ? "What it found" : "No problems found"}
          </h2>
          {[review?.summary, diagnosis?.summary].map(
            (summary) =>
              summary && (
                <p key={summary} className="mt-4 max-w-3xl leading-7">
                  {summary}
                </p>
              ),
          )}
          <ul className="mt-4">
            {review?.findings.map((finding, index) => (
              <Problem
                key={`review-${index}`}
                title={finding.title}
                detail={`${finding.file_path}, line ${finding.line_start}, ${finding.severity} severity`}
              >
                {finding.explanation}
              </Problem>
            ))}
            {diagnosis?.findings.map((finding, index) => (
              <Problem
                key={`diagnosis-${index}`}
                title={finding.title}
                detail={`CI failure, ${finding.severity} severity`}
              >
                {finding.root_cause}
              </Problem>
            ))}
          </ul>
        </section>
      )}

      {proposal && (
        <section className="mt-12">
          <h2 className="font-serif text-3xl">Proposed fix</h2>
          <p className="mt-4 max-w-3xl leading-7">{proposal.summary}</p>
          <div className="mt-6 mb-10 space-y-4">
            {proposal.files.map((file) => (
              <Diff
                key={file.file_path}
                path={file.file_path}
                patch={file.unified_diff}
              />
            ))}
          </div>
          <ApproveForm jobId={job.job_id} targetRef={proposal.target_ref} />
        </section>
      )}
    </>
  );
}

export default function JobPage({ params }: PageProps<"/console/[id]">) {
  return (
    <div className="mx-auto max-w-4xl px-5 pt-12 sm:px-8">
      <Link
        href="/console"
        className="text-sm underline underline-offset-4 hover:text-accent-text"
      >
        All reviews
      </Link>
      <Suspense fallback={<p className="mt-8 text-muted">Loading review…</p>}>
        <JobDetails params={params} />
      </Suspense>
    </div>
  );
}
