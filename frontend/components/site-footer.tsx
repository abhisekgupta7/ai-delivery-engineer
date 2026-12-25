import { REPOSITORY_URL } from "@/lib/links";

export function SiteFooter() {
  return (
    <footer className="mt-28 border-t border-rule">
      <div className="mx-auto flex max-w-6xl flex-wrap justify-between gap-4 px-5 py-8 text-sm text-muted sm:px-8">
        <p>AI Delivery Engineer, a working prototype.</p>
        <a
          href={`${REPOSITORY_URL}/blob/main/docs/REFERENCE.md`}
          className="underline underline-offset-4 hover:text-ink"
        >
          Technical reference
        </a>
      </div>
    </footer>
  );
}
