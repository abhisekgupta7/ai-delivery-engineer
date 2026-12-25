import Link from "next/link";
import { Diff } from "@/components/diff";
import { EvalSummary } from "@/components/eval-summary";
import { REPOSITORY_URL } from "@/lib/links";

const LIVE_TEST = "https://github.com/abhisekgupta7/everything/pull";

// Taken from the fix pull request opened during the live test.
const REAL_FIX = `@@ export async function getSummaryById @@
   const user = await currentUser();
-  if (user) throw new Error("User not authenticated");
+  if (!user) throw new Error("User not authenticated");`;

const steps = [
  {
    title: "A pull request opens, or CI fails",
    body: "GitHub sends a signed webhook. The app checks it, saves a job, and replies straight away.",
  },
  {
    title: "The AI reads the change",
    body: "It gets the diff, the files that depend on it, and the CI log, all from that exact commit.",
  },
  {
    title: "Code checks the AI",
    body: "Every finding must quote a changed line or the CI log. If the quote isn’t there, the finding is dropped.",
  },
  {
    title: "You decide",
    body: "You read the patch and approve it. Only then does a fix pull request open, and your own CI tests it.",
  },
];

const limits = [
  "Merge a pull request",
  "Push to a branch that already exists",
  "Publish a patch that nobody approved",
  "Publish if the branch has changed since the patch was written",
  "Edit secrets, private keys, or CI workflows",
  "Repair forks, or its own fixes",
];

const heading = "text-balance font-serif text-4xl leading-tight sm:text-5xl";
const section = "mx-auto max-w-6xl px-5 sm:px-8";

export default function Home() {
  return (
    <>
      <section className={`${section} pt-20 pb-20 text-center sm:pt-28`}>
        <h1 className="font-serif text-[clamp(2.4rem,11vw,6rem)] font-light leading-[1.1] tracking-tight">
          AI finds the bug.
          <br />
          <em>You approve the fix.</em>
        </h1>
        <p className="mx-auto mt-8 max-w-xl text-lg leading-8 text-muted">
          A GitHub App that reviews pull requests, explains failed CI runs, and
          writes the patch. Nothing is published until a person says yes.
        </p>
        <div className="mt-10 flex flex-wrap items-center justify-center gap-x-8 gap-y-4">
          <Link
            href="/evals"
            className="rounded-full bg-ink px-8 py-3.5 font-serif text-xl italic text-paper transition-opacity hover:opacity-80"
          >
            See how it’s tested
          </Link>
          <a
            href={REPOSITORY_URL}
            className="underline underline-offset-4 hover:text-accent-text"
          >
            Read the code
          </a>
        </div>
      </section>

      <section className="border-y border-rule bg-paper-deep py-16">
        <div className={`${section} grid items-center gap-10 lg:grid-cols-2`}>
          <div>
            <h2 className={heading}>
              One missing character <em>turned away signed-in users.</em>
            </h2>
            <p className="mt-6 max-w-lg leading-7">
              It was one of three bugs planted in a real Next.js project. CI
              failed, the review found all three, and a person approved the
              patch. With the fix merged, CI passed.
            </p>
            <p className="mt-6 flex flex-wrap gap-x-6 gap-y-2">
              <a
                href={`${LIVE_TEST}/12`}
                className="underline underline-offset-4 hover:text-accent-text"
              >
                The broken pull request
              </a>
              <a
                href={`${LIVE_TEST}/13`}
                className="underline underline-offset-4 hover:text-accent-text"
              >
                The fix it opened
              </a>
            </p>
          </div>
          <Diff path="src/actions/dataFetch.ts" patch={REAL_FIX} />
        </div>
      </section>

      <section className={`${section} pt-24`}>
        <h2 className={`${heading} mb-10`}>
          Tested on bugs <em>we already know</em>
        </h2>
        <EvalSummary />
        <p className="mt-8">
          <Link
            href="/evals"
            className="underline underline-offset-4 hover:text-accent-text"
          >
            Browse every test case
          </Link>
        </p>
      </section>

      <section id="how" className={`${section} scroll-mt-8 pt-24`}>
        <h2 className={heading}>
          From webhook <em>to pull request</em>
        </h2>
        <ol className="mt-10 border-t border-rule">
          {steps.map((step, index) => (
            <li
              key={step.title}
              className="grid gap-x-8 gap-y-2 border-b border-rule py-6 md:grid-cols-[2rem_1fr_1.4fr]"
            >
              <span className="font-serif text-xl text-accent-text">
                {index + 1}
              </span>
              <h3 className="font-serif text-xl">{step.title}</h3>
              <p className="leading-7 text-muted">{step.body}</p>
            </li>
          ))}
        </ol>
      </section>

      <section className={`${section} grid gap-10 pt-24 lg:grid-cols-2`}>
        <h2 className={heading}>
          What it will <em>never do</em>
        </h2>
        <ul className="space-y-4 text-lg">
          {limits.map((limit) => (
            <li key={limit} className="border-b border-rule pb-4">
              {limit}
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}
