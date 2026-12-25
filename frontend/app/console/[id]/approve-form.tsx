"use client";

import { useActionState } from "react";
import { approveFix } from "../actions";

export function ApproveForm({
  jobId,
  targetRef,
}: {
  jobId: string;
  targetRef: string;
}) {
  const [state, action, pending] = useActionState(
    approveFix.bind(null, jobId),
    {},
  );
  if (state.published) {
    const { url, pull_number, created } = state.published;
    return (
      <p role="status" className="text-lg">
        {created ? "Fix opened as " : "This fix is already open as "}
        <a href={url} className="underline underline-offset-4">
          pull request #{pull_number}
        </a>
        . Check its CI result before you merge.
      </p>
    );
  }
  return (
    <form action={action}>
      <p className="max-w-2xl leading-7">
        Approving opens a pull request into{" "}
        <code className="font-mono text-sm break-all">{targetRef}</code> from a
        new branch. Nothing is merged.
      </p>
      <button
        disabled={pending}
        className="mt-5 rounded-full bg-ink px-7 py-3 font-serif text-lg italic text-paper transition-opacity hover:opacity-80 disabled:opacity-50"
      >
        {pending ? "Opening pull request…" : "Approve and open pull request"}
      </button>
      <p role="alert" className="mt-4 text-accent-text">
        {state.error}
      </p>
    </form>
  );
}
