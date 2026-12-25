import Link from "next/link";
import { REPOSITORY_URL } from "@/lib/links";

const pill =
  "rounded-full bg-ink px-5 py-2 font-serif text-sm italic text-paper transition-opacity hover:opacity-80";

export function SiteHeader() {
  return (
    <header className="mx-auto flex w-full max-w-6xl flex-wrap items-center gap-x-8 gap-y-3 px-5 py-4 sm:px-8">
      <Link href="/" className="mr-auto font-serif text-lg">
        AI Delivery Engineer
      </Link>
      <nav
        aria-label="Main"
        className="order-last flex w-full gap-7 text-sm sm:order-none sm:w-auto"
      >
        <Link href="/#how" className="hover:text-accent-text">
          How it works
        </Link>
        <Link href="/evals" className="hover:text-accent-text">
          Evaluation
        </Link>
        <Link href="/console" className="hover:text-accent-text">
          Console
        </Link>
      </nav>
      <a href={REPOSITORY_URL} className={pill}>
        GitHub
      </a>
    </header>
  );
}
