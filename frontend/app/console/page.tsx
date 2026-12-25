import type { Metadata } from "next";
import Link from "next/link";
import { Suspense } from "react";
import { ApiError, listJobs, type JobSummary } from "@/lib/api";
import { formatTime, statusLabel } from "@/lib/jobs";
import { signOut } from "./actions";
import { SignInForm } from "./sign-in-form";

export const metadata: Metadata = { title: "Console" };

function JobRow({ job }: { job: JobSummary }) {
  return (
    <li className="border-b border-rule">
      <Link
        href={`/console/${job.job_id}`}
        className="group grid gap-x-8 gap-y-1 py-5 md:grid-cols-[1.5fr_1fr_auto]"
      >
        <span className="font-medium break-words group-hover:text-accent-text">
          {job.repository}
          {job.trigger === "ci_failure"
            ? `, failed CI on ${job.target_ref ?? job.source_commit_sha.slice(0, 7)}`
            : ` #${job.pull_number}`}
        </span>
        <span className="text-muted">
          {statusLabel(job.status)}
          {job.findings > 0 &&
            `, ${job.findings} ${job.findings === 1 ? "problem" : "problems"}`}
        </span>
        <time dateTime={job.created_at} className="text-sm text-muted">
          {formatTime(job.created_at)}
        </time>
      </Link>
    </li>
  );
}

async function Jobs() {
  let jobs: JobSummary[] | null;
  try {
    jobs = await listJobs();
  } catch (error) {
    if (!(error instanceof ApiError)) throw error;
    return (
      <div className="mt-8">
        <p role="alert">{error.message}</p>
        <SignOut />
      </div>
    );
  }
  if (!jobs) return <SignInForm />;
  return (
    <>
      {jobs.length ? (
        <ul className="mt-10 border-t border-rule">
          {jobs.map((job) => (
            <JobRow key={job.job_id} job={job} />
          ))}
        </ul>
      ) : (
        <p className="mt-8 max-w-xl leading-7">
          No reviews yet. Open a pull request in a registered repository and it
          will appear here.
        </p>
      )}
      <SignOut />
    </>
  );
}

function SignOut() {
  return (
    <form action={signOut} className="mt-10">
      <button className="cursor-pointer text-sm underline underline-offset-4 hover:text-accent-text">
        Sign out
      </button>
    </form>
  );
}

export default function ConsolePage() {
  return (
    <div className="mx-auto max-w-6xl px-5 pt-16 sm:px-8">
      <h1 className="font-serif text-5xl leading-tight sm:text-6xl">
        Reviews <em>and fixes</em>
      </h1>
      <Suspense fallback={<p className="mt-8 text-muted">Loading reviews…</p>}>
        <Jobs />
      </Suspense>
    </div>
  );
}
